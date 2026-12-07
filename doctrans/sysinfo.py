"""只读的本机信息：哪些进程在监听哪些 TCP 地址、某个服务进程的环境变量。只读系统表，不联网。

用途：
- 隐私检查：MinerU 本地服务只能监听本机地址（4.3.0 实测：主服务走 Unix 套接字，解析端监听 127.0.0.1:16580）。
  监听在 0.0.0.0 或局域网地址时，同一网络里的其他机器可以提交解析任务、取回文档内容。
- doctor：读本机 Ollama 的 OLLAMA_NUM_PARALLEL，和配置的 parallel 对照。
查不到（平台不支持、没有权限）时返回 None，由调用方决定怎么说明，不当成通过也不当成失败。
"""
import ipaddress
import os
import re
import subprocess
import sys
from pathlib import Path


def _hex_ip(text):
    """/proc/net/tcp{,6} 里的地址：按 32 位字小端存放的十六进制。"""
    raw = bytes.fromhex(text)
    return ipaddress.ip_address(b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4)))


def parse_proc_net_tcp(text):
    """/proc/net/tcp 或 tcp6 的内容 → [(地址, 端口, inode)]，只要 LISTEN（状态 0A）的。"""
    out = []
    for line in text.splitlines()[1:]:
        cols = line.split()
        if len(cols) > 9 and cols[3] == "0A":
            addr, port = cols[1].split(":")
            out.append((_hex_ip(addr), int(port, 16), cols[9]))
    return out


def parse_lsof(text):
    """lsof -nP -iTCP -sTCP:LISTEN -Fpn 的输出 → [(地址, 端口, pid)]。"""
    out, pid = [], None
    for line in text.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            m = re.match(r"n(?:\[(.+)\]|(.+)):(\d+)$", line)
            if m:
                host = m.group(1) or m.group(2)
                addr = ipaddress.ip_address("0.0.0.0" if host == "*" else host.split("%")[0])
                out.append((addr, int(m.group(3)), pid))
    return out


def is_local(addr):
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_loopback


def _cmdline(pid):
    if sys.platform.startswith("linux"):
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout


def _linux_listeners():
    """[(地址, 端口, pid)]：按 /proc/<pid>/fd 里的 socket inode 对上进程（只看得到同一用户的进程）。"""
    sockets = []
    for name in ("tcp", "tcp6"):
        try:
            sockets += parse_proc_net_tcp(Path(f"/proc/net/{name}").read_text())
        except OSError:
            continue
    owner = {}
    wanted = {inode for *_, inode in sockets}
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for fd in (proc / "fd").iterdir():
                m = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(fd))
                if m and m.group(1) in wanted:
                    owner[m.group(1)] = int(proc.name)
        except OSError:
            continue
    return [(addr, port, owner[inode]) for addr, port, inode in sockets if inode in owner]


def tcp_listeners():
    """本机正在监听的 TCP 地址 [(地址, 端口, pid)]；查不了时返回 None。"""
    try:
        if sys.platform.startswith("linux"):
            return _linux_listeners()
        if os.name == "nt":
            return None
        out = subprocess.run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn"], capture_output=True, text=True,
                             timeout=20)
        return parse_lsof(out.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def exposed_listeners(program):
    """命令行里含 program 的进程中，监听在非本机地址上的 [(地址, 端口, pid)]；查不了时返回 None。"""
    listeners = tcp_listeners()
    if listeners is None:
        return None
    out = []
    for addr, port, pid in listeners:
        if is_local(addr):
            continue
        try:
            if program in _cmdline(pid):
                out.append((addr, port, pid))
        except (OSError, subprocess.SubprocessError):
            continue
    return out


def service_env(name, var):
    """本机服务进程（如 ollama）启动时的环境变量值。依次看：Linux 进程环境、systemd 单元、macOS launchctl、
    当前环境（Windows 上 Ollama 读的是用户环境变量）。都读不到返回 None。"""
    try:
        if sys.platform.startswith("linux"):
            for proc in Path("/proc").iterdir():
                if not proc.name.isdigit():
                    continue
                try:
                    if (proc / "comm").read_text().strip() != name:
                        continue
                    env = dict(item.split("=", 1) for item in (proc / "environ").read_text(errors="replace")
                               .split("\0") if "=" in item)
                except OSError:  # 别的用户（如 systemd 的 ollama 用户）的进程读不了环境
                    continue
                if var in env:
                    return env[var]
            out = subprocess.run(["systemctl", "show", name, "--property=Environment"], capture_output=True,
                                 text=True, timeout=10).stdout
            m = re.search(rf"(?:^|[\s=]){re.escape(var)}=(\S+)", out)
            if m:
                return m.group(1)
        elif sys.platform == "darwin":
            out = subprocess.run(["launchctl", "getenv", var], capture_output=True, text=True, timeout=10).stdout
            if out.strip():
                return out.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return os.environ.get(var)
