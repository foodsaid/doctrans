"""守护测试：把项目的隐私承诺写成自动检查。这些测试失败，说明改动破坏了「数据不出本机」。
改这个文件需要代码负责人批准（见 .github/CODEOWNERS）。"""
import ast
import http.client
import os
import select
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from doctrans import llm, parse


PACKAGE = Path(parse.__file__).parent
PURE_PARSING = {"urllib.parse"}  # 只解析字符串、不联网的子模块
NETWORK_MODULES = {"urllib", "http", "socket", "ssl", "requests", "httpx", "aiohttp", "ftplib", "smtplib", "websockets"}


def imported_modules(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_only_llm_module_may_touch_the_network():
    """唯一允许联网的模块是 llm.py（发往使用者配置的模型服务）。别的模块引入网络库就失败。"""
    offenders = {p.name: sorted(m for m in imported_modules(p) if m.split(".")[0] in NETWORK_MODULES and m not in PURE_PARSING)
                 for p in PACKAGE.glob("*.py") if p.name != "llm.py"}
    assert not {name: mods for name, mods in offenders.items() if mods}


def test_default_model_endpoint_is_local():
    from doctrans.config import Config
    assert Config(input=Path("."), output=Path(".")).llm_url.startswith("http://localhost:")


def fake_mineru(mode, telemetry):
    def run(cmd, **kwargs):
        out = {"status": "running", "get": f"parse_server.local.mode = {mode}", "telemetry": f"state: {telemetry}"}
        key = "telemetry" if cmd[1] == "telemetry" else cmd[2]
        return subprocess.CompletedProcess(cmd, 0, stdout=out.get(key, ""), stderr="")
    return run


@pytest.mark.parametrize("mode, telemetry", [("remote", "disabled"), ("managed", "enabled"), ("remote", "enabled"),
                                             ("unmanaged", "disabled"), ("managed", "not disabled"),
                                             ("", "disabled"), ("managed", "")])
def test_privacy_check_refuses_remote_mode_or_telemetry(monkeypatch, mode, telemetry):
    monkeypatch.setattr(parse.subprocess, "run", fake_mineru(mode, telemetry))
    with pytest.raises(SystemExit):
        parse.check_local_only("mineru")


def test_privacy_check_refuses_output_it_cannot_read(monkeypatch):
    """MinerU 改了输出格式、读不出设置时不能放行（以前是子串匹配，「managed」出现在哪都算）。"""
    def run(cmd, **kwargs):
        out = {"status": "running", "get": "Error: something managed went wrong", "telemetry": "telemetry disabled?"}
        key = "telemetry" if cmd[1] == "telemetry" else cmd[2]
        return subprocess.CompletedProcess(cmd, 0, stdout=out.get(key, ""), stderr="")
    monkeypatch.setattr(parse.subprocess, "run", run)
    with pytest.raises(SystemExit):
        parse.check_local_only("mineru")


def test_mineru_server_is_started_from_its_own_home(monkeypatch):
    """MinerU 把文档副本存到启动目录下的 blobs/：必须从 ~/.mineru 启动，不能落到工作目录或仓库里。"""
    started = []

    def run(cmd, **kwargs):
        if cmd[1:3] == ["server", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Server is not running.", stderr="")
        if cmd[1:3] == ["server", "start"]:
            started.append(kwargs.get("cwd"))
        return fake_mineru("managed", "disabled")(cmd, **kwargs)

    monkeypatch.setattr(parse.subprocess, "run", run)
    parse.check_local_only("mineru")
    assert started == [Path.home() / ".mineru"]


def test_mineru_server_does_not_hold_the_users_terminal(monkeypatch):
    """Windows 上常驻的 MinerU 服务和用户的终端共用控制台时，用户执行 exit 后窗口关不掉。启动它要用 CREATE_NO_WINDOW。"""
    started = []

    def run(cmd, **kwargs):
        if cmd[1:3] == ["server", "status"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="Server is not running.", stderr="")
        if cmd[1:3] == ["server", "start"]:
            started.append(kwargs.get("creationflags"))
        return fake_mineru("managed", "disabled")(cmd, **kwargs)

    monkeypatch.setattr(parse.subprocess, "run", run)
    monkeypatch.setattr(parse.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    parse.check_local_only("mineru")
    assert started == [0x08000000]


@pytest.mark.skipif(os.name == "nt", reason="伪终端只有 Linux、macOS 有")
def test_mineru_server_releases_the_terminal_when_the_shell_exits(tmp_path):
    """在伪终端里启动常驻服务，启动它的程序退出后，终端要马上收到结束信号，不能等到服务退出。"""
    import pty
    mineru, pid_file = tmp_path / "mineru", tmp_path / "pid"
    mineru.write_text(f"""#!{sys.executable}
import subprocess, sys
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
open({str(pid_file)!r}, "w").write(str(p.pid))
""", encoding="utf-8")
    mineru.chmod(0o755)
    code = f"from doctrans import parse; parse.start_server({str(mineru)!r}, {str(tmp_path)!r}, check=True)"
    master, slave = pty.openpty()
    try:
        subprocess.run([sys.executable, "-c", code], stdin=slave, stdout=slave, stderr=slave, check=True, timeout=60)
        os.close(slave)
        ready, _, _ = select.select([master], [], [], 10)
        assert ready, "服务还占着终端"
        try:
            assert os.read(master, 1024) == b""  # macOS 返回空，Linux 报 EIO
        except OSError:
            pass
    finally:
        os.close(master)
        os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_privacy_check_passes_when_local_and_silent(monkeypatch):
    monkeypatch.setattr(parse.subprocess, "run", fake_mineru("managed", "disabled"))
    parse.check_local_only("mineru")


def test_parsing_always_runs_the_privacy_check_and_never_goes_remote(monkeypatch, tmp_path):
    """parse_pdf 必须先过隐私检查，传给 MinerU 的命令里不能出现远程解析参数。"""
    calls = []

    def run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        if cmd[1] == "parse":
            Path(cmd[cmd.index("-o") + 1]).write_text("text", encoding="utf-8")
        return fake_mineru("managed", "disabled")(cmd, **kwargs)

    monkeypatch.setattr(parse.subprocess, "run", run)
    cfg = type("Cfg", (), {"output": tmp_path, "input": tmp_path / "x.pdf", "mineru": "mineru"})()
    parse.parse_pdf(cfg, "1-2")
    parse_at = next(i for i, c in enumerate(calls) if c[1] == "parse")
    assert any(c[1:3] == ["config", "get"] for c in calls[:parse_at])       # 解析之前查过本地模式
    assert any(c[1:3] == ["telemetry", "status"] for c in calls[:parse_at])  # 解析之前查过遥测
    assert not any("remote" in arg for c in calls for arg in c)

    monkeypatch.setattr(parse.subprocess, "run", fake_mineru("remote", "disabled"))
    with pytest.raises(SystemExit):
        parse.parse_pdf(cfg, "3-4")                                          # 模式不对时不解析
    assert not (tmp_path / "source_3-4.md").exists()


# ---- 排版环节：不联网、不读输出目录以外的文件、不执行脚本 ----

PAYLOADS = """正文段落。

<img src="http://127.0.0.1:8765/raw-img?doc=CONFIDENTIAL">

![](http://127.0.0.1:8765/md-image)

<style>@import url(http://127.0.0.1:8765/css);</style>

<link rel="attachment" href="file://{secret}">

<a rel="attachment" href="file://{secret}">附件</a>

<img src="file://{secret}">

<img src="images/../../secret.txt">

<script>alert(1)</script>

<div style="background: url(http://127.0.0.1:8765/bg)" onclick="x()">x</div>

<iframe src="http://127.0.0.1:8765/frame"></iframe>
"""


def test_render_never_fetches_remote_or_outside_files(tmp_path, no_network):
    """原文或模型输出里夹带的 URL、本地文件引用、附件和脚本：排版时一律不生效。"""
    import pymupdf as fitz

    from doctrans.render import render
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-KEY", encoding="utf-8")
    out = tmp_path / "work" / "book"
    (out / "images").mkdir(parents=True)
    body = "# Kapitel 1\n\n" + PAYLOADS.format(secret=secret.as_posix())
    render("", body, out / "zh", "T</title><script>alert(2)</script>", (400, 600), ("", ""))
    assert no_network == []                                             # 没有任何连接尝试
    pdf = fitz.open(out / "zh.pdf")
    assert pdf.embfile_count() == 0                                     # 没有嵌入附件
    assert not any(a.type[0] == fitz.PDF_ANNOT_FILE_ATTACHMENT for page in pdf for a in page.annots())
    assert b"TOP-SECRET-KEY" not in (out / "zh.pdf").read_bytes()
    html = (out / "zh.html").read_text(encoding="utf-8")
    assert "<script" not in html and "<iframe" not in html and "<link" not in html and "onclick" not in html
    assert "<style>@import" not in html and "127.0.0.1" not in html.split("<body>")[0]
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html             # 作为文字保留，不执行


def test_render_keeps_the_markup_the_pipeline_generates(tmp_path):
    from doctrans.render import to_html
    md = ('<div class="fig"><img src="images/fig_1_1_orig.png" style="width:300pt"></div>\n\n'
          '<table><tr><td colspan="2">A</td></tr><tr><td>b</td><td>c</td></tr></table>\n\n'
          '| a | b |\n|:--|--:|\n| 1 | 2 |\n\n'
          '<div class="de" markdown="1">\n\nOriginal **bold**\n\n</div>\n\n## 1.1 标题\n\n[link](https://example.org)')
    html = to_html(md)
    assert '<div class="fig"><img src="images/fig_1_1_orig.png" style="width:300pt"></div>' in html
    assert '<td colspan="2">A</td>' in html and 'style="text-align: right;"' in html
    assert '<div class="de">' in html and "<strong>bold</strong>" in html
    assert '<h2 id="11-标题">' in html or "<h2 id=" in html
    assert '<a href="https://example.org">' in html


# ---- 模型请求：只发往配置的地址 ----

def test_model_requests_ignore_system_proxy(monkeypatch, no_network):
    """配了 HTTP_PROXY（WSL 里常见）时，书稿也必须直接发往模型地址，不能先到代理软件。"""
    from doctrans import llm
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8765")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:8765")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:8765")
    monkeypatch.setattr(llm, "RETRY_BUDGET", 0)
    with pytest.raises(llm.ModelUnavailable):
        llm.ask_json("http://127.0.0.1:11434/v1/chat/completions", "m", "s", "u", log=lambda m: None)
    assert {a[1] for a in no_network} == {11434}                        # 只连过模型地址
    no_network.clear()


@pytest.mark.parametrize("url", ["http://localhost:11434/v1/chat/completions", "http://127.0.0.1:1/v1",
                                 "http://192.168.1.50:11434/v1", "http://10.0.0.2/v1", "http://100.101.102.103/v1",
                                 "http://[fd00::1]:11434/v1", "http://[::1]/v1"])
def test_local_and_private_model_addresses_are_allowed(url):
    from doctrans import llm
    llm.check_endpoint(url)


@pytest.mark.parametrize("url", ["http://8.8.8.8/v1/chat/completions", "https://1.1.1.1:443/v1",
                                 "http://[2001:4860:4860::8888]/v1"])
def test_public_model_addresses_need_allow_remote(url):
    from doctrans import llm
    with pytest.raises(llm.RemoteNotAllowed):
        llm.check_endpoint(url)
    llm.check_endpoint(url, allow_remote=True)


def test_public_model_address_stops_before_sending_anything(book, monkeypatch, no_network):
    from doctrans import config, llm, translate
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cfg.llm_url = "http://8.8.8.8:11434/v1/chat/completions"
    with pytest.raises(llm.RemoteNotAllowed):
        translate.translate(cfg, ["Die Rechnungen."], [], lambda m: None)
    assert no_network == []


# ---- MinerU 本地服务只监听本机 ----

PROC_TCP = """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 0100007F:40C4 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1 0 100 0 0 10 0
   1: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 222 1 0 100 0 0 10 0
   2: 3201A8C0:0050 0101A8C0:D431 01 00000000:00000000 00:00000000 00000000  1000        0 333 1 0 100 0 0 10 0
"""
PROC_TCP6 = """  sl  local_address                         remote_address                        st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000000000000000000001000000:40C4 00000000000000000000000000000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 444 1 0 100 0 0 10 0
"""


def test_listening_addresses_are_read_from_proc_and_lsof():
    from doctrans import sysinfo
    v4 = [(str(a), p, i) for a, p, i in sysinfo.parse_proc_net_tcp(PROC_TCP)]
    assert v4 == [("127.0.0.1", 16580, "111"), ("0.0.0.0", 8080, "222")]   # 已建立的连接（状态 01）不算
    v6 = sysinfo.parse_proc_net_tcp(PROC_TCP6)
    assert str(v6[0][0]) == "::1" and sysinfo.is_local(v6[0][0])
    lsof = "p42\nf7\nn127.0.0.1:16580\nf8\nn*:8080\np43\nf3\nn[::1]:11434\n"
    assert [(str(a), p, pid) for a, p, pid in sysinfo.parse_lsof(lsof)] == \
        [("127.0.0.1", 16580, 42), ("0.0.0.0", 8080, 42), ("::1", 11434, 43)]
    assert not sysinfo.is_local(sysinfo.parse_lsof("p1\nn*:1\n")[0][0])


def test_privacy_check_refuses_mineru_listening_beyond_localhost(monkeypatch):
    import ipaddress
    monkeypatch.setattr(parse.subprocess, "run", fake_mineru("managed", "disabled"))
    exposed = [(ipaddress.ip_address("0.0.0.0"), 16580, 4242)]
    monkeypatch.setattr(parse.sysinfo, "exposed_listeners", lambda program: exposed if program == "mineru" else [])
    with pytest.raises(SystemExit, match="0.0.0.0:16580"):
        parse.check_local_only("mineru")
    monkeypatch.setattr(parse.sysinfo, "exposed_listeners", lambda program: [])
    assert parse.check_local_only("mineru") is True
    monkeypatch.setattr(parse.sysinfo, "exposed_listeners", lambda program: None)   # 平台查不了：不拦，doctor 里说明
    assert parse.check_local_only("mineru") is False


def test_only_listeners_of_the_named_program_count(monkeypatch):
    import ipaddress

    from doctrans import sysinfo
    any4, lo = ipaddress.ip_address("0.0.0.0"), ipaddress.ip_address("127.0.0.1")
    monkeypatch.setattr(sysinfo, "tcp_listeners", lambda: [(any4, 8080, 1), (lo, 16580, 2), (any4, 16581, 2)])
    monkeypatch.setattr(sysinfo, "_cmdline", lambda pid: {1: "nginx", 2: "/home/u/.local/bin/mineru server"}[pid])
    assert sysinfo.exposed_listeners("mineru") == [(any4, 16581, 2)]


def test_mineru_is_always_called_with_english_output(monkeypatch, tmp_path):
    """MinerU 按系统语言输出中文时（Windows、macOS 的中文系统），按英文键名解析会读不出设置而拒绝运行。"""
    envs = []

    def run(cmd, **kwargs):
        if cmd[0] == "mineru":                       # macOS 上还会调 lsof、ps 查监听地址，那些不算
            envs.append(kwargs.get("env") or {})
        return fake_mineru("managed", "disabled")(cmd, **kwargs)

    monkeypatch.setattr(parse.subprocess, "run", run)
    parse.check_local_only("mineru")
    assert envs and all(env.get("MINERU_LANG") == "en" for env in envs)


def test_settings_are_read_from_localized_output_but_only_by_exact_key():
    zh = "状态(state): disabled\n来源(source): user\n"
    assert parse.setting(zh, "state") == "disabled" and parse.setting(zh, "source") == "user"
    assert parse.setting("state: Disabled", "state") == "disabled"
    assert parse.setting("parse_server.local.mode = managed  [override]", "parse_server.local.mode") == "managed"
    assert parse.setting("上次状态(laststate): disabled", "state") is None                  # 键名要完全一致
    assert parse.setting("note: state: disabled", "state") is None


def test_connection_to_a_public_address_is_cut_before_anything_is_sent(monkeypatch):
    """check_endpoint 解析时是私网，真正连接时 DNS 给了公网地址（DNS 重绑定）：连上后核对对方地址，断开、不发内容。"""
    sent = []

    class Sock:
        def getpeername(self):
            return ("93.184.216.34", 80)

        def sendall(self, data):
            sent.append(data)

        def close(self):
            pass

        def settimeout(self, t):
            pass

        def setsockopt(self, *a):
            pass

    monkeypatch.setattr(http.client.socket, "create_connection", lambda *a, **kw: Sock())
    req = llm._request("http://gpu.lan:11434/v1/chat/completions", False, data=b"{}")
    with pytest.raises(llm.RemoteNotAllowed, match="公网地址 93.184.216.34"):
        llm.urlopen(req, timeout=5)
    assert sent == []


def test_private_and_mapped_peers_pass_the_connection_check():
    for addr in ("127.0.0.1", "192.168.1.50", "100.100.1.2", "::1", "::ffff:10.0.0.2", "fd00::5"):
        llm._check_peer(type("S", (), {"getpeername": lambda self, a=addr: (a, 1), "close": lambda self: None})(), "h")
    with pytest.raises(llm.RemoteNotAllowed):
        llm._check_peer(type("S", (), {"getpeername": lambda self: ("::ffff:8.8.8.8", 1), "close": lambda self: None})(), "h")



def test_book_names_cannot_break_out_of_the_powershell_notification():
    """PowerShell 把 ‘ ’ ‚ ‛ 也当单引号。以前只转义 '，文件名「Guide’; 命令; #.pdf」会在完成通知里执行命令（本机实测）。"""
    from doctrans import notify
    for q in "'‘’‚‛":
        lit = notify._ps_quote(f"Guide{q}; Write-Output INJECTED; #.pdf")
        body = lit[1:-1]
        assert lit[0] == lit[-1] == "'" and body.count(q) == 2 and q + q in body
    assert notify._ps_quote("a’b") == "'a’’b'"


def test_item_labels_copied_wrong_are_restored():
    from doctrans.translate import finish
    assert finish("a) Choose New.", "b) 选择新建。") == "a) 选择新建。"
    assert finish("12. Next step", "13. 下一步") == "12. 下一步"
    assert finish("(c) Third", "(d) 第三") == "(c) 第三"
    for src, zh in (("a) Choose New.", "1) 选择新建。"), ("a) New", "a. 新建"), ("2.5 bar is enough", "3.5 巴足够"), ("I. Intro", "引言"), ("a) x", "新建")):
        assert finish(src, zh) == zh


def test_models_without_system_prompt_get_the_rules_in_the_user_message(monkeypatch, book):
    import json

    from doctrans import config, llm, translate
    assert llm.user_prompt_only("hy-mt3:30b-a3b-q4_K_M") and llm.user_prompt_only("hf.co/tencent/Hy-MT3-7B-GGUF:Q8_0")
    assert not llm.user_prompt_only("qwen4") and not llm.user_prompt_only("gemma4:12b")
    sent = []
    monkeypatch.setattr(llm, "check_endpoint", lambda *a, **k: None)
    monkeypatch.setattr(llm, "_post", lambda url, model, req, *a, **k: sent.append(json.loads(req.data)["messages"]) or "[]")
    llm.chat("http://localhost:1/v1/chat/completions", "hy-mt3", "RULES", "TEXT")
    llm.chat("http://localhost:1/v1/chat/completions", "qwen4", "RULES", "TEXT")
    assert [m["role"] for m in sent[0]] == ["user"] and "RULES" in sent[0][0]["content"] and "TEXT" in sent[0][0]["content"]
    assert [m["content"] for m in sent[1]] == ["RULES", "TEXT"]

    users = []
    monkeypatch.setattr(translate, "ask_json", lambda url, model, system, user, **k: users.append(user) or [{"i": 0, "zh": "选择新建。"}])
    monkeypatch.setattr(llm, "warmup", lambda *a, **k: 0)
    for i, model in enumerate(("hy-mt3", "qwen4")):
        cfg = config.load(book)
        cfg.model, cfg.ui_labels = model, "both"
        cfg.output = cfg.output / str(i)
        cfg.output.mkdir(parents=True)
        translate.translate(cfg, ["Choose New."], [], lambda m: None)
    assert translate.REMINDERS["both"] in users[-2] and users[-1].startswith("[") and "Remember" not in users[-1]
