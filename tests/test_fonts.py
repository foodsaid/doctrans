"""按字号定标题层级（headings = "fonts"）：书签、编号、印刷目录都没有的 PDF。用合成 PDF，不依赖真实文档。"""
import pymupdf as fitz

from doctrans import fonts, inspect_pdf
from doctrans.structure import to_blocks

BODY = ("Rivers carry water from the hills to the sea, and the land around them changes slowly over the years. "
        "Farmers, millers and engineers all depend on knowing how the water behaves in every season.")
CHAPTERS = [("Rivers and Valleys", ["Measuring Flow", "Floods"]), ("Bridges", ["Piers and Ice", "Maintenance"]),
            ("Old Records", ["Millers' Notebooks", "Dry Summers"])]


def make_book(path, numbered=False):
    doc = fitz.open()
    cover = doc.new_page()
    cover.insert_text((72, 200), "A Small Book About Rivers", fontsize=30)
    cover.insert_text((72, 260), "October 31, 2021", fontsize=16)
    for c, (chapter, sections) in enumerate(CHAPTERS, 1):
        page = doc.new_page()
        page.insert_text((72, 40), "A Small Book About Rivers", fontsize=8)     # 页眉
        page.insert_text((72, 90), f"Chapter {c}", fontsize=16)
        page.insert_text((72, 125), f"{c} {chapter}" if numbered else chapter, fontsize=24)
        y = 150
        for s, section in enumerate(sections, 1):
            page.insert_textbox(fitz.Rect(72, y, 520, y + 90), BODY, fontsize=10)
            page.insert_text((72, y + 110), f"{c}.{s} {section}" if numbered else section, fontsize=14)
            y += 130
        page.insert_textbox(fitz.Rect(72, y, 520, y + 90), BODY, fontsize=10)
    doc.save(path)
    return path


def test_outline_ranks_heading_sizes_and_drops_cover_header_and_dates(tmp_path):
    doc = fitz.open(make_book(tmp_path / "book.pdf"))
    entries = fonts.outline(doc, range(doc.page_count))
    assert entries[:3] == [(1, "Chapter 1 Rivers and Valleys", 2), (2, "Measuring Flow", 2), (2, "Floods", 2)]
    assert len(entries) == 9 and not fonts.mostly_numbered(entries)
    assert not any("Small Book" in t or "2021" in t for _, t, _ in entries)   # 封面、页眉、日期


def test_inspect_picks_fonts_only_when_headings_are_not_numbered(tmp_path):
    plain = fitz.open(make_book(tmp_path / "plain.pdf"))
    numbered = fitz.open(make_book(tmp_path / "numbered.pdf", numbered=True))
    assert inspect_pdf.suggest(plain)[3] == "fonts"
    assert inspect_pdf.suggest(numbered)[3] == "numbers"


def test_mineru_headings_get_levels_from_the_font_outline(tmp_path):
    doc = fitz.open(make_book(tmp_path / "book.pdf"))
    md = "\n\n".join(["<!-- page 2 of 4 -->", "## Chapter 1", "## Rivers and Valleys", BODY,
                      "## Measuring Flow", BODY, "## Floods", BODY, "<!-- page 3 of 4 -->", "## Bridges", BODY])
    headings = [b for b in to_blocks(md, [], fonts.outline(doc, range(doc.page_count))) if b.startswith("#")]
    assert headings == ["# Chapter 1 Rivers and Valleys", "## Measuring Flow", "## Floods", "# Chapter 2 Bridges"]


def test_body_only_pdf_has_no_font_outline(tmp_path):
    doc = fitz.open()
    for _ in range(3):
        doc.new_page().insert_textbox(fitz.Rect(72, 72, 520, 700), BODY * 5, fontsize=10)
    assert fonts.outline(doc, range(3)) == []


def test_wrapped_heading_lines_in_separate_blocks_become_one_heading(tmp_path):
    """网页另存的 PDF 常把折行标题的每一行放成单独的文字块：同一页紧挨着的同字号标题行合成一条。"""
    doc = fitz.open(make_book(tmp_path / "book.pdf"))
    page = doc.new_page()
    page.insert_text((72, 90), "ON THE DUTY OF CIVIL", fontsize=24)
    page.insert_text((72, 118), "DISOBEDIENCE", fontsize=24)           # 折行：紧挨着上一行
    page.insert_textbox(fitz.Rect(72, 320, 520, 420), BODY, fontsize=10)
    page.insert_text((72, 440), "Measuring Again", fontsize=14)
    page.insert_textbox(fitz.Rect(72, 460, 520, 560), BODY, fontsize=10)
    entries = fonts.outline(doc, range(doc.page_count))
    assert (1, "ON THE DUTY OF CIVIL DISOBEDIENCE", 5) in entries
    assert not any(t == "DISOBEDIENCE" for _, t, _ in entries)
    assert (2, "Measuring Again", 5) in entries                      # 中间隔着正文的不合并
    assert (2, "Measuring Flow", 2) in entries and (2, "Floods", 2) in entries
    far = doc.new_page()                                              # 同字号、但隔得远：两个标题
    far.insert_text((72, 90), "Bridges Again", fontsize=24)
    far.insert_text((72, 400), "Old Records Again", fontsize=24)
    far.insert_textbox(fitz.Rect(72, 420, 520, 520), BODY, fontsize=10)
    titles = [t for _, t, _ in fonts.outline(doc, range(doc.page_count))]
    assert "Bridges Again" in titles and "Old Records Again" in titles
