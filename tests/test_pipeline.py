import json

import pymupdf as fitz
import pytest

from doctrans import config, pipeline, qa, translate
from doctrans.inspect_pdf import inspect, suggest
from doctrans.render import build_toc, render, to_html
from doctrans.structure import chapter_pattern, to_blocks

from .conftest import MINERU_MD, fake_ask_json, make_pdf


def test_structure_headings_headers_and_page_joins():
    blocks = to_blocks(MINERU_MD, ["Kapitel", "Anhang"])
    assert blocks[0] == "# Kapitel 1 Einleitung"            # 「## Kapitel 1」+ 下一行标题合并成章
    assert "## 1.1 Grundlagen" in blocks                      # 编号定层级
    assert "Ein Satz ohne Ende, der auf der nächsten Seite weiter geht und dort endet." in blocks  # 跨页接回
    assert "1 Einleitung" not in blocks and "4" not in blocks  # 页眉、页码丢弃
    assert "# Kapitel 2 Auswertung" in blocks


def test_chapter_pattern_without_chapter_words_only_matches_numbered_headings():
    pattern = chapter_pattern([])
    assert pattern.match("#### Chapter 1 Introduction")
    assert pattern.match("## 2 Implementing Successful Dashboards")
    assert not pattern.match("#### A Sample Moderator’s Guide for a Prototype Validation")


def test_generated_toc_does_not_become_a_running_header(tmp_path):
    render("", "# Chapter 1 Introduction\n\nBody text.", tmp_path / "zh", "Book", (400, 600), ("", ""))
    pdf = fitz.open(tmp_path / "zh.pdf")
    top_lines = [
        line["text"].strip()
        for block in pdf[0].get_text("dict")["blocks"]
        for line in block.get("lines", [])
        if line["bbox"][1] < 40
    ]
    assert "目录" not in top_lines


def test_generated_toc_can_be_limited_to_chapter_headings():
    body = to_html("# Chapter 1 Introduction\n\n## 1.1 Background\n\n# Chapter 2 Results")
    toc = build_toc(body, ["# Chapter 1 Introduction", "# Chapter 2 Results"])
    assert toc.count('<div class="l1">') == 2
    assert '<div class="l2">' not in toc
    assert "Background" not in toc


def test_epub_h1_sections_do_not_each_force_a_new_page(tmp_path):
    body = "# Chapter 1 Introduction\n\nFirst paragraph.\n\n# Section A\n\nSecond paragraph.\n\n# Chapter 2 Results\n\nThird paragraph."
    render("", body, tmp_path / "epub", "Book", (400, 600), ("", ""), is_epub=True)
    render("", body, tmp_path / "pdf", "Book", (400, 600), ("", ""))
    assert len(fitz.open(tmp_path / "epub.pdf")) < len(fitz.open(tmp_path / "pdf.pdf"))


def test_glossary_first_file_wins_and_longest_first(book):
    cfg = config.load(book)
    gl = translate.load_glossary(cfg.glossaries)
    assert dict(gl)["Rechnungen"] == "发票"
    assert [len(s) for s, _ in gl] == sorted((len(s) for s, _ in gl), reverse=True)


def test_term_matches_sentence_case_index_entries_but_keeps_the_rest_exact():
    p = translate.term_pattern("Bin assignment")
    assert p.search("check the bin assignment first") and p.search("Bin assignment is")
    assert not p.search("bin Assignment") and not p.search("cabin assignment")
    assert translate.term_pattern("XY Portal").search("in XY Portal apps")
    assert not translate.term_pattern("XY Portal").search("in Xy portal apps")
    assert translate.term_pattern("3D view").search("a 3D view")
    misses = qa.glossary_misses(["the depot", "Depot data"] * 3, ["仓点"] * 6, [("Depot", "仓点")])
    assert misses == []


