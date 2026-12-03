"""OpenAI 兼容接口（默认本地 Ollama）。思考模式必须关闭：开着会慢几十倍，还常输出坏 JSON。

这是项目里唯一联网的模块，所以这里把住出口：
- 只发往配置的模型地址：不走系统代理（HTTP_PROXY 等），不跟随重定向，只接受 http/https；
- 默认只允许本机和私网地址（项目为离线服务），公网地址要在配置里显式 allow_remote = true；
- 模型服务重启、显存不足、一时超时这类故障按退避重试，持续失败才停下。
"""
import functools
import http.client
import ipaddress
import json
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"模型服务要求重定向到 {newurl}，已拒绝", headers, fp)


# 不读 HTTP_PROXY / HTTPS_PROXY / ALL_PROXY：书稿只直接发往配置的地址
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def urlopen(req, timeout):
    return _opener.open(req, timeout=timeout)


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


def list_models(chat_url, timeout=5):
    """模型服务上已有的模型名（环境检查用）。返回 (查询地址, 名字列表)，连不上或回复不对时抛 OSError。"""
    models_url = chat_url.split("/v1/")[0] + "/v1/models"
    try:
        with urlopen(models_url, timeout=timeout) as r:
            return models_url, [m["id"] for m in json.load(r)["data"]]
    except (ValueError, KeyError, TypeError) as e:
        raise OSError(f"{models_url} 的回复不是模型列表（{type(e).__name__}），地址是否指向了别的服务或代理？") from e
    except http.client.HTTPException as e:
        raise OSError(f"{models_url} 连接中断：{e!r}") from e


def _transient(e):
    """这类错误多半等一会儿就好（模型服务重启、加载模型、显存不足、排队超时）。"""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in RETRY_STATUS
    return isinstance(e, (TimeoutError, ConnectionError, http.client.HTTPException, urllib.error.URLError))


def _post(url, model, req, timeout):
    try:
        with urlopen(req, timeout=timeout) as r:
            return json.load(r)["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read())["error"]["message"]
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            detail = str(e.reason or "")
        e.detail = detail
        if e.code == 404:
            raise ModelUnavailable(f"模型服务 {url} 返回 404：检查配置里的模型名 {model!r} 是否已下载 {detail}") from e
        if 300 <= e.code < 400:
            raise ModelUnavailable(f"模型服务 {url} 要求重定向（{e.code}），已拒绝：检查配置里的模型地址") from e
        if e.code not in RETRY_STATUS and 400 <= e.code < 500:
            raise RequestRejected(f"模型服务拒绝了这次请求（{e.code}）：{detail[:160]}") from e
        raise


def ask_json(url, model, system, user, timeout=900, allow_remote=False, log=print):
    """发一次对话请求，返回模型回复中的 JSON 数组。格式不对时抛 ValueError，由调用方重试。"""
    check_endpoint(url, allow_remote)
    body = {
        "model": model,
        "temperature": 0,
        "reasoning_effort": "none",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    data = json.dumps(body).encode()
    waited, delay = 0, 10
    while True:
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
        try:
            content = _post(url, model, req, timeout)
            break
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
    m = re.search(r"\[.*\]", content, re.S)
    if not m:
        raise ValueError("回复里没有 JSON 数组")
    return json.loads(m.group(0))
