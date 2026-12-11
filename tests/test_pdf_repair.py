"""MinerU 读不了结构不规范的 PDF 时，用 PyMuPDF 重存的副本重试。用伪 MinerU，不依赖真实服务。"""
import re
import subprocess
from pathlib import Path

import pymupdf as fitz
import pytest

from doctrans import parse

from .test_guards import fake_mineru


def malformed_pdf(path, pages=3):
    """每页的内容流字典里多一个重复的 /Length 键（MinerU 遇到会报 Multiple definitions in dictionary）。"""
    doc = fitz.open()
    for n in range(pages):
        doc.new_page().insert_text((72, 72), f"Seite {n + 1}")
    data = doc.tobytes(garbage=1, deflate=False)
    data, count = re.subn(rb"/Length (\d+)", rb"/Length \1 /Length \1", data)
    assert count
    path.write_bytes(data)
    return path


def picky_mineru(calls, copy=None):
    """只肯解析 PyMuPDF 重存过的副本：原文件报结构错误。导出图片时要读解析过的文件（copy），它不在就报错。"""
    privacy = fake_mineru("managed", "disabled")

    def run(cmd, **kwargs):
        if cmd[1] == "read":
            calls.append("read")
            if copy is not None and not copy.exists():
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: No active source file found for this document.")
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"\x89PNG" + b"0" * 2000)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd[1] != "parse":
            return privacy(cmd, **kwargs)
        src = Path(cmd[2])
        calls.append(src.name)
        if re.search(rb"/Length \d+ /Length", src.read_bytes()):
            return subprocess.CompletedProcess(cmd, 1, stdout="",
                                               stderr="Error: Multiple definitions in dictionary at byte 0x16bd for key /Length")
        Path(cmd[cmd.index("-o") + 1]).write_text(f"pages {cmd[cmd.index('--pages') + 1]}", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    return run


def cfg_for(tmp_path, src):
    return type("Cfg", (), {"output": tmp_path / "work", "input": src, "mineru": "mineru", "name": "t"})()


def test_repaired_copy_keeps_pages_and_drops_duplicate_keys(tmp_path):
    src = malformed_pdf(tmp_path / "bad.pdf")
    out = parse.repaired_pdf(src, tmp_path / "fixed.pdf")
    assert out and fitz.open(out).page_count == 3
    assert not re.search(rb"/Length \d+ /Length", out.read_bytes())
    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"not a pdf")
    assert parse.repaired_pdf(junk, tmp_path / "junk-fixed.pdf") is None               # PyMuPDF 也打不开：放弃
    assert not (tmp_path / "junk-fixed.pdf").exists()


def test_parse_pdf_retries_with_a_repaired_copy_and_removes_it_after_images(tmp_path, monkeypatch):
    calls, logs = [], []
    cfg = cfg_for(tmp_path, malformed_pdf(tmp_path / "bad.pdf"))
    cfg.output.mkdir()
    copy = cfg.output / "source_repaired.pdf"
    monkeypatch.setattr(parse.subprocess, "run", picky_mineru(calls, copy))
    md = parse.parse_pdf(cfg, "1-2,3", log=logs.append)
    assert md == "pages 1-2\n\npages 3"
    assert calls == ["bad.pdf", "source_repaired.pdf", "source_repaired.pdf"]          # 重试一次，后面的范围直接用副本
    assert "PyMuPDF" in logs[0] and len(logs) == 1
    assert copy.exists()                                                                 # 导出图片还要用
    image = "![](doc:abc/tier:standard/page:1/block:1)"
    assert parse.export_pdf_images(cfg, f"{md}\n\n{image}").endswith("](images/page_1_block_1.png)")
    assert not copy.exists()                                                             # 导出完删掉
    assert re.search(rb"/Length \d+ /Length", cfg.input.read_bytes())                   # 原文件不动

    # 续跑：解析有缓存、副本已删，图片还没导完：在原位置重新生成副本再导出，导完再删
    (cfg.output / "images" / "page_1_block_1.png").unlink()
    calls.clear()
    assert "images/page_1_block_1.png" in parse.export_pdf_images(cfg, parse.parse_pdf(cfg, "1-2,3") + "\n\n" + image)
    assert calls == ["read", "read"] and not copy.exists()


def test_parse_pdf_reports_the_original_error_when_repair_does_not_help(tmp_path, monkeypatch):
    privacy = fake_mineru("managed", "disabled")

    def broken(cmd, **kwargs):
        if cmd[1] != "parse":
            return privacy(cmd, **kwargs)
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Error: something else")

    monkeypatch.setattr(parse.subprocess, "run", broken)
    good = tmp_path / "good.pdf"
    doc = fitz.open()
    doc.new_page()
    doc.save(good)
    cfg = cfg_for(tmp_path, good)
    cfg.output.mkdir()
    with pytest.raises(parse.ParseFailed, match="something else"):
        parse.parse_pdf(cfg, "1")
    assert not (cfg.output / "source_repaired.pdf").exists()                            # 失败时不留副本
