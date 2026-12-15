"""让 WeasyPrint 找得到 Homebrew 装的 Pango。

Apple 芯片上 Homebrew 装在 /opt/homebrew，uv 装的 Python 不查那里：Pango 明明装好了，导入 weasyprint 还是报
「cannot load library 'libgobject-2.0-0'」。库只在导入时加载，所以只在导入期间补上查找路径，不影响之后启动的子进程。"""
import contextlib
import os
import sys
from pathlib import Path

VARIABLE = "DYLD_FALLBACK_LIBRARY_PATH"


@contextlib.contextmanager
def homebrew_libraries(platform=sys.platform):
    prefixes = [os.environ.get("HOMEBREW_PREFIX"), "/opt/homebrew", "/usr/local"]
    found = [str(Path(p) / "lib") for p in dict.fromkeys(prefixes) if p and (Path(p) / "lib").is_dir()]
    if platform != "darwin" or not found:
        yield
        return
    before = os.environ.get(VARIABLE)
    # 用户自己设过的排在前面；没设过时补上系统默认的几处，设了这个变量它们就不再自动查
    os.environ[VARIABLE] = ":".join(([before] if before else []) + found + ([] if before else ["/usr/lib"]))
    try:
        yield
    finally:
        if before is None:
            del os.environ[VARIABLE]
        else:
            os.environ[VARIABLE] = before
