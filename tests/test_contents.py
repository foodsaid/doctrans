"""没有书签的 PDF：按印刷目录定标题层级，去掉每页同一位置重复的版面元素（侧边导航栏、页眉）。
用合成文档，不依赖真实书或 MinerU。"""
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
