"""OpenAI 兼容接口（默认本地 Ollama）。思考模式必须关闭：开着会慢几十倍，还常输出坏 JSON。

这是项目里唯一联网的模块，所以这里把住出口：
- 只发往配置的模型地址：不走系统代理（HTTP_PROXY 等），不跟随重定向，只接受 http/https；
- 默认只允许本机和私网地址（项目为离线服务），公网地址要在配置里显式 allow_remote = true；
- 服务需要 API key 时，key 只从环境变量读（配置里写变量名 api_key_env），不写进配置、日志和缓存；
- 模型服务重启、显存不足、一时超时这类故障按退避重试，持续失败才停下。
"""
import functools
import http.client
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

RETRY_STATUS = {408, 429, 500, 502, 503, 504}
RETRY_BUDGET = 900   # 秒：一次请求遇到瞬时故障时，累计最多等这么久再放弃
_sleep = time.sleep  # 测试里替换


class ModelUnavailable(RuntimeError):
    """模型服务连不上（没启动、地址不对）、模型不存在或服务端持续故障。直接停下并说明原因。"""


class RemoteNotAllowed(ModelUnavailable):
    """模型地址不是本机或私网地址，而配置没有 allow_remote = true。"""


class RequestRejected(ValueError):
    """模型服务拒绝了这一次请求（如内容超出上下文长度）。只影响这一批：调用方按格式错误处理，逐段重试后保留原文。"""


class Truncated(ValueError):
    """回复写到输出上限被截断：模型多半陷入了重复。温度为 0 时原样重发也一样，调用方应改小请求（逐段）。"""


def output_limit(user):
    """回复的 token 上限。译文的 token 数一般不到输入字符数的一半，按输入字符数给，留足余量，
    只拦住陷入重复、一直生成的回复（以前一写就是上万 token，直到 15 分钟超时）。"""
    return max(1024, len(user))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"模型服务要求重定向到 {newurl}，已拒绝", headers, fp)


def _check_peer(sock, host):
    """连上之后再看一次对方的真实地址：check_endpoint 解析时是私网、真正连接时 DNS 却给了公网地址（DNS 重绑定、
    解析结果中途变了）也拦得住。"""
    peer = ipaddress.ip_address(sock.getpeername()[0].split("%")[0])
    if getattr(peer, "ipv4_mapped", None):
        peer = peer.ipv4_mapped
    if peer.is_global:
        sock.close()
        raise RemoteNotAllowed(f"模型地址 {host} 实际连到了公网地址 {peer}，已断开（没有发送任何内容）。"
                               "确需使用公网服务时，在配置的 [llm] 里设 allow_remote = true")


def _local_only(base):
    class Connection(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            connect = self._create_connection

            def checked(*a, **kw):
                sock = connect(*a, **kw)
                _check_peer(sock, self.host)
                return sock
            self._create_connection = checked
    return Connection


_LocalHTTP, _LocalHTTPS = _local_only(http.client.HTTPConnection), _local_only(http.client.HTTPSConnection)


class _LocalHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_LocalHTTP, req)


class _LocalHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_LocalHTTPS, req, context=self._context)


# 不读 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY：书稿只直接发往配置的地址
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
_local_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                            _LocalHTTPHandler(), _LocalHTTPSHandler())


def urlopen(req, timeout):
    """请求带 allow_remote = True 属性时才可能连到公网地址；默认连上后核对对方地址（见 _check_peer）。"""
    opener = _opener if getattr(req, "allow_remote", False) else _local_opener
    return opener.open(req, timeout=timeout)


def _request(url, allow_remote, **kw):
    req = urllib.request.Request(url, **kw)
    req.allow_remote = allow_remote
    return req


def api_key(env_name):
    """配置 [llm] api_key_env 指向的环境变量里的 key；没配返回 None，配了但变量为空时停下并说明。"""
    if not env_name:
        return None
    key = os.environ.get(env_name, "").strip()
    if not key:
        raise ModelUnavailable(f"配置 [llm] api_key_env = {env_name!r}，但环境变量 {env_name} 没有设置或为空")
    return key


