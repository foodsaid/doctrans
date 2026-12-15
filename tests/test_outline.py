"""书签结构：不同国家、年代、作者的写法都要认得出章；书签对不上正文时换方式或报警。"""
import pymupdf as fitz
import pytest

from doctrans import config, pipeline, preflight
from doctrans.inspect_pdf import suggest
from doctrans.structure import (chapter_test, flatten_parts, front_matter, missing_chapters, numbered_chapters, to_blocks,
                                usable_bookmarks)

TOPICS = ["Alpha Topic", "Beta Topic", "Gamma Topic"]


def book(chapters, numbered=True, extra=(), parts=None, root=False):
    """(书签, 章标题)。parts：{第几章前: 部分标题}。"""
    toc, page, base = [], 1, 1
    if root:
        toc, base = [(1, "The Whole Document", 1)], 2
    for i, title in enumerate(chapters, 1):
        if parts and i in parts:
            toc.append((base, parts[i], page))
        level = base + bool(parts)
        toc.append((level, title, page))
        for j, name in enumerate(("First", "Second"), 1):
            toc.append((level + 1, f"{i}.{j} {name} of {i}" if numbered else f"{name} of {i}", page + j))
        page += 3
    toc += [(base, title, page + k) for k, title in enumerate(extra)]
    return toc


def label(pattern, numbers=("1", "2", "3")):
    return [pattern.format(n=n, t=t) for n, t in zip(numbers, TOPICS)]


BOOKS = {
    "issue-77": book(label("{n} {t}"), extra=["Appendix A Terms"]),
    "issue-77-colon": book(label("{n} {t}"), extra=["Appendix A: Terms"]),
    "iso-annex": book(label("{n} {t}"), extra=["Annex A (normative) Terms", "Annex B (informative) Use"]),
    "german": book(label("{n} {t}"), extra=["Anhang A Begriffe"]),
    "numbers-only": book(label("{n} {t}")),
    "letter-appendix": book(label("{n} {t}"), extra=["A Terms"]),
    "chapter-word": book(label("Chapter {n} {t}"), extra=["Appendix A Terms"]),
    "roman": book(label("{n}. {t}", ("I", "II", "III"))),
    "roman-chapter": book(label("Chapter {n} {t}", ("I", "II", "III"))),
    "old-novel": book(label("CHAPTER {n}. {t}", ("I", "II", "III")), numbered=False),
    "spelled-out": book(label("Chapter {n}: {t}", ("One", "Two", "Three"))),
    "ordinal": book(label("{n} Kapitel. {t}", ("Erstes", "Zweites", "Drittes"))),
    "paragraph-sign": book(label("§ {n} {t}")),
    "russian": book(label("Глава {n}. {t}")),
    "chinese": book(label("第{n}章 {t}")),
    "no-chapter-number": book(TOPICS),
    "no-number": book(TOPICS, numbered=False),
    "parts": book(label("{n} {t}"), parts={1: "Part I Foo", 3: "Part II Bar"}),
    "parts-chapter": book(label("Chapter {n} {t}"), parts={1: "Part 1 Foo", 3: "Part 2 Bar"}),
    "unnamed-parts": book(label("{n} {t}"), parts={1: "Foundations", 3: "Practice"}),
    "root": book(label("{n} {t}"), extra=["Appendix A Terms"], root=True),
}


@pytest.mark.parametrize("name", BOOKS)
def test_chapters_are_top_level_whatever_the_book_calls_them(name):
    toc = BOOKS[name]
    doc = fitz.open()
    for _ in range(20):
        doc.new_page()
    doc.set_toc([list(entry) for entry in toc])
    _, _, words, headings = suggest(doc)
    md = "".join(f"<!-- page {p} of 20 -->\n\n## {t}\n\nSome body text of {t} goes here.\n\n" for _, t, p in toc)
    blocks = to_blocks(md, words or ["Chapter", "Appendix"], toc if headings == "bookmarks" else None, outline_pages=True)
    assert headings == "bookmarks"
    for topic in TOPICS:
        assert [b.count("#") for b in blocks if b.startswith("#") and b.endswith(topic)] == [1]
    assert [b.count("#") for b in blocks if b.startswith("#") and " of " in b] == [2] * 6        # 小节都是二级
    missing, expected = missing_chapters(toc, blocks, set(range(20)))
    assert missing == [] and expected >= 3
    first = blocks[front_matter(blocks)]
    assert first.startswith("#") and "Terms" not in first and "Begriffe" not in first             # 附录前面不是前置内容


