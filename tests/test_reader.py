"""读 MinerU 文档库的常驻进程（parse.Reader + mineru_reader.py）：用伪造的 mineru 包和启动脚本，不依赖真实服务。"""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from doctrans import parse

FAKE_SERVICE = '''
import os
from pathlib import Path
from types import SimpleNamespace as NS
HERE = Path(__file__).parent

def note(name):
    with open(HERE / name, "a") as f:
        f.write("x")

def load_pages_from_done_batches(data_dir, sha256, tier, rows, *, requested_page_numbers=None, image_sources_by_page=None):
    note("loaded")
    if image_sources_by_page is not None:
        image_sources_by_page[0] = "source"
    return ["page"]

class ContentReadService:
    def __init__(self, db, *, data_dir, latex_delimiters):
        assert (db.path, data_dir, latex_delimiters) == ("library.db", "library", "latex")
        print("library noise")                      # 混进标准输出的杂音不能弄乱回复
        note("started")

    async def read_locator(self, locator, *, format="markdown", image_format="jpeg", no_marker=False):
        assert no_marker
        if "die" in locator:
            os._exit(3)
        if "bad" in locator:
            raise ValueError("boom")
        sources = {} if format == "image" else None
        pages = load_pages_from_done_batches("library", "abc", "standard", [{"done_at": 1}],
                                             requested_page_numbers={1}, image_sources_by_page=sources)
        assert pages == ["page"]
        if format == "markdown":
            return NS(content=f"块 {locator}", asset=None)
        assert image_format == "png" and sources == {0: "source"}
        path = HERE / "asset"
        path.write_bytes(locator.encode() + b"0" * (10 if "tiny" in locator else 2000))
        return NS(content=None, asset=NS(path=str(path)))
'''
FAKE_MODULES = {
    "__init__.py": "", "doclib/__init__.py": "", "doclib/core/__init__.py": "", "doclib/services/__init__.py": "",
    "config.py": ("from types import SimpleNamespace as NS\n"
                  "def get_config():\n"
                  "    return NS(doclib=NS(sqlite=NS(path='library.db'), data_dir='library'), render=NS(latex_delimiters='latex'))\n"),
    "doclib/core/db.py": "class DatabaseManager:\n    def __init__(self, path, cfg):\n        self.path = path\n",
    "doclib/services/content_read_svc.py": FAKE_SERVICE,
}


@pytest.fixture
def library(tmp_path, monkeypatch, no_mineru_reader):
    """伪造的 MinerU：常驻进程能导入的 mineru 包，和逐次调用的 mineru read（记下被调用的块）。"""
    for name, text in FAKE_MODULES.items():
        path = tmp_path / "site" / "mineru" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    services = tmp_path / "site" / "mineru" / "doclib" / "services"
    script = tmp_path / "reader.py"  # -I 下不认 PYTHONPATH：在前面补上伪造包的位置
    source = Path(parse.__file__).with_name("mineru_reader.py").read_text(encoding="utf-8")
    script.write_text(f"import sys\nsys.path.insert(0, {str(tmp_path / 'site')!r})\n" + source, encoding="utf-8")

    real_popen, checks, cli = subprocess.Popen, [], []
    monkeypatch.setattr(parse, "_start_reader", no_mineru_reader)
    monkeypatch.setattr(parse, "check_local_only", checks.append)
    monkeypatch.setattr(parse, "mineru_python", lambda mineru: sys.executable)
    monkeypatch.setattr(parse.subprocess, "Popen", lambda cmd, **kw: real_popen([*cmd[:-1], script], **kw))

    def run(cmd, timeout):
        cli.append(cmd[2])
        if "unreadable" in cmd[2]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: cannot identify image file <x>")
        if "broken" in cmd[2]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: block not found")
        if "-o" in cmd:
            Path(cmd[-1]).write_bytes(b"cli" + b"0" * 2000)
        return subprocess.CompletedProcess(cmd, 0, stdout="cli", stderr="")

    monkeypatch.setattr(parse, "_run", run)
    out = tmp_path / "work"
    out.mkdir()
    cfg = type("Cfg", (), {"output": out, "mineru": "mineru"})()
    count = lambda name: len((services / name).read_text()) if (services / name).exists() else 0
    return type("Library", (), {"cfg": cfg, "cli": cli, "checks": checks, "services": services,
                                "count": staticmethod(count)})


def image(name):
    return f"![](doc:abc/tier:standard/{name})"


