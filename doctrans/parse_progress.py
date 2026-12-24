"""解析进度：MinerU 没有进度接口，从它解析端的日志里读「第几批、哪些页」和「公式和表格识别了多少块」。
公式多的书、扫描件一批要几十分钟，没有进度看起来像卡死。只取日志里的数字；日志读不到、格式变了就不报进度，不影响解析。"""
import re
import threading
from pathlib import Path

LOG = Path(".mineru") / "logs" / "doclib.parse-server.stderr.log"  # 在用户主目录下
POLL = 5          # 秒：多久看一次日志
WINDOW = re.compile(r"processing window (\d+)/(\d+): pages (\d+)-(\d+)/(\d+)")
BLOCKS = re.compile(r"VLM Predict:[^\r\n]*?\| *(\d+)/(\d+) \[")
KEEP = 400        # 字符：一次没读全的行留到下次接着看


def page_count(pages):
    """「2-7,12」这样的页码范围一共几页。"""
    ends = [[int(n) for n in part.split("-")] for part in pages.split(",")]
    return sum(e[-1] - e[0] + 1 for e in ends)


class Watch:
    """with Watch(页数, report)：解析这几页期间，有进展时调用 report(已完成页数, 说明)。
    别的程序同时用这个 MinerU 时，总页数对不上的不算。"""

    def __init__(self, pages, report, path=None, poll=POLL):
        self.pages, self.report, self.poll = pages, report, poll
        self.path = path or Path.home() / LOG
        self.offset, self.tail, self.window, self.last = self._size(), "", None, None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _size(self):
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def _new_text(self):
        """上次看过之后新写的内容。日志变短说明换了新文件，从头看。"""
        if self._size() < self.offset:
            self.offset, self.tail = 0, ""
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        self.offset += len(data)
        return data.decode("utf-8", "replace")

    def check(self):
        try:
            text = self._new_text()
        except OSError:
            return
        if not text:
            return
        text, blocks = self.tail + text, None
        self.tail = text[-KEEP:]
        for m in sorted([*WINDOW.finditer(text), *BLOCKS.finditer(text)], key=lambda m: m.start()):
            numbers = tuple(map(int, m.groups()))
            if m.re is WINDOW:
                self.window, blocks = numbers if numbers[4] == self.pages else None, None
            else:
                blocks = numbers
        if self.window is None:
            return
        index, count, first, end, _ = self.window
        done, note = first - 1, f"第 {index}/{count} 批" if count > 1 else ""
        if blocks and blocks[1]:
            done += (end - first + 1) * blocks[0] // blocks[1]
            note += "，" * bool(note) + f"公式和表格 {blocks[0]}/{blocks[1]}"
        elif self.last and self.last[0] >= done:
            return  # 同一批里没有新的识别进度
        if (done, note) != self.last:
            self.last = done, note
            self.report(done, note)

    def _loop(self):
        while not self._stop.wait(self.poll):
            self.check()

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
