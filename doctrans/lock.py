"""运行锁和进程身份。

- 每个输出目录一把锁（.lock）：同一本书同时只能有一个进程在跑，否则两个进程交错追加缓存会把它写坏。
- 后台任务一把全局锁：两个终端同时 dt 也只会有一个任务真正开始。
- 锁文件里记 pid 和进程启动时间。进程被 kill -9、机器断电后锁会残留；pid 被别的进程复用时，
  启动时间对不上，就知道锁已失效。dt stop 也靠它确认要停的确实是 doctrans 的进程。
- 容器：每个容器有自己的 PID 命名空间，别的容器（或宿主机）里的 pid 在这里查不到，不能据此判定锁失效。
  所以锁里还记 PID 命名空间和开机标识；持锁进程每分钟刷新一次锁文件的修改时间。
  对方在别的命名空间时，按这个心跳判断：3 分钟没刷新才算失效（机器重启过则直接失效）。
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path


def start_time(pid):
    """进程的启动时间（字符串，只用来比较是否同一个进程）；查不到返回 None。"""
    try:
        if sys.platform.startswith("linux"):
            stat = Path(f"/proc/{pid}/stat").read_text()
            return stat.rsplit(")", 1)[1].split()[19]  # 第 22 个字段 starttime
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).StartTime.Ticks"],
                                 capture_output=True, text=True, errors="replace", timeout=20).stdout.strip()
            return out or None
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        return out.stdout.strip() or None
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


def listed_by_tasklist(out, pid):
    """tasklist /FO CSV 的输出（字节）里有没有这个 PID。按字节比：进程不存在时 tasklist 打一行本地化提示（中文系统是 GBK），
    按 UTF-8 解码会失败，Windows 上这个异常被读取线程吞掉，stdout 成了 None。"""
    return f'"{pid}"'.encode() in (out or b"")


def pid_exists(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True).stdout
        return listed_by_tasklist(out, pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


HEARTBEAT = 60  # 秒：持锁期间刷新锁文件修改时间的间隔


def _read_link(path):
    try:
        return os.readlink(path)
    except (OSError, AttributeError):
        return None


def namespace():
    """(开机标识, PID 命名空间)：只在 Linux 上有；同一台机器的宿主机和各容器开机标识相同、命名空间不同。"""
    if not sys.platform.startswith("linux"):
        return None, None
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        boot = None
    return boot, _read_link("/proc/self/ns/pid")


def identity(pid=None):
    pid = pid or os.getpid()
    boot, pidns = namespace()
    return {"pid": pid, "start": start_time(pid), "boot": boot, "pidns": pidns}


def is_foreign(ident):
    """记录里的进程在别的 PID 命名空间（别的容器或宿主机）：本进程看不到它的 pid。"""
    boot, pidns = namespace()
    return bool(ident.get("pidns") and pidns and ident["pidns"] != pidns and ident.get("boot") == boot)


def is_alive(ident, touched=None):
    """记录里的进程是否还在、且就是当初那个进程（pid 没被复用）。
    touched：持锁方心跳刷新的文件修改时间；对方在别的命名空间时只能靠它判断。"""
    boot, pidns = namespace()
    if ident.get("boot") and boot and ident["boot"] != boot:
        return False  # 机器重启过：当初的进程肯定不在了
    if is_foreign(ident):
        return touched is not None and time.time() - touched < 3 * HEARTBEAT
    pid = ident.get("pid")
    if not isinstance(pid, int) or not pid_exists(pid):
        return False
    recorded = ident.get("start")
    return recorded is None or start_time(pid) in (None, recorded)


class Busy(RuntimeError):
    """锁被另一个仍在运行的进程持有。"""


class Lock:
    """with Lock(路径, 说明): ...。拿不到锁抛 Busy；残留的失效锁自动清掉。"""

    def __init__(self, path, what=""):
        self.path = Path(path)
        self.what = what
        self.held = False
        self._stop = threading.Event()

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(3):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                holder = self.holder()
                if holder and is_alive(holder, self._mtime()):
                    where = "另一个容器或宿主机上的" if is_foreign(holder) else ""
                    raise Busy(f"{self.what or self.path} 正被{where}另一个进程使用（pid {holder['pid']}，"
                               f"{time.strftime('%m-%d %H:%M', time.localtime(holder.get('since', 0)))} 开始）") from None
                if holder is None and time.time() - self._mtime() < 5:
                    time.sleep(0.2)  # 对方刚创建、还没写完内容
                    continue
                self.path.unlink(missing_ok=True)  # 残留的失效锁
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({**identity(), "since": time.time()}, f)
            self.held = True
            self._stop = threading.Event()  # 每次持锁一个新的：上一次的心跳线程不会被续上
            threading.Thread(target=self._beat, args=(self._stop,), daemon=True).start()
            return self
        raise Busy(f"{self.what or self.path} 拿不到锁，请稍后重试")

    def _beat(self, stop):
        while not stop.wait(HEARTBEAT):
            try:
                os.utime(self.path)
            except OSError:
                pass

    def _mtime(self):
        try:
            return self.path.stat().st_mtime
        except OSError:
            return 0

    def holder(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def release(self):
        self._stop.set()
        if self.held:
            holder = self.holder()
            if holder and holder.get("pid") == os.getpid():
                self.path.unlink(missing_ok=True)
            self.held = False

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