def _headers(key, json_body=False):
    headers = {"Content-Type": "application/json"} if json_body else {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


@functools.cache
def check_endpoint(url, allow_remote=False):
    """模型地址的出口检查。地址的每个解析结果都必须是本机/私网（含 Tailscale 的 100.64/10、IPv6 ULA），
    除非 allow_remote。不符合时抛 RemoteNotAllowed；格式不对时抛 ValueError。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"模型地址必须是 http:// 或 https:// 开头的完整地址，现在是 {url!r}")
    if allow_remote:
        return
    host = parts.hostname
    try:
        addrs = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            addrs = {ipaddress.ip_address(info[4][0].split("%")[0])
                     for info in socket.getaddrinfo(host, parts.port or 80, proto=socket.IPPROTO_TCP)}
        except OSError as e:
            raise ModelUnavailable(f"模型地址 {host} 解析不出来：{e}") from e
    public = sorted(str(a) for a in addrs if a.is_global)
    if public:
        raise RemoteNotAllowed(
            f"模型地址 {host} 指向公网（{', '.join(public)}）。doctrans 默认只把书稿发往本机或局域网里的模型服务；"
            "确需使用公网服务时，在配置的 [llm] 里设 allow_remote = true")


def list_models(chat_url, timeout=5, key=None, allow_remote=False):
    """模型服务上已有的模型名（环境检查用）。返回 (查询地址, 名字列表)，连不上或回复不对时抛 OSError。"""
    models_url = chat_url.split("/v1/")[0] + "/v1/models"
    try:
        with urlopen(_request(models_url, allow_remote, headers=_headers(key)), timeout=timeout) as r:
            return models_url, [m["id"] for m in json.load(r)["data"]]
    except (ValueError, KeyError, TypeError) as e:
        raise OSError(f"{models_url} 的回复不是模型列表（{type(e).__name__}），地址是否指向了别的服务或代理？") from e
    except http.client.HTTPException as e:
        raise OSError(f"{models_url} 连接中断：{e!r}") from e


def release(chat_url, model, allow_remote=False, key=None, wait=30):
    """让本机的 Ollama 把模型移出显存，返回有没有移。解析 PDF 前调用：翻译模型还占着显存时开始解析，MinerU 的识别模型
    会被挤到慢得多的共享内存，之后显存空出来也不搬回来，整本书慢近十倍。
    只在确实载入了这个模型时做；不是 Ollama、连不上时什么都不做，不影响解析。"""
    host = urlsplit(chat_url).hostname or ""
    if host != "localhost" and not re.fullmatch(r"127\.[\d.]+|::1", host):
        return False  # 模型在别的机器上，不占本机显存
    base = chat_url.split("/v1/")[0]

    def loaded():
        with urlopen(_request(f"{base}/api/ps", allow_remote, headers=_headers(key)), timeout=5) as r:
            return has_model(model, [m["name"] for m in json.load(r)["models"]])

    try:
        if not loaded():
            return False
        body = json.dumps({"model": model, "keep_alive": 0}).encode()
        with urlopen(_request(f"{base}/api/generate", allow_remote, data=body, headers=_headers(key, True)), timeout=wait) as r:
            r.read()
        for _ in range(wait):
            if not loaded():
                break
            _sleep(1)
        _sleep(2)  # 进程退出后显存才真正空出来
        return True
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return False


def has_model(name, names):
    """模型服务上有没有这个模型。Ollama 不写标签时就是 :latest（qwen4 即 qwen4:latest）。"""
    return name in names or (":" not in name and f"{name}:latest" in names)


def is_embedding(name):
    return any(w in name.lower() for w in ("embed", "bge-", "bge:", "rerank"))


def _transient(e):
    """这类错误多半等一会儿就好（模型服务重启、加载模型、显存不足、排队超时）。"""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in RETRY_STATUS
    return isinstance(e, (TimeoutError, ConnectionError, http.client.HTTPException, urllib.error.URLError))


def _post(url, model, req, timeout, strict_length=False):
    try:
        with urlopen(req, timeout=timeout) as r:
            choice = json.load(r)["choices"][0]
        if strict_length and choice.get("finish_reason") == "length":
            raise Truncated("回复写到输出上限被截断（模型可能陷入了重复）")
        return choice["message"]["content"]
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())["error"]["message"]
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            detail = str(e.reason or "")
        e.detail = detail
        if e.code in (401, 403):
            raise ModelUnavailable(f"模型服务 {url} 拒绝访问（{e.code}）：检查 API key（配置 [llm] api_key_env 指向的环境变量）"
                                   f" {detail[:160]}") from e
        if e.code == 404:
            raise ModelUnavailable(f"模型服务 {url} 返回 404：检查配置里的模型名 {model!r} 是否已下载 {detail}") from e
        if 300 <= e.code < 400:
            raise ModelUnavailable(f"模型服务 {url} 要求重定向（{e.code}），已拒绝：检查配置里的模型地址") from e
        if e.code not in RETRY_STATUS and 400 <= e.code < 500:
            raise RequestRejected(f"模型服务拒绝了这次请求（{e.code}）：{detail[:160]}") from e
        raise


def user_prompt_only(model):
    """腾讯 HY-MT 系列翻译模型没有默认的系统提示词，写在里面的规则常被忽略（界面名称的写法、编号照抄）：规则要并进用户消息。"""
    return bool(re.search(r"hy-?mt|hunyuan-?mt", model, re.I))


def chat(url, model, system, user, timeout=900, allow_remote=False, key=None, log=print, limit=None, **extra):
    """发一次对话请求，返回回复文字。瞬时故障按退避重试，持续失败抛 ModelUnavailable。
    给了 limit 时回复最多 limit 个 token，写满被截断时抛 Truncated。"""
    if limit:
        extra["max_tokens"] = limit
    check_endpoint(url, allow_remote)
    body = {
        "model": model,
        "temperature": 0,
        "reasoning_effort": "none",
        "messages": [{"role": "user", "content": f"{system}\n\nInput:\n{user}"}] if user_prompt_only(model)
                    else [{"role": "system", "content": system}, {"role": "user", "content": user}],
        **extra,
    }
    data = json.dumps(body).encode()
    waited, delay = 0, 10
    while True:
        req = _request(url, allow_remote, data=data, headers=_headers(key, json_body=True))
        try:
            return _post(url, model, req, timeout, strict_length=bool(limit))
        except (ModelUnavailable, RequestRejected):
            raise
        except (OSError, http.client.HTTPException) as e:
            if not _transient(e):
                raise ModelUnavailable(f"连不上模型服务 {url}：{e}") from e
            if waited >= RETRY_BUDGET:
                reason = f"返回 {e.code}：{getattr(e, 'detail', '')[:160]}" if isinstance(e, urllib.error.HTTPError) \
                    else f"{type(e).__name__}: {e}"
                raise ModelUnavailable(f"模型服务 {url} 持续故障（已重试 {waited // 60} 分钟，{reason}）。"
                                       "请确认 Ollama 在运行（已翻译的段落都在缓存里，启动后重跑即可续上）") from e
            log(f"  模型服务暂时不可用（{type(e).__name__}: {str(e)[:100]}），{delay} 秒后重试")
            _sleep(delay)
            waited += delay
            delay = min(delay * 2, 120)


def response_schema(count):
    """要求回复正好 count 个 {i, zh}（OpenAI 兼容的 response_format）。服务端按它约束解码，模型写不出坏 JSON。
    条数必须定死：只给结构时，有的模型每批都马上回一个合法的空数组。"""
    return {"type": "json_schema", "json_schema": {"name": "translations", "strict": True, "schema": {
        "type": "array", "minItems": count, "maxItems": count,
        "items": {"type": "object", "properties": {"i": {"type": "integer"}, "zh": {"type": "string"}},
                  "required": ["i", "zh"], "additionalProperties": False}}}}


_NO_SCHEMA = set()  # 不认 response_format 的 (服务地址, 模型)：这次运行不再带


def ask_json(url, model, system, user, timeout=900, allow_remote=False, key=None, log=print, count=None, schema=None):
    """发一次对话请求，返回模型回复中的 JSON 数组。格式不对时抛 ValueError，由调用方重试。
    给了 count（回复应有的条数）时带上 JSON Schema 约束（默认是译文的 {i, zh}，别的结构用 schema 给）；服务不认（回 400）就改为不带重发，以后也不再带。"""
    ask = lambda **extra: chat(url, model, system, user, timeout=timeout, allow_remote=allow_remote, key=key,
                               log=log, limit=output_limit(user), **extra)
    if count and (url, model) not in _NO_SCHEMA:
        try:
            content = ask(response_format=schema or response_schema(count))
        except RequestRejected as e:
            content = ask()  # 不带也被拒，就不是 Schema 的问题：照常抛出
            _NO_SCHEMA.add((url, model))
            log(f"  模型服务不支持 response_format（结构化输出），这次运行改为不带：{e}")
    else:
        content = ask()
    m = re.search(r"\[.*\]", content, re.S)
    if not m:
        raise ValueError("回复里没有 JSON 数组")
    return loads_lenient(m.group(0))


# 中文右引号后面直接是对象结尾：收尾的 JSON 引号被写成了「”」
CHINESE_CLOSING_QUOTE = re.compile(r"”(\s*\})")
# 正文结尾的「]」被写到 JSON 引号外面、丢了「}」：「。"], {」「。"]]」「。"]}]」
BRACKET_AFTER_QUOTE = re.compile(r'(?<!\\)"\]\s*\}?(?=\s*(?:,\s*\{|\]\s*$))')
# 反斜杠加一个字符；JSON 只认 \" \\ \/ \b \f \n \r \t \u
ESCAPE = re.compile(r"\\(.)", re.S)


def _double_invalid_escape(m):
    if m.group(1) == "\n":  # 反斜杠后面直接是真实换行：本想写的是 \n
        return "\\n"
    return m.group(0) if m.group(1) in '"\\/bfnrtu' else "\\" + m.group(0)


def repair_json(text):
    """小模型几种重试也改不掉的写法，逐个补回去。只在解析失败后才用。"""
    text = CHINESE_CLOSING_QUOTE.sub(r'”"\1', text)
    text = BRACKET_AFTER_QUOTE.sub(']"}', text)
    return ESCAPE.sub(_double_invalid_escape, text)


def loads_lenient(text):
    """解析模型回复的 JSON。temperature 0 下小模型有几种固定的坏写法，重试输出也一样：
    - 原文以弯引号结尾（…“army.”）时，把收尾的 JSON 引号写成中文右引号（「。”}」）；
    - 原文以没配对的「]」结尾时，把它写到 JSON 引号外面（「。"], {」）；
    - 把原文的 Markdown 转义（「\\$」）原样抄进字符串，成了非法转义；
    - 表格里的换行写成反斜杠加真实换行，不是「\\n」。
    解析失败时修补后再试一次；补了还不行就报原来的错。合法的回复不做任何改动。"""
    try:
        return json.loads(text)
    except ValueError as e:
        fixed = repair_json(text)
        if fixed == text:
            raise
        try:
            return json.loads(fixed)
        except ValueError:
            raise e from None


def warmup(url, model, allow_remote=False, key=None, log=print, timeout=900):
    """翻译前先让模型服务把模型载入显存（Ollama 首次载入 27B 模型要几十秒到几分钟），返回耗时秒数。
    载入慢不算错；真正连不上时抛 ModelUnavailable，和正式请求一样。"""
    start = time.monotonic()
    try:
        chat(url, model, "Reply with OK.", "OK", timeout=timeout, allow_remote=allow_remote, key=key, log=log,
             max_tokens=1)
    except RequestRejected as e:  # 服务不认 max_tokens 之类：预热只是优化，不因此停下
        log(f"  预热请求被拒绝（{e}），跳过预热")
    return time.monotonic() - start
