"""试译：选哪一段、不碰整本的成品和缓存。"""
from pathlib import Path

import pytest

from doctrans import auto, config, trial
from doctrans.structure import to_blocks


def test_pdf_trial_starts_at_the_first_numbered_chapter():
    toc = [(1, "Cover", 1), (1, "Contents", 7), (2, "Preface", 13), (2, "1: Introduction", 19), (3, "1.1 Tools", 20),
           (2, "2: Loading", 60)]
    assert trial.pdf_pages(toc, "1-6,13-312", 321) == "19-38"
    assert trial.pdf_pages([(1, "Chapter 1 A", 5), (1, "Chapter 2 B", 30)], "1-10,21-90", 90) == "5-10,21-34"
    assert trial.pdf_pages([], "all", 300) == "31-50"                    # 没有书签：跳过开头一成
    assert trial.pdf_pages([(1, "1 A", 95), (1, "2 B", 99)], "all", 100) == "81-100"
    assert trial.pdf_pages(toc, "1-12", 321) == "1-12"                   # 本来就不到 20 页


def test_epub_trial_takes_the_first_real_chapter():
    para = "Some text in the book. " * 20
    chapter = "\n\n".join([para] * 100)
    md = f"# Copyright\n\nShort.\n\n# Preface\n\n{chapter}\n\n# 1 Basics\n\n{chapter}\n\n# 2 Next\n\n{chapter}\n"
    out = trial.first_chapter(md, 1)
    assert out.startswith("# 1 Basics") and "# 2 Next" not in out
    assert trial.CHARS * 0.9 < len(out) < trial.CHARS * 1.1
    split = f"# Preface\n\n{chapter}\n\n# 1 Basics\n\nShort intro.\n\n# 1.1 Scope\n\n{chapter}\n"   # 每个小节一个文件
    assert "# 1.1 Scope" in trial.first_chapter(split, 1) and len(trial.first_chapter(split, 1)) > trial.CHARS * 0.9
    toc = "# 1 Basics\n\n## [1.1 Scope](#a)\n\n## [1.2 More](#b)"                    # 目录页；章标题比前言高一级
    out = trial.first_chapter(f"{toc}\n\n## Preface\n\n{chapter}\n\n# 1 Basics\n\n{chapter}\n", 2)
    assert out.startswith("# 1 Basics\n\nSome text")
    assert trial.first_chapter("Just text.\n", 1) == "Just text.\n"


def test_trial_never_writes_into_the_full_book(tmp_path):
    cfg = config.Config(input=tmp_path / "book.epub", output=tmp_path / "work" / "book")
    t = trial.trial_config(cfg)
    assert t.trial and t.output == tmp_path / "work" / "book" / "trial" and t.name == "book"
    assert not cfg.trial and cfg.output == tmp_path / "work" / "book"


def test_trial_takes_one_book(monkeypatch):
    monkeypatch.setattr(auto, "resolve", lambda arg: [Path("a.pdf"), Path("b.pdf")])
    with pytest.raises(SystemExit, match="一次只译一本"):
        trial.start("inbox")


def test_part_bookmarks_with_a_roman_number_and_a_colon():
    toc = [(1, "PART I: Concepts", 1), (2, "1 Basics", 2), (1, "PART II: Configuration", 5), (2, "2 Setup", 6)]
    md = "PART I\n\n**Concepts**\n\n## Chapter 1 Basics\n\nText.\n\nPART II\n\n**Configuration**\n\n## Chapter 2 Setup\n\nText."
    assert to_blocks(md, ["PART"], toc) == ["# PART I Concepts", "## 1 Basics", "Text.", "# PART II Configuration",
                                            "## 2 Setup", "Text."]