def test_translate_retries_bad_json_and_caches(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    calls = []

    def flaky(url, model, system, user, timeout=900, **kw):
        calls.append(system)
        if len(calls) == 1:
            raise ValueError("Expecting ',' delimiter")
        return fake_ask_json(url, model, system, user)

    monkeypatch.setattr(translate, "ask_json", flaky)
    blocks = ["Die Rechnungen der Lieferanten.", "![](images/x.png)"]
    zh = translate.translate(cfg, blocks, translate.load_glossary(cfg.glossaries), print)
    assert zh == ["译Die Rechnungen der Lieferanten.", "![](images/x.png)"]
    assert "Rechnungen = 发票" in calls[-1] and "Beleg" not in calls[-1]  # 只带本批出现的术语
    cache = [json.loads(l) for l in (cfg.output / "translate_cache.jsonl").read_text().splitlines()]
    assert len(cache) == 1


def test_translate_retries_and_replaces_cached_model_reasoning(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    block = "1. In the **Measures** area, select **Create Calculation**."
    cache_path = cfg.output / "translate_cache.jsonl"
    cache_path.write_text(json.dumps({
        "k": translate.block_key(block),
        "zh": "1. 已翻译。\n\nLet's double check the rule says this UI label needs a correction.",
        "ui": cfg.ui_labels,
        "g": translate.terms_key(block, []),
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    calls = []

    def model(url, model, system, user, timeout=900, **kw):
        calls.append(system)
        if len(calls) == 1:
            return [{"i": 0, "zh": "1. 已翻译。\n\nLet's double check the rule says this UI label needs a correction."}]
        return [{"i": 0, "zh": "1. 已翻译。"}]

    monkeypatch.setattr(translate, "ask_json", model)
    zh = translate.translate(cfg, [block], [], lambda m: None)
    assert zh == ["1. 已翻译。"] and len(calls) == 2
    assert "Do not include reasoning" in calls[0]
    cached = translate.load_cache(cache_path, lambda m: None)[0]
    assert cached[translate.block_key(block)] == "1. 已翻译。"


def test_inspect_suggests_ranges_and_writes_draft(tmp_path):
    pdf = tmp_path / "Mein Buch.pdf"
    make_pdf(pdf)
    pages, index, words, _ = suggest(fitz.open(pdf))
    assert pages == "1,3-4" and index == (5, 5) and words == ["Kapitel"]
    out = inspect(pdf, tmp_path / "configs")
    cfg = config.load(out)
    assert cfg.pages == "1,3-4" and cfg.source_lang == "German" and cfg.chapter_words == ["Kapitel"]


def test_suggest_includes_content_after_contents_for_numbered_bookmarks():
    doc = fitz.open()
    for _ in range(30):
        doc.new_page()
    doc.set_toc([[1, "Cover", 1], [1, "Contents", 7], [2, "Preface", 13],
                 [2, "1: Introduction", 19], [3, "1.1 Overview", 20],
                 [2, "2: Replication", 25], [3, "2.1 Setup", 26]])

    assert suggest(doc) == ("1-6,13-30", None, [], "bookmarks")


def test_end_to_end_with_fake_model(book, monkeypatch):
    monkeypatch.setattr(translate, "ask_json", fake_ask_json)
    cfg = config.load(book)
    pipeline.run(cfg)
    out = cfg.output
    zh_md = (out / "zh.md").read_text(encoding="utf-8")
    assert "fig_2_1_orig" in zh_md and "<table" not in zh_md        # 误识别成表格的截图换回原图
    assert "[+]" not in zh_md                                        # 页边图标不当标题
    assert list((out / "images").glob("page_3_block_2_orig.*"))      # 普通图换成原书嵌入图
    pdf = fitz.open(out / "zh.pdf")
    titles = [t for _, t, _ in pdf.get_toc()]
    assert "目录" in titles and "译Kapitel 1 Einleitung" in titles
    assert round(pdf[0].rect.width) == 477                           # 开本取原书
    assert (out / "images" / "cover.jpg").exists()                   # 无文字层的第 1 页当封面
    assert (out / "bi.pdf").exists() and (out / "qa" / "report.md").exists()
    for name in ("zh.pdf", "bi.pdf"):                                 # 成品质检：不能露出任何排版标记
        assert not qa.residue(fitz.open(out / name)), name
    assert "残留标记 0 类" in (out / "qa" / "report.md").read_text(encoding="utf-8")

    # 只重排版：全部命中缓存，不调模型
    monkeypatch.setattr(translate, "ask_json", lambda *a, **k: pytest.fail("render 不应调用模型"))
    pipeline.run(cfg, offline=True)
    assert "待翻译 0" in (out / "run.log").read_text(encoding="utf-8")


ENGLISH_MD = """<!-- page 20 of 99 -->

## Chapter 3

## Stock Basics

The warehouse keeps stock in several bins, and the count runs

<!-- page 21 of 99 -->

21

Stock Basics

every night.

## The report shows two values:

## ▪ Quantity

▪ Plain item

– Nested item

<!-- page 22 of 99 -->

▪ Item after page break"""


def running_header_md():
    """左页页眉印书名、右页印部名（带页码）。章首页不印页眉，书名页上的书名是真标题。
    MinerU 有时把页眉切成标题（「## RELATIVITY」），有时是普通段落。"""
    pages = ["<!-- page 1 of 24 -->\n\n# RELATIVITY\n\nA Popular Exposition",
             "<!-- page 2 of 24 -->\n\n## PART I THE SPECIAL THEORY OF RELATIVITY\n\nThe first part begins here."]
    for n in range(3, 25):
        header = ("## RELATIVITY" if n % 4 == 1 else "RELATIVITY") if n % 2 else (
            f"## {n} SPECIAL THEORY OF RELATIVITY" if n % 4 == 0 else f"SPECIAL THEORY OF RELATIVITY {n}")
        body = (f"Body text on page {n} ends in the middle of a sentence that"
                if n == 10 else "goes on and ends here." if n == 11 else f"Body text on page {n}.")
        roman = "vii\n\n" if n == 7 else ""            # 页首先是不带括号的罗马数字页码
        pages.append(f"<!-- page {n} of 24 -->\n\n{roman}{header}\n\n{body}")
    return "\n\n".join(pages)


def test_running_headers_repeated_at_page_tops_are_dropped():
    """页眉每页都是页首第一块，文字相同（去掉页码后）。左右页交替印、只占一半页面，位置判断认不出；
    和书名同名，「同名的真标题保留」也挡不住。以前每个都变成一个假标题，还把跨页的段落切断。"""
    blocks = to_blocks(running_header_md(), [])
    assert [b.lstrip("# ") for b in blocks if "RELATIVITY" in b.upper()] == [
        "RELATIVITY", "PART I THE SPECIAL THEORY OF RELATIVITY"]
    assert "Body text on page 10 ends in the middle of a sentence that goes on and ends here." in blocks  # 跨页接回
    assert "Body text on page 24." in blocks and "A Popular Exposition" in blocks
    # 第一次出现就紧跟着页码的，也是页眉（书名页上的书名不跟页码）
    md = running_header_md().replace("# RELATIVITY\n\nA Popular Exposition", "# A POPULAR EXPOSITION")
    md = md.replace("<!-- page 3 of 24 -->\n\nRELATIVITY\n\n", "<!-- page 3 of 24 -->\n\nRELATIVITY\n\niii\n\n")
    assert not [b for b in to_blocks(md, []) if b.lstrip("# ") == "RELATIVITY"]


def test_short_documents_and_single_repeats_keep_their_page_tops():
    """页数少或只在一两页页首重复的文字（如两页的同名小节）不当页眉。"""
    md = "\n\n".join(f"<!-- page {n} of 30 -->\n\n## Results\n\nBody {n}." if n < 3 else
                       f"<!-- page {n} of 30 -->\n\nBody {n}." for n in range(1, 31))
    assert [b.lstrip("# ") for b in to_blocks(md, []) if "Results" in b] == ["Results", "Results"]


def test_structure_english_layout():
    from doctrans.structure import listify
    blocks = to_blocks(ENGLISH_MD, ["Chapter", "Appendix"])
    assert blocks[0] == "# Chapter 3 Stock Basics"
    assert "Stock Basics" not in blocks                                   # 只印章名的页眉丢弃
    assert "The warehouse keeps stock in several bins, and the count runs every night." in blocks
    assert "The report shows two values:" in blocks                       # 冒号结尾的不是标题
    assert "- **Quantity**" in blocks
    assert "▪ Item after page break" in blocks                            # 新列表项不接到上一段
    assert listify(blocks[-3:]) == ["- Plain item", "    - Nested item", "- Item after page break"]
    # 二级符号前面不是列表时不能缩进（会被排成代码块）；整行加粗的列表项也要认；多行说明逐行缩进
    assert listify(["Text.", "– Lone dash item", "**▪ Bold item**", "- **T**\n\n    a\nb"]) == [
        "Text.", "- Lone dash item", "- **Bold item**", "- **T**\n\n    a\n    b"]


def test_code_block_after_list_title_stays_separate():
    md = "## ▪ For one browser:\n\n```xml\n<a>\n\n</a>\n```\n\nSELECT T0.Doc\\_Num FROM T0 WHERE T0.x &lt; 3\n\nNext paragraph."
    blocks = to_blocks(md, ["Chapter"])
    assert blocks == ["- **For one browser:**", "```xml\n<a>\n\n</a>\nSELECT T0.Doc_Num FROM T0 WHERE T0.x < 3\n```",
                      "Next paragraph."]


def test_suggest_nested_bookmarks_and_pages_after_index(tmp_path):
    doc = fitz.open()
    for title in ["", "Contents", "Chapter 1 Start", "", "Chapter 2 End", "Index", "Index", "Service"]:
        doc.new_page().insert_text((60, 60), title or "text")
    doc.set_toc([[1, "Cover", 1], [1, "Contents", 2], [2, "Chapter 1: Start", 3],
                 [2, "Chapter 2: End", 5], [2, "Index", 6]])
    pages, index, words, headings = suggest(doc)
    assert (pages, index, words, headings) == ("1,3-5", (6, 6), ["Chapter"], "numbers")


OUTLINE = [[1, "Preface", 1], [1, "Chapter 1:Getting Started", 2], [2, "Basic ideas", 2], [2, "Summary", 3],
           [1, "Chapter 2:Going Further", 4], [2, "Advanced ideas", 4], [3, "Case 1—First worked example", 4],
           [2, "Summary", 5]]
OUTLINE_MD = """## Preface

Intro text.

## Getting Started

Some text.

## Basic ideas

[ 3 ]

Chapter 1

## Summary

Getting Started

## Going Further

## Advanced ideas

## Case 1—First worked

example

## A heading not in the bookmarks

## Summary"""


def test_structure_bookmark_headings():
    blocks = to_blocks(OUTLINE_MD, ["Chapter"], OUTLINE)
    assert [b for b in blocks if b.startswith("#")] == [
        "# Preface", "# Chapter 1 Getting Started", "## Basic ideas", "## Summary",
        "# Chapter 2 Going Further", "## Advanced ideas", "### Case 1—First worked example",
        "#### A heading not in the bookmarks", "## Summary"]
    assert "[ 3 ]" not in blocks and "Chapter 1" not in blocks and "Getting Started" not in blocks  # 页码、页眉


def test_numbered_bookmark_chapters_match_chapter_prefixed_headings_and_running_headers():
    outline = [[1, "4 Responsive Mobile Dashboards", 1], [2, "4.1 Scenario", 1],
               [1, "5 Dashboards Based on Live Data Connections", 2], [2, "5.1 Scenario", 2]]
    md = """#### Chapter 4 Responsive Mobile Dashboards

Introduction.

4 Responsive Mobile Dashboards

## 4.1 Scenario

Scenario text.

#### Chapter 5 Dashboards Based on Live Data Connections

More text."""
    blocks = to_blocks(md, [], outline)
    assert blocks == [
        "# 4 Responsive Mobile Dashboards", "Introduction.", "## 4.1 Scenario",
        "Scenario text.", "# 5 Dashboards Based on Live Data Connections", "More text."]


def test_translate_retries_when_markup_is_lost(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    calls = []

    def drops_heading(url, model, system, user, timeout=900, **kw):
        calls.append(1)
        out = fake_ask_json(url, model, system, user)
        if len(calls) == 1:
            out = [{"i": x["i"], "zh": x["zh"].lstrip("# ")} for x in out]  # 第一次把标题符号弄丢
        return out

    monkeypatch.setattr(translate, "ask_json", drops_heading)
    zh = translate.translate(cfg, ["## 1.1 Grundlagen", "- Punkt"], [], lambda m: None)
    assert zh == ["## 译1.1 Grundlagen", "- 译Punkt"] and len(calls) == 2


def test_ui_labels_mode_retranslates_only_latin_labels(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    blocks = ["Open the tab.", "Plain sentence."]
    first = lambda *a, **k: [{"i": 0, "zh": "打开「Security」选项卡。"}, {"i": 1, "zh": "普通句子。"}]
    monkeypatch.setattr(translate, "ask_json", first)
    assert translate.translate(cfg, blocks, [], lambda m: None)[0] == "打开「Security」选项卡。"

    cfg.ui_labels, calls = "both", []

    def second(url, model, system, user, timeout=900, **kw):
        calls.append((system, json.loads(user)))
        return [{"i": 0, "zh": "打开「Security」选项卡。"}]          # 模型坚持不译（如产品名）

    monkeypatch.setattr(translate, "ask_json", second)
    translate.translate(cfg, blocks, [], lambda m: None)
    assert len(calls) == 1 and [x["src"] for x in calls[0][1]] == ["Open the tab."]   # 只重译带外文界面名的那段
    assert "(Original)" in calls[0][0]
    translate.translate(cfg, blocks, [], lambda m: None)
    assert len(calls) == 1                                                            # 已按新模式翻过，不再反复重译


def test_watermark_lines_dropped_and_captions_not_joined_across_pages():
    mark = "Printed for internal review only, copy 0042 of 0100"
    parts = []
    for n in range(1, 41):
        parts.append(f"Body text on page {n} runs on and on" if n == 7 else f"Paragraph number {n}.")
        if n % 2 == 0:
            parts.append(mark)
        if n == 8:
            parts.append("Figure 1.1 Layers of the Demo Tool")
        parts.append(f"<!-- page {n} of 40 -->")
    parts.insert(-1, "continues here.")  # 第 40 页的续段不受影响
    blocks = to_blocks("\n\n".join(parts), ["Chapter"])
    assert not any("internal review" in b for b in blocks)                # 隔页出现的长页脚去掉
    assert "Body text on page 7 runs on and on Paragraph number 8." in blocks  # 水印不再挡住跨页续接
    assert "Figure 1.1 Layers of the Demo Tool" in blocks                   # 页底图注不吞下一页的段落
    assert "Paragraph number 9." in blocks


def test_english_sentences_are_not_mistaken_for_code():
    from doctrans.structure import is_code_line
    assert not is_code_line("If you need to try it, open the XY Demo at [http://x.co/v1.](http://x.co/v1.)")
    assert is_code_line("IF (@Count > 0)") and is_code_line("Set @x = (SELECT 1)")
    md = ("```txt\nNote We suggest that you keep the demo server and the test server on one machine.\n```"
          "\n\n```txt\nMean Bin Value\nTop 5% Top 15%\n```")
    blocks = to_blocks(md, ["Chapter"])
    assert blocks[0].startswith("Note We suggest")                     # 误包成代码块的正文解开，送去翻译
    assert blocks[1].startswith("```")                                     # 截图里的界面文字仍按原样保留


def test_captions_without_colon_are_found_but_text_references_are_not():
    from doctrans import figures
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "The list in Figure 8.21 can be sorted in the same way.")
    page.insert_text((72, 300), "Figure 8.21  Sorted Demo List")
    page.insert_text((72, 400), "Figure 8.22: Drill Down")
    found = figures.caption_lines(page, "Figure")
    assert [n for n, _ in found] == ["8.21", "8.22"]
    assert found[0][1].y0 > 250                                            # 定位到图注行，不是正文里的引用


def test_captions_numbered_by_section(tmp_path):
    """按小节编号的书：「Figure 2.2.1」单独一行，或后面是破折号和标题。"""
    from doctrans import figures, preflight
    doc = fitz.open()
    for n in range(1, 13):
        page = doc.new_page()
        page.insert_text((72, 100), f"Figures 2.{n}.1–2.{n}.3 show this, and Figure 2.{n}.1 is the first.")
        page.insert_text((72, 300), f"Figure 2.{n}.1" + (": Demo" if n % 2 else ""))
    page.insert_text((72, 400), "Figure 3.1.1\u2013Demo Lattice", fontname="china-s")
    page.insert_text((72, 500), "Figure 3.1.1\u20133.1.4 show the rest.", fontname="china-s")
    assert [n for n, _ in figures.caption_lines(page, "Figure")] == ["2.12.1", "3.1.1"]
    cfg = config.Config(input=tmp_path / "x.pdf", output=tmp_path, figure_word="Figure")
    issues = preflight.check(cfg, doc, [f"Figure 2.{n}.1 Demo" for n in range(1, 13)])
    assert "图注格式没认出来" not in {name for _, name, *_ in issues}
    assert "cap" in to_html("图 2.2.1") and "cap" in to_html("图 6.2.1–示例")
    assert "cap" not in to_html("图 2.2.1 说明了这一点。\n\n图 2.1–2.3 如下。")


def test_preflight_flags_structure_problems_before_translation(tmp_path):
    from doctrans import preflight
    doc = fitz.open()
    for n in range(1, 13):
        page = doc.new_page()
        page.insert_text((72, 100), f"Body text that mentions Figure 1.{n} in passing.")  # 只有正文引用，没有图注行
    doc.set_toc([[1, "Chapter 1 Demo", 1]] + [[2, f"1.{n} Part {n}", n] for n in range(1, 13)])
    cfg = config.Config(input=tmp_path / "x.pdf", output=tmp_path, figure_word="Figure")
    blocks = ([f"Figure 1.{n} Demo List {n}" for n in range(1, 13)]
              + [f"## 1.{n} Part {n}" for n in range(1, 12)]                # 缺 1.12
              + ["## 1.4 Part 4", "and the sentence from the page before ends here.",
                 "```\nIf you need to try it, open the demo and check that it is running.\n```"]
              + ["Printed for internal review only, copy 0042 of 0100 — do not share"] * 6)
    issues = {name: level for level, name, *_ in preflight.check(cfg, doc, blocks)}
    assert issues["图注格式没认出来"] == "stop"
    assert issues["标题缺失"] == "warn"                                  # 只缺 1/12，不到一成
    assert {"标题截断段落", "代码块里像是正文", "重复的单行"} <= set(issues)
    assert preflight.page_indices("1,3-4", 10) == {0, 2, 3}


def test_preflight_stop_prevents_model_calls(book, monkeypatch):
    from doctrans import preflight
    monkeypatch.setattr(translate, "ask_json", lambda *a, **k: pytest.fail("体检不通过时不应调用模型"))
    monkeypatch.setattr(preflight, "check", lambda *a: [("stop", "图注格式没认出来", "x", [])])
    cfg = config.load(book)
    with pytest.raises(preflight.PreflightFailed):
        pipeline.run(cfg)
    assert "[stop] 图注格式没认出来" in (cfg.output / "qa" / "preflight.md").read_text(encoding="utf-8")
    cfg.preflight = "warn"                                                # warn：记录后照常翻译
    monkeypatch.setattr(translate, "ask_json", fake_ask_json)
    pipeline.run(cfg)
    assert (cfg.output / "zh.pdf").exists()


def test_latin_bold_labels_are_reported_but_product_names_and_codes_are_not():
    zh = ["点击 **Save Layout** 按钮，再点击 **保存 (Save)**。", "在 **XY Portal** 中打开 **Y51**，然后点击 **Save Layout**。",
          "```\n**Not In Code**\n```"]
    assert qa.latin_labels(zh, [("Demo Hub", "Demo Hub")]) == [("Save Layout", 2)]
    assert qa.latin_labels(["打开 **Demo Hub**。"], [("Demo Hub", "Demo Hub")]) == []


def test_glossary_change_retranslates_only_affected_paragraphs(book, monkeypatch):
    import json
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    sent = []

    def model(url, model, system, user, timeout=900, **kw):
        sent.extend(x["src"] for x in json.loads(user))
        return fake_ask_json(url, model, system, user)

    monkeypatch.setattr(translate, "ask_json", model)
    blocks = ["The depot is full.", "The yard is empty.", "Old line about the depot."]
    cache = cfg.output / "translate_cache.jsonl"
    cache.write_text(json.dumps({"k": translate.block_key(blocks[2]), "zh": "旧译文"}, ensure_ascii=False) + "\n",
                     encoding="utf-8")                                   # 旧格式缓存行：没有术语摘要
    translate.translate(cfg, blocks, [("Depot", "仓点")], print)
    assert sent == blocks[:2]
    sent.clear()
    translate.translate(cfg, blocks, [("Depot", "仓点")], print)
    assert sent == []                                                     # 术语表没变：全部命中缓存
    zh = translate.translate(cfg, blocks, [("Depot", "仓库")], print)
    assert sent == ["The depot is full."]                                 # 只重译命中改动术语的段
    assert zh[2] == "旧译文"                                              # 旧缓存行不受影响


def test_dt_finds_files_generates_configs_and_skips_finished_books(tmp_path, monkeypatch):
    import os
    from doctrans import auto, glossary
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    built = []
    monkeypatch.setattr(glossary, "build", lambda cfg, first, last, out: built.append((first, last, out)))
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    long_name = inbox / "Jane Roe - Demo Handbook (2020, Example Press) .pdf"
    make_pdf(long_name)
    make_pdf(inbox / "Another Book.pdf")
    links = os.name != "nt"                                                # Windows 建软链接要管理员权限
    if links:
        os.symlink(long_name.name, inbox / "alias.pdf")                   # 指向同一文件的软链接只算一本

    assert [p.name for p in auto.resolve("inbox")] == ["Another Book.pdf", long_name.name]
    assert auto.resolve("demo handbook (2020, example press).pdf") == [long_name]  # 大小写、空格不敏感
    with pytest.raises(SystemExit, match="匹配到多个"):
        auto.resolve("book")                                               # 不擅自挑一个
    with pytest.raises(SystemExit, match="找不到"):
        auto.resolve("no such title")

    path = auto.ensure_config(long_name)
    assert path.name == "Jane Roe - Demo Handbook (2020, Example Press).toml"  # 原文件名，不另起短名
    cfg = config.load(path)
    assert cfg.ui_labels == "both" and cfg.domain == "Demo Handbook" and cfg.input == long_name.resolve()
    assert cfg.output == tmp_path / "work" / path.stem
    assert built and built[0][:2] == (5, 5)                                 # 有书后索引：自动生成术语表
    assert auto.ensure_config(inbox / "alias.pdf" if links else long_name) == path  # 同一文件沿用已有配置

    pdfs, skipped = auto.plan(["inbox"])
    assert len(pdfs) == 2 and not skipped
    cfg.output.mkdir(parents=True)
    (cfg.output / "zh.pdf").write_bytes(b"%PDF")
    pdfs, skipped = auto.plan(["inbox"])
    assert [p.name for p in pdfs] == ["Another Book.pdf"] and skipped == [long_name.name]
    assert len(auto.plan([str(long_name)])[0]) == 1                        # 点名的书照样处理（续跑、重排）


def test_rejected_request_fails_only_its_batch_and_huge_tables_send_only_the_header(book, monkeypatch):
    import io
    import json
    import urllib.error
    from doctrans import llm

    def reject(*a, **k):
        raise urllib.error.HTTPError("u", 400, "Bad Request", {},
                                     io.BytesIO(b'{"error":{"message":"the prompt is longer than the context length"}}'))
    monkeypatch.setattr(llm, "urlopen", reject)
    with pytest.raises(llm.RequestRejected, match="context length"):    # 按格式错误处理：只影响这一批
        llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u")
    assert issubclass(llm.RequestRejected, ValueError)

    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    sent = []

    def model(url, model, system, user, timeout=900, **kw):
        sent.extend(x["src"] for x in json.loads(user))
        return fake_ask_json(url, model, system, user)

    monkeypatch.setattr(translate, "ask_json", model)
    pipe = "| Name | Date |\n| --- | --- |\n" + "| x | 12/22/08 |\n" * 400
    html = "<table><tr><td>Name</td><td>Date</td></tr>" + "<tr><td>x</td><td>1</td></tr>" * 200 + "</table>"
    zh = translate.translate(cfg, [pipe, html], [], print)
    assert sent == ["| Name | Date |", "<table><tr><td>Name</td><td>Date</td></tr></table>"]
    assert zh[0].startswith("译| Name | Date |\n| --- | --- |\n| x | 12/22/08 |") and zh[0].count("\n") == pipe.count("\n")
    assert zh[1].count("<tr>") == html.count("<tr>")


def test_numbered_chapters_without_chapter_words_or_bookmarks():
    md = "## 2 Implementing Successful Dashboards\n\nBody.\n\n## 2.1 Scenario\n\nText."
    assert to_blocks(md, []) == ["# 2 Implementing Successful Dashboards", "Body.", "## 2.1 Scenario", "Text."]


def test_markdown_links_inside_html_tables_become_links():
    """MinerU 的 HTML 表格单元格里会有 Markdown 链接；Markdown 不解析 HTML 块里的内容，成品会露出「](」。"""
    cell = ('<table><tr><td>Memo M-19-03. Available at [https://www.example.gov/memo.pdf](https://www.example.gov/memo.pdf)'
            '</td><td>[run](javascript:alert(1))</td></tr></table>')
    out = to_html("Intro text with [a link](https://example.org/x).\n\n" + cell)       # 整篇正文一起转
    assert '<a href="https://www.example.gov/memo.pdf">https://www.example.gov/memo.pdf</a>' in out
    assert '<a href="https://example.org/x">a link</a>' in out
    assert "](" not in out and "javascript" not in out


def test_paragraph_continued_on_next_page_joins_the_text_before_the_footnote():
    """页底脚注夹在被分页截断的段落中间：续文接回脚注前的正文，脚注留在段后；「1<sub>A</sub>」是脚注号 1 加首字母 A。"""
    note = ('<small><span class="docvortex-page-footnote" data-block-type="page_footnote" style="color:#6b7280">'
            "1<sub>A</sub> simple derivation of the transformation is given in Appendix I.</span></small>")
    md = "\n\n".join(["Aided by the following illustration, we can see that the law holds for a ray of light", note,
                      "<!-- page 2 of 2 -->", "along the positive x-axis, and this stimulus advances according to the equation."])
    blocks = to_blocks(md, [])
    assert blocks[0] == ("Aided by the following illustration, we can see that the law holds for a ray of light "
                         "along the positive x-axis, and this stimulus advances according to the equation.")
    assert blocks[1].endswith("<sup>1</sup>A simple derivation of the transformation is given in Appendix I.</span></small>")
    assert len(blocks) == 2


def test_roman_chapter_number_on_its_own_line_joins_the_chapter_title():
    """老书常把章号单独排一行（「## I」），章名另起一个标题；两者应合成一个标题，否则目录里多出一串只有罗马数字的条目。"""
    md = "\n\n".join([
        "## PART I", "## THE SPECIAL THEORY", "## I", "## PHYSICAL MEANING OF GEOMETRICAL PROPOSITIONS",
        "In your schooldays most of you who read this book made acquaintance with geometry.",
        "<!-- page -->", "## II.", "## THE SYSTEM OF CO-ORDINATES", "On the basis of the physical interpretation.",
        "II", "the terms of this agreement, you must cease using the work.",       # 正文里单独一行的数字不动
        "## X", "Short body that follows a lone numeral heading.",               # 后面不是标题：保留原样
    ])
    headings = [b.lstrip("# ") for b in to_blocks(md, []) if b.startswith("#")]
    assert "I. PHYSICAL MEANING OF GEOMETRICAL PROPOSITIONS" in headings
    assert "II. THE SYSTEM OF CO-ORDINATES" in headings
    assert "I" not in headings and "II." not in headings and "X" in headings
    assert "II" in to_blocks(md, [])


def test_section_title_repeated_as_page_header_twice_is_dropped():
    """索引只有几页：页眉「INDEX」只重复两次，不够三页的门槛；和前面的真标题同名、又紧跟页码的，就是页眉。"""
    pages = ["## INDEX", "Aberration, 49\nAbsorption of energy, 46", "<!-- page 141 of 150 -->",
             "INDEX", "129", "Darwinian theory, 116 Davidson, 121", "<!-- page 142 of 150 -->",
             "INDEX", "131", "Optics, 12, 18, 42", "<!-- page 143 of 150 -->",
             "Summary", "The summary of the last chapter, which is not a page header at all."]
    md = "\n\n".join([f"<!-- page {p} of 150 -->\n\nBody text on page {p}." for p in range(1, 140)]
                     + ["<!-- page 140 of 150 -->"] + pages)
    blocks = to_blocks(md, [])
    assert sum(b.lstrip("# ") == "INDEX" for b in blocks) == 1
    assert any("Summary" in b for b in blocks)                              # 没跟页码的普通文字不动
