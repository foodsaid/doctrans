"""书稿、译文和 MinerU 的文档副本只给本人看：工作区和 ~/.mineru 的权限收紧到 700。

只管这两个目录本身：里面的文件和子目录不用一个个改，上级目录别人进不来，就读不到。
Windows 的家目录默认只有本人能访问（ACL），不处理。
"""
import os
import stat
from pathlib import Path

PRIVATE = 0o700


def exposed(path):
    """目录存在、且同组或其他账户有任何权限（能列出、进入或写入）时返回它的权限位，否则 None。"""
    if os.name == "nt":
        return None
    try:
        mode = stat.S_IMODE(Path(path).stat().st_mode)
    except OSError:
        return None
    return mode if mode & 0o077 else None


def lock_down(path):
    """去掉同组和其他账户的权限，返回原来的权限位；本来就只有本人能访问时返回 None。"""
    mode = exposed(path)
    if mode is None:
        return None
    os.chmod(path, mode & ~0o077 | stat.S_IRWXU)
    return mode


def private_dirs(workspace):
    return [Path(workspace), Path.home() / ".mineru"]
