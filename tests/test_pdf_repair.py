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


def picky_mineru(calls):
    """只肯解析 PyMuPDF 重存过的副本：原文件报结构错误。"""
    privacy = fake_mineru("managed", "disabled")

    def run(cmd, **kwargs):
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


def test_parse_pdf_retries_with_a_repaired_copy_and_removes_it(tmp_path, monkeypatch):
    calls, logs = [], []
    monkeypatch.setattr(parse.subprocess, "run", picky_mineru(calls))
    cfg = cfg_for(tmp_path, malformed_pdf(tmp_path / "bad.pdf"))
    cfg.output.mkdir()
    md = parse.parse_pdf(cfg, "1-2,3", log=logs.append)
    assert md == "pages 1-2\n\npages 3"
    assert calls == ["bad.pdf", "source_repaired.pdf", "source_repaired.pdf"]          # 重试一次，后面的范围直接用副本
    assert "PyMuPDF" in logs[0] and len(logs) == 1
    assert not (cfg.output / "source_repaired.pdf").exists()                            # 解析完删掉
    assert re.search(rb"/Length \d+ /Length", cfg.input.read_bytes())                   # 原文件不动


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
    assert not (cfg.output / "source_repaired.pdf").exists()
