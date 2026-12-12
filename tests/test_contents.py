"""没有书签的 PDF：按印刷目录定标题层级，去掉每页同一位置重复的版面元素（侧边导航栏、页眉）。
用合成文档，不依赖真实书或 MinerU。"""
import re

import pymupdf as fitz

from doctrans import layout
from doctrans.inspect_pdf import suggest
from doctrans.structure import printed_contents, to_blocks

CHAPTERS = ["Introduction", "Market Research", "Licensing"]


def test_printed_contents_reads_levels_and_removes_the_contents_page():
    md = "\n\n".join([
        "## Guide", "<!-- page 2 of 9 -->", "## Contents",
        "- 1. Introduction 3\n- 2. Market Research 5\n- 2.1 Questions to Test 6\n- 2.2 Existing Suppliers 6",
        "- 3. Licensing ........ 8\n- Appendix … 9",
        "<!-- page 3 of 9 -->", "## Introduction", "Text 12",
    ])
    outline, rest = printed_contents(md)
    assert outline == [(1, "1 Introduction", 3), (1, "2 Market Research", 5), (2, "2.1 Questions to Test", 6),
                       (2, "2.2 Existing Suppliers", 6), (1, "3 Licensing", 8), (1, "Appendix", 9)]
    assert "Contents" not in rest and "Questions to Test" not in rest and "Text 12" in rest   # 正文不动
    assert printed_contents("## Contents\n\n- 1. A 3\n- 2. B 5\n- 3. C 4\n- 4. D 7") == ([], "## Contents\n\n- 1. A 3\n- 2. B 5\n- 3. C 4\n- 4. D 7")  # 页码倒退、不够 5 条：不算目录
    assert printed_contents("Version 2\n\nWindows 10\n\nText")[0] == []