def test_images_come_from_one_process_in_document_order(library):
    progress, skipped = [], []
    md = "\n".join(["a", image("page:2/block:1"), "b", image("page:2/block:tiny"), image("page:3/block:bad_unreadable"),
                    image("page:1/block:9"), "c"])
    out = parse.export_images(library.cfg, md, lambda d, t: progress.append((d, t)), skipped)
    assert out == "a\n![](images/page_2_block_1.png)\nb\n![](images/page_1_block_9.png)\nc"
    assert progress == [(i, 4) for i in range(5)]
    assert skipped == ["doc:abc/tier:standard/page:3/block:bad_unreadable"]
    assert library.count("started") == library.count("loaded") == 1             # 一个进程，整本解析结果只载入一次
    assert library.checks == ["mineru"] and not (library.services / "asset").exists()  # MinerU 临时目录里不留图
    assert library.cli == skipped                                                # 只有没读成的那块改用 mineru read
    images = library.cfg.output / "images"
    assert sorted(p.name for p in images.iterdir()) == ["page_1_block_9.png", "page_2_block_1.png",
                                                         "page_2_block_tiny.png", "page_3_block_bad_unreadable.png"]
    # 续跑：文件都在，一张都不再导出，也不启动进程
    assert parse.export_images(library.cfg, md) == out
    assert library.count("started") == 1 and len(library.cli) == 1


def test_a_dead_reader_falls_back_to_mineru_read(library):
    md = "\n".join(image(f"page:{n}/block:{b}") for n, b in [(1, 1), (2, "die"), (3, 1)])
    assert parse.export_images(library.cfg, md).count("images/") == 3
    assert [c.rsplit("/", 2)[1] for c in library.cli] == ["page:2", "page:3"]    # 退出之后的都逐次调用，不再重启
    assert (library.cfg.output / "images" / "page_3_block_1.png").read_bytes().startswith(b"cli")


def test_other_errors_still_stop_the_export_and_leave_no_file(library):
    with pytest.raises(RuntimeError, match="block not found"):
        parse.export_images(library.cfg, image("page:1/block:bad_broken"))
    assert not (library.cfg.output / "images" / "page_1_block_bad_broken.png").exists()


def test_mineru_image_numbers_do_not_reach_the_text():
    """MinerU 4.5 的真实输出：段落里的小图有编号链接，图上方多一段编号。"""
    md = ("Click the button[\\[IMG-1\\]](#mineru-inline-p5-img-1) to save, then press[\\[IMG-2\\]](#mineru-inline-p5-img-2) to close.\n\n"
          "[IMG-1]\n\n![Image block](doc:abc1234/tier:standard/page:5/block:2)\n\n"
          "[IMG-2]\n\n![Image block](doc:abc1234/tier:standard/page:5/block:3)\n\nNext paragraph.")
    assert parse.drop_image_numbers(md) == (
        "Click the button to save, then press to close.\n\n![Image block](doc:abc1234/tier:standard/page:5/block:2)\n\n"
        "![Image block](doc:abc1234/tier:standard/page:5/block:3)\n\nNext paragraph.")
    own = "[IMG-1]\n\n![Image block](doc:abc1234/tier:standard/page:5/block:2)\n\nSee [IMG-1] and [x](#a)."
    assert parse.drop_image_numbers(own) == own                                  # 原书自己写的编号不动


def test_text_read_off_a_seal_does_not_reach_the_text():
    """MinerU 4.5 的真实输出：印章单独成图，后面附一段折叠的章文。"""
    seal = "![Image block](doc:d6641ab/tier:standard/page:2/block:3)"
    details = "<details>\n<summary>seal</summary>\n\nAPPROVED\n\nACME CO\n</details>"
    assert parse.drop_image_text(f"Before.\n\n{seal}\n\n{details}\n\nAfter.\n\n{seal}\n\n{details}") == (
        f"Before.\n\n{seal}\n\nAfter.\n\n{seal}")
    own = f"{seal}\n\nText.\n\n{details}"
    assert parse.drop_image_text(own) == own                                     # 不是紧跟在图片后面的不动


def test_blocks_are_read_as_text(library):
    with parse.Reader(library.cfg) as reader:
        assert reader.read("doc:abc/page:1").stdout == "块 doc:abc/page:1"
        assert reader.read("doc:abc/bad").stdout == "cli"
        process = reader.proc
    assert process.poll() is not None                                            # 用完就退出


def test_reader_without_mineru_python_uses_the_command(library, monkeypatch):
    monkeypatch.setattr(parse, "mineru_python", lambda mineru: None)
    with parse.Reader(library.cfg) as reader:
        assert reader.read("doc:abc/page:1").stdout == "cli" and reader.proc is None


def test_finding_the_python_mineru_runs_on(tmp_path, monkeypatch):
    python = tmp_path / "tools" / "mineru" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    launcher = tmp_path / "bin" / "mineru.exe"
    launcher.parent.mkdir()
    (launcher.parent / "python.exe").write_bytes(b"")                            # 旁边另有一个不相干的 python
    monkeypatch.setattr(parse.shutil, "which", lambda name: str(launcher))
    launcher.write_bytes(b"MZ\0binary#!\0" + os.fsencode(python) + b"PK\3\4__main__.py#!" + os.fsencode(python)
                         + b"\r\nimport sys\r\n")                                # uv 的 Windows 启动器
    assert parse.mineru_python("mineru") == python
    launcher.write_bytes(b"#!/bin/sh\n'''exec' ...\n")                           # 路径太长时转一道 /bin/sh
    assert parse.mineru_python("mineru") == launcher.parent / "python.exe"
    monkeypatch.setattr(parse.shutil, "which", lambda name: None)
    assert parse.mineru_python("mineru") is None
