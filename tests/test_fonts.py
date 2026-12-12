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