def slide_deck(path, pages=8):
    """每页左边一条导航栏（编号和章名分两行，长章名折行），右边是正文；第 2 页是印刷目录。没有书签。"""
    doc = fitz.open()
    for n in range(pages):
        page = doc.new_page(width=800, height=450)
        y = 40
        for i, name in enumerate(CHAPTERS, start=1):
            page.insert_text((20, y), f"{i}.", fontsize=9)
            page.insert_text((20, y + 12), name, fontsize=9)
            y += 40
        page.insert_text((300, 20), "The Guide", fontsize=9)
        if n == 1:
            page.insert_text((300, 80), "Contents", fontsize=20)
            for i, (name, p) in enumerate(zip([*CHAPTERS, "Glossary", "Index"], [3, 5, 7, 8, 8]), start=1):
                page.insert_text((300, 100 + 20 * i), f"{i}. {name}", fontsize=11)
                page.insert_text((700, 100 + 20 * i), str(p), fontsize=11)
        elif n in (2, 4, 6):
            page.insert_text((300, 80), CHAPTERS[(n - 2) // 2], fontsize=24)   # 章名页：大字，不在导航栏的位置
            page.insert_text((300, 120), f"Body text on page {n + 1}.", fontsize=11)
        else:
            page.insert_text((300, 120), f"Body text on page {n + 1}.", fontsize=11)
    doc.save(path)
    return path


def test_furniture_drops_the_side_navigation_but_keeps_real_headings(tmp_path):
    doc = fitz.open(slide_deck(tmp_path / "deck.pdf"))
    is_furniture = layout.furniture(doc, range(doc.page_count))
    for block in ["The Guide", "## 2.", "2.", "Market Research", "2. Market Research", "## 2. Market Research",
                  "1.\nIntroduction\n2.\nMarket Research"]:
        assert is_furniture(block), block
    for block in ["## Market Research", "**Market Research**", "Body text on page 3.",       # 章名页上的真标题
                  "Market research shows that the guide is useful.", "![](images/x.png)"]:
        assert not is_furniture(block), block
    assert layout.furniture(doc, range(3)) is None                                         # 页数太少：不判断


def test_no_bookmark_deck_gets_chapters_from_printed_contents(tmp_path):
    doc = fitz.open(slide_deck(tmp_path / "deck.pdf"))
    assert doc.get_toc() == []
    pages, _, words, headings = suggest(doc)
    assert headings == "contents" and words == []                                          # inspect 自动选用印刷目录
    md = "\n\n".join([
        "<!-- page 1 of 8 -->", "The Guide", "1.", "Introduction", "## 2.", "Market Research",
        "<!-- page 2 of 8 -->", "The Guide", "## Contents",
        "- 1. Introduction 3\n- 2. Market Research 5\n- 3. Licensing 7\n- 4. Glossary 8\n- 5. Index 8",
        "<!-- page 3 of 8 -->", "1. Introduction", "## Introduction", "Body text on page 3.",
        "<!-- page 5 of 8 -->", "## 2.", "Market Research", "## Market Research", "Body text on page 5.",
        "<!-- page 7 of 8 -->", "## 3. Licensing", "Licensing", "## Licensing", "Body text on page 7.",
    ])
    outline, md = printed_contents(md)
    blocks = to_blocks(md, words, outline, furniture=layout.furniture(doc, range(doc.page_count)))
    assert [b for b in blocks if b.startswith("#")] == ["# 1 Introduction", "# 2 Market Research", "# 3 Licensing"]
    assert blocks.count("Body text on page 5.") == 1 and len(blocks) == 6


def test_garbled_ocr_text_layer_is_reported(tmp_path, capsys):
    """扫描件自带的 OCR 层认错时满是符号碎片：inspect 要提示按扫描件对待，正常文字层不提示。"""
    from doctrans.inspect_pdf import inspect, text_layer_quality
    garbled, clean = fitz.open(), fitz.open()
    junk = "_'\" =.'(:+_-) ._ \\_ k_ -._ 1o / -1 V'_ (_**) =1--_ M_\\ l \"-k--_-) _-_f_-t--_ " * 3
    prose = "The pressure ratio across a shock wave depends on the Mach number of the free stream flow. " * 3
    for doc, text in ((garbled, junk), (clean, prose)):
        for _ in range(6):
            doc.new_page().insert_textbox(fitz.Rect(50, 50, 550, 700), text, fontsize=10)
    assert text_layer_quality(garbled) < 0.5 < 0.85 < text_layer_quality(clean)
    garbled.save(tmp_path / "scan.pdf")
    clean.save(tmp_path / "book.pdf")
    inspect(tmp_path / "scan.pdf", tmp_path / "configs")
    assert "文字层像是乱码" in capsys.readouterr().out
    inspect(tmp_path / "book.pdf", tmp_path / "configs")
    assert "乱码" not in capsys.readouterr().out


def book_with_catalogue(path, ads=3):
    """没有书签的老书：正文之后是印刷厂署名、出版社广告目录（开本、价格、版次）和图书馆借书卡。"""
    doc = fitz.open()
    for n in range(10):
        page = doc.new_page()
        page.insert_textbox(fitz.Rect(50, 50, 550, 800), f"Body text on page {n + 1}. " * 40, fontsize=10)
    doc.new_page().insert_text((50, 80), "PRINTED BY SOME PRINTER LIMITED", fontsize=10)
    for n in range(ads):
        page = doc.new_page()
        entries = [f"Author ({n}{k}). A BOOK TITLE NUMBER {k}. Tenth Edition. Cr. 8vo. 7s. 6d. net." for k in range(12)]
        page.insert_textbox(fitz.Rect(50, 50, 550, 800), "\n".join(entries), fontsize=9)
    doc.new_page()
    doc.new_page().insert_text((50, 80), "PLEASE DO NOT REMOVE CARDS FROM THIS POCKET", fontsize=10)
    doc.save(path)
    return path


def test_suggest_leaves_out_the_publishers_catalogue_at_the_end(tmp_path):
    doc = fitz.open(book_with_catalogue(tmp_path / "old.pdf"))
    assert suggest(doc)[0] == "1-11"                                   # 正文 10 页加印刷厂署名
    one_page = fitz.open(book_with_catalogue(tmp_path / "one.pdf", ads=1))
    assert suggest(one_page)[0] == f"1-{one_page.page_count}"            # 只有一页像广告：不截


def scanned_contents_md():
    """扫描书的印刷目录：章号是罗马数字，OCR 丢了大半页码（「1」还认成了「I」），长条目折行，跨三页、中间夹着页眉。"""
    return "\n\n".join([
        "# RELATIVITY", "<!-- page 13 of 40 -->", "# CONTENTS", "## PART I", "## THE SPECIAL THEORY",
        "I. Physical Meaning of Geometrical Propositions . I", "II. The System of Co-ordinates . . . 5",
        "III. Space and Time in Classical Mechanics . . 9", "IV. The Galileian System of Co-ordinates . . . 11",
        "V. The Principle of Relativity . . . . 12",
        "VI. The Apparent Incompatibility of the Law of Propagation of Light with the Principle of Relativity",
        "xi", "<!-- page 14 of 40 -->", "xii", "## RELATIVITY",
        "VII. On the Idea of Time in Physics", "VIII. The Relativity of Simultaneity .", "## PART II",
        "IX. Special and General Principle of Relativity", "X. The Gravitational Field .",
        "<!-- page 15 of 40 -->", "## CONTENTS", "XI. Gaussian Co-ordinates . . 98",
        "XII. The Experimental Confirmation . . . . . 123 (a) Motion of the Perihelion of Mercury", "## APPENDICES",
        "I. Simple Derivation of the Lorentz Transformation . 115", "3IBLIOGRAPHY . . . . . . 133",
        "<!-- page 16 of 40 -->", "# RELATIVITY", "## I", "## PHYSICAL MEANING OF GEOMETRICAL PROPOSITIONS",
        "In your schooldays most of you made acquaintance with geometry.",
        "<!-- page 17 of 40 -->", "## THE SYSTEM OF CO-ORDINATES", "On the basis of the physical interpretation.",
    ] + [f"<!-- page {p} of 40 -->\n\nBody text on page {p}." for p in range(18, 41)])


def test_scanned_contents_with_roman_numbers_and_lost_page_numbers():
    outline, rest = printed_contents(scanned_contents_md())
    titles = [t for _, t, _ in outline]
    assert titles[:2] == ["I. Physical Meaning of Geometrical Propositions", "II. The System of Co-ordinates"]
    assert "VIII. The Relativity of Simultaneity" in titles and "XI. Gaussian Co-ordinates" in titles
    assert "XII. The Experimental Confirmation" in titles                # 一行挤进两条：点线后面不算标题
    assert len(titles) == 13                                            # 十二章加附录 I
    assert "Space and Time" not in rest and "3IBLIOGRAPHY" not in rest and "PART II" not in rest
    assert "In your schooldays" in rest and rest.count("<!-- page") == 28   # 分页标记和正文都在
    headings = [b for b in to_blocks(rest, [], outline) if b.startswith("#")]
    assert "# I Physical Meaning of Geometrical Propositions" in headings
    assert "# II The System of Co-ordinates" in headings


def test_page_footers_like_6_of_43_are_dropped_but_chapter_labels_stay():
    """页脚「书名 6 / 43」的书名一半作为重复行去掉后，剩下的「6 / 43」也不进正文；章首页的「Chapter 2」照样是章标题。"""
    pages = []
    for n in range(1, 7):
        body = ["Getting Started", f"{n} / 43"]
        if n in (1, 4):
            body += [f"## Chapter {1 if n == 1 else 2}", "## Introduction" if n == 1 else "## Workflow"]
        body += [f"Paragraph on page {n} that is long enough to be body text and not a heading at all."]
        pages.append(f"<!-- page {n} of 43 -->\n\n" + "\n\n".join(body))
    blocks = to_blocks("\n\n".join(pages), ["Chapter"])
    assert not any(re.fullmatch(r"\d+ / 43", b) for b in blocks)
    assert [b for b in blocks if b.startswith("#")] == ["# Chapter 1 Introduction", "# Chapter 2 Workflow"]