def test_label_and_title_on_separate_lines():
    toc = [(1, "Chapter One: Alpha Topic", 1), (1, "第2章 Beta Topic", 2), (1, "Third", 3)]
    assert to_blocks("## Chapter One\n\n## Alpha Topic\n\nText.\n\n## 第2章\n\n## Beta Topic\n\nMore.", [], toc) == [
        "# Chapter One: Alpha Topic", "Text.", "# 第2章 Beta Topic", "More."]


def test_numbers_fill_in_what_the_bookmarks_lack():
    # 书签不带编号、正文带；书签只到章、正文有小节
    toc = [(1, "Introduction", 1), (2, "Scope", 1), (1, "Usage", 2)]
    md = "## Introduction\n\n## 1.1 Scope\n\nText.\n\n## Usage\n\n## 2.1 Starting up\n\n## 2.1 Starting up\n\nText."
    assert [b for b in to_blocks(md, [], toc) if b.startswith("#")] == [
        "# Introduction", "## 1.1 Scope", "# Usage", "## 2.1 Starting up", "#### 2.1 Starting up"]
    # 书签里有的编号在别处又出现（页眉、引用）：不另外定级
    toc = [(1, "1 Basics", 1), (2, "1.1 Scope", 1), (1, "2 More", 3)]
    md = "## 1 Basics\n\n## 1.1 Scope\n\nText.\n\n## 1.1 Scope of this\n\nText."
    assert to_blocks(md, [], toc)[-2] == "#### 1.1 Scope of this"


def test_parts_whose_children_are_sections_are_chapters():
    toc = [(1, "Part 1 General", 1), (2, "1.1 Scope", 1), (1, "Part 2 Use", 3), (2, "2.1 Start", 3)]
    assert flatten_parts(toc) == toc
    restart = [(1, "Basics", 1), (2, "1 One", 1), (2, "2 Two", 1), (1, "Usage", 3), (2, "1 One", 3)]   # 每章重新编号：是小节
    assert flatten_parts(restart) == restart


def test_useless_bookmarks_are_not_used():
    assert not usable_bookmarks([(1, "Table of Contents", 2)])
    assert not usable_bookmarks([(1, f"Page {n}", n) for n in range(1, 30)])
    assert not usable_bookmarks([(1, f"ch{n:02}.indd", n) for n in range(1, 9)])
    assert usable_bookmarks([(1, t, 1) for t in TOPICS])


def test_falls_back_to_numbers_when_bookmarks_do_not_match_the_text(tmp_path):
    cfg = config.Config(input=tmp_path / "a.pdf", output=tmp_path, chapter_words=["Chapter"], headings="bookmarks")
    md = "\n\n".join(f"## {n} {t}\n\nText." for n, t in enumerate(TOPICS, 1))
    split = lambda words: to_blocks(md, words)
    other = [(1, t, n) for n, t in enumerate(["Foreign one", "Foreign two", "Foreign three"], 1)]
    good = [(1, t, n) for n, t in enumerate(TOPICS, 1)]
    run = lambda toc: pipeline.numbers_instead(cfg, toc, to_blocks(md, [], toc), "1-9", 9, split)
    assert [b for b in run(other) if b.startswith("# ")] == ["# 1 Alpha Topic", "# 2 Beta Topic", "# 3 Gamma Topic"]
    assert run(good) is None
    assert numbered_chapters(["# 1 A", "# 3 B", "# 2 C"]) == 0                   # 编号不连续：按编号也不可信
    steps = "\n\n".join(f"## {t}\n\nText." for t in TOPICS)
    assert pipeline.numbers_instead(cfg, other, to_blocks(steps, [], other), "1-9", 9, lambda w: to_blocks(steps, w)) is None


def test_preflight_reports_missing_chapters(tmp_path):
    doc = fitz.open()
    for _ in range(80):
        doc.new_page()
    cfg = config.Config(input=tmp_path / "a.pdf", output=tmp_path)
    names = lambda blocks: [(level, name) for level, name, *_ in preflight.check(cfg, doc, blocks)]
    assert names(["#### Alpha", "Text."]) == [("warn", "没认出章")]
    assert names(["# Alpha", "Text.", "# Beta", "Text."]) == []
    doc.set_toc([[1, t, 5 * n] for n, t in enumerate(TOPICS, 1)])
    assert names([f"# {t}" for t in TOPICS]) == []
    assert names([f"# Chapter {n} {t}" for n, t in enumerate(TOPICS, 1)]) == []    # 正文多了章号也算对上
    assert names(["# Alpha Topic", "# Beta Topic", "#### Gamma Topic"]) == [("warn", "章标题对不上")]


def test_epub_numbered_chapters_with_only_appendix_words():
    is_chapter = chapter_test(["Appendix"])
    assert is_chapter("# 1 Basics") and is_chapter("# Appendix A Terms") and not is_chapter("## 1 Step")
    assert not chapter_test(["Chapter"])("# 1 Basics")
