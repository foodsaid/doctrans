"""每本书的运行状态：输出目录/status.json。dt status 和外部工具（脚本、n8n、监控）都读它。

字段：
- stage：解析 / 导出图片 / 体检 / 翻译 / 排版 / 质检 / 完成 / 失败
- done、total：当前阶段的进度（解析 PDF 时是页数，翻译时是批次数），没有时为 null
- started：本次运行开始时间；updated：最近一次有进展的时间；heartbeat：进程最近一次报到的时间（每 30 秒）
- pid、error（失败时）
判断卡死：heartbeat 停了 → 进程不在了或被挂起（电脑睡眠）；heartbeat 正常但 updated 很久没变 → 卡在某一步。
"""
import json
import os
import threading
import time
from pathlib import Path

NAME = "status.json"
HEARTBEAT = 30          # 秒
REPLACE_TRIES = 20      # Windows 上 status.json 正被读（dt status、杀毒软件扫描）时替换会失败：最多重试这么多次
REPLACE_WAIT = 0.05     # 秒，每次重试前等待
STALL_MINUTES = {       # 这么久没有进展就提示可能卡住（解析一个页范围本来就可能要几个小时）
    "解析": 240,
    "导出图片": 60,
    "体检": 10,
    "翻译": 40,         # 一批最多：读超时 15 分钟 + 重试预算 15 分钟
    "排版": 60,
    "质检": 10,
}


class Status:
    """with Status(输出目录) as st: st.stage("翻译", total=10); st.advance()。退出时写完成或失败。"""

    def __init__(self, folder):
        self.path = Path(folder) / NAME
        now = time.time()
        self.data = {"stage": "开始", "done": None, "total": None, "started": now, "updated": now,
                     "heartbeat": now, "pid": os.getpid(), "error": None}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._beat, daemon=True)

    def _write(self):
        """原子替换，读的一方不会读到写了一半的文件。Windows 上目标文件正被别的进程打开时替换会报
        PermissionError：短暂重试；仍不行就放弃这一次（状态文件只用来看进度，不能因此中断翻译）。"""
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            for attempt in range(REPLACE_TRIES):
                try:
                    os.replace(tmp, self.path)
                    return True
                except PermissionError:
                    if attempt + 1 < REPLACE_TRIES:
                        time.sleep(REPLACE_WAIT)
        except OSError:
            pass
        return False

    def update(self, **fields):
        with self._lock:
            now = time.time()
            self.data.update(fields, updated=now, heartbeat=now)
            self._write()

    def stage(self, name, total=None):
        self.update(stage=name, done=0 if total is not None else None, total=total)

    def advance(self, done=None):
        self.update(done=done if done is not None else (self.data["done"] or 0) + 1)

    def _beat(self):
        while not self._stop.wait(HEARTBEAT):
            with self._lock:
                self.data["heartbeat"] = time.time()
                self._write()

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.update()
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop.set()
        self._thread.join(timeout=5)
        if exc_type is None:
            self.update(stage="完成", done=None, total=None)
        else:
            self.update(stage="失败", error=f"{exc_type.__name__}: {exc}"[:500])


def read(folder):
    try:
        data = json.loads((Path(folder) / NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def describe(data, now=None):
    """status.json → 一行说明（含进度和卡死提示）。"""
    now = now or time.time()
    stage = data.get("stage", "?")
    text = stage
    if data.get("total"):
        text += f" {data.get('done') or 0}/{data['total']}"
    if stage in ("完成", "失败"):
        return text + (f"：{data['error']}" if data.get("error") else "")
    quiet = (now - data.get("heartbeat", now)) / 60
    idle = (now - data.get("updated", now)) / 60
    if quiet > 5:
        text += f"（进程已 {quiet:.0f} 分钟没有报到：可能已退出或电脑睡眠过）"
    elif idle > STALL_MINUTES.get(stage, 60):
        text += f"（已 {idle:.0f} 分钟没有进展，可能卡住了：看日志，必要时 dt stop 后重跑，已完成的部分不会丢）"
    else:
        text += f"（{idle:.0f} 分钟前有进展）"
    return text
