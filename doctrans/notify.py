"""后台任务结束时通知（尽力而为：发不出去只记一行日志，不影响任务结果）。

1. 桌面通知：Linux 用 notify-send，WSL 弹 Windows 消息框，macOS 用 osascript，Windows 弹消息框。
   设环境变量 DOCTRANS_NOTIFY=off 关掉。
2. 自定义命令：环境变量 DOCTRANS_NOTIFY_CMD，结束时执行它，汇总通过标准输入和环境变量 DOCTRANS_SUMMARY 传入，
   任务状态在 DOCTRANS_RESULT（ok / failed）。想转发到 n8n、企业微信等，在这条命令里自己写（doctrans 本身不联网）。
   例：DOCTRANS_NOTIFY_CMD='curl -s -X POST --data-binary @- http://192.168.x.x:5678/webhook/doctrans'
通知内容只有书的文件名和状态，不含正文。
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


def _is_wsl():
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


PS_QUOTES = "'\u2018\u2019\u201a\u201b"  # PowerShell 把弯引号 ‘ ’ ‚ ‛ 也当单引号：文件名里的 ’ 能提前结束字符串


def _ps_quote(text):
    """PowerShell 单引号字符串字面量：每种单引号都写两遍。书的文件名来自外面，不能让它变成命令。"""
    return "'" + re.sub(f"([{PS_QUOTES}])", r"\1\1", text) + "'"


def _desktop(title, body):
    if sys.platform == "darwin":
        script = f"display notification {json_str(body)} with title {json_str(title)}"
        return ["osascript", "-e", script]
    popup = f"(New-Object -ComObject WScript.Shell).Popup({_ps_quote(body)}, 0, {_ps_quote(title)}, 64) | Out-Null"
    if os.name == "nt":
        return ["powershell", "-NoProfile", "-Command", popup]
    if _is_wsl() and shutil.which("powershell.exe"):
        return ["powershell.exe", "-NoProfile", "-Command", popup]
    if shutil.which("notify-send"):
        return ["notify-send", "-a", "doctrans", title, body]
    return None


def json_str(text):
    """AppleScript 的字符串字面量（双引号，反斜杠和引号转义）。"""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def split_command(text):
    """把 DOCTRANS_NOTIFY_CMD 拆成参数列表。Windows 上按非 POSIX 规则拆（反斜杠是路径分隔符），
    但那样拆出来的参数还带着两侧引号，要去掉，否则 "C:\\Program Files\\...\\x.exe" 这类带引号的路径执行不了。"""
    if os.name != "nt":
        return shlex.split(text)
    return [a[1:-1] if len(a) >= 2 and a[0] == a[-1] == '"' else a for a in shlex.split(text, posix=False)]


def send(title, body, ok=True, log=print):
    if os.environ.get("DOCTRANS_NOTIFY", "").lower() not in ("off", "0", "false", "no"):
        cmd = _desktop(title, body)
        if cmd:
            try:  # 消息框会一直等人点：不等它
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
            except OSError as e:
                log(f"桌面通知没发出去：{e}")
    custom = os.environ.get("DOCTRANS_NOTIFY_CMD", "").strip()
    if custom:
        try:
            argv = split_command(custom)
            env = {**os.environ, "DOCTRANS_SUMMARY": f"{title}\n{body}", "DOCTRANS_RESULT": "ok" if ok else "failed"}
            r = subprocess.run(argv, input=f"{title}\n{body}\n", text=True, encoding="utf-8", env=env, capture_output=True, timeout=60)
            if r.returncode:
                log(f"通知命令退出码 {r.returncode}：{(r.stderr or r.stdout).strip()[-200:]}")
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            log(f"通知命令没执行成功：{e}")
