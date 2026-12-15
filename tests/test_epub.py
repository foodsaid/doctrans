"""EPUB 输入：合成的 EPUB 和按 MinerU 4.4.0 实际输出格式伪造的解析结果，不依赖真实文档、MinerU 或模型服务。"""
from pathlib import Path
import zipfile

import pymupdf as fitz
import pytest

from doctrans import auto, config, epub, figures, parse, pipeline, qa, translate
from doctrans.structure import to_blocks

from .conftest import GERMAN, fake_ask_json, solid_png

XHTML = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
         'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>t</title></head><body>{}</body></html>')


def make_epub(path, title="Das Handbuch der Software", language="de-DE", ncx=False, non_linear=(),
              cover_metadata=False, source_toc=False):
    """封面页、书名页（h1）、两章（h2，带编号）、一张图。ncx=True 时用 EPUB 2 的 NCX 目录代替 nav。"""
    files = {
        "cover.xhtml": '<div><img src="images/cover.png" alt="cover"/></div>',
        "title.xhtml": "<h1>Das Handbuch</h1><p>Ein Testbuch</p>",
        "c1.xhtml": f"<h2>1 Einleitung</h2><p>{GERMAN}</p><h3>Grundlagen</h3><p>{GERMAN}</p>",
        "c2.xhtml": f"<h2>2 Auswertung</h2><p>{GERMAN}</p>",
    }
    if source_toc:
        files["toc.xhtml"] = ('<h1>Contents</h1><ol><li><a href="c1.xhtml">1 Einleitung</a>'
                              '<ol><li><a href="c1.xhtml#g">Grundlagen</a></li></ol></li>'
                              '<li><a href="c2.xhtml">2 Auswertung</a></li></ol>')
    nav = ('<nav epub:type="toc"><ol><li><a href="c1.xhtml">1 Einleitung</a><ol><li><a href="c1.xhtml#g">Grundlagen'
           '</a></li></ol></li><li><a href="c2.xhtml">2 Auswertung</a></li></ol></nav>')
    ncx_doc = ('<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><navMap>'
               '<navPoint id="a"><navLabel><text>1 Einleitung</text></navLabel><content src="c1.xhtml"/>'
               '<navPoint id="b"><navLabel><text>Grundlagen</text></navLabel><content src="c1.xhtml#g"/></navPoint>'
               '</navPoint><navPoint id="c"><navLabel><text>2 Auswertung</text></navLabel><content src="c2.xhtml"/>'
               '</navPoint></navMap></ncx>')
    items = "".join(f'<item id="{k[:-6]}" href="{k}" media-type="application/xhtml+xml"/>' for k in files)
    toc_item = ('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>' if ncx else
                '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    spine = "".join(f'<itemref idref="{k[:-6]}"' + (' linear="no"' if k in non_linear else '') + '/>'
                    for k in files)
    spine_attr = ' toc="ncx"' if ncx else ""
    cover_meta = '<meta name="cover" content="img"/>' if cover_metadata else ""
    opf = (f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
           f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">x</dc:identifier>'
           f'<dc:title>{title}</dc:title><dc:language>{language}</dc:language>{cover_meta}</metadata>'
           f'<manifest>{toc_item}{items}<item id="img" href="images/cover.png" media-type="image/png"/></manifest>'
           f'<spine{spine_attr}>{spine}</spine></package>')
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:'
                   'tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" '
                   'media-type="application/oebps-package+xml"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/toc.ncx" if ncx else "OEBPS/nav.xhtml", ncx_doc if ncx else XHTML.format(nav))
        for name, body in files.items():
            z.writestr(f"OEBPS/{name}", XHTML.format(body))
        z.writestr("OEBPS/images/cover.png", solid_png(300, 450, (40, 90, 160)).tobytes("png"))


# MinerU 4.4.0 解析 EPUB 的输出格式（实测）：每个正文文件一个 page 标记，标题前有锚点，图片 alt 成了单独一段，
# 书内链接指向锚点，脚注包在 <small><span …> 里
EPUB_MD = f"""<!-- page 1 of 4 -->

![Image block](doc:e8ce4ed/tier:flash/page:1/block:1)

cover

<!-- page 2 of 4 -->

<a id="epub-d75c7b9f4eaad8a49949"></a>
# Das Handbuch

Ein Testbuch

<!-- page 3 of 4 -->

<a id="epub-6ee4907aef4eb5ee4aa5"></a>
## 1 Einleitung

{GERMAN} Siehe [Kapitel 2](#epub-72af43497f24a5b62446) und [Web](https://example.org).[1](#epub-3b4ee174dd4fabaaf30e)

<a id="epub-13159f47a1dd6a7273d6"></a>
### Grundlagen

- Erster Punkt
- Zweiter Punkt
    - Unterpunkt

![Image block](doc:e8ce4ed/tier:flash/page:3/block:6)

Abbildung 1.1: Übersicht

Ein Absatz am Ende der Datei ohne Satzzeichen

<small><span id="epub-3b4ee174dd4fabaaf30e" class="docvortex-page-footnote" data-block-type="page_footnote" style="color:#6b7280">1 Eine Fußnote.</span></small>

<!-- page 4 of 4 -->

<a id="epub-72af43497f24a5b62446"></a>
## 2 Auswertung

{GERMAN}

| Spalte | Wert |
| --- | --- |
| A | 1 |
"""


def test_epub_metadata_and_toc_from_nav_and_ncx(tmp_path):
    for ncx in (False, True):
        path = tmp_path / f"b{ncx}.epub"
        make_epub(path, ncx=ncx)
        book = epub.Book(path)
        assert book.title == "Das Handbuch der Software" and book.language == "de-DE"
        assert book.toc == [(1, "1 Einleitung"), (2, "Grundlagen"), (1, "2 Auswertung")]
        assert book.spine == ["OEBPS/cover.xhtml", "OEBPS/title.xhtml", "OEBPS/c1.xhtml", "OEBPS/c2.xhtml"]
        assert book.toc_spine == set()
        assert "Verwaltung der Rechnungen" in book.sample_text()
    assert epub.chapter_words(["Kapitel 1 A", "Kapitel 2 B", "Anhang A C"]) == ["Kapitel"]
    assert epub.chapter_words(["1 Einleitung", "2 Auswertung"]) == []
    assert epub.chapter_words(["Vorwort", "Einleitung"]) is None


def test_non_linear_spine_documents_are_excluded_and_markers_are_validated(tmp_path):
    path = tmp_path / "nonlinear.epub"
    make_epub(path, non_linear=("c2.xhtml",))
    book = epub.Book(path)
    assert len(book.spine_items) == 4 and len(book.spine) == 3
    filtered = epub.filter_linear_pages(EPUB_MD, book)
    assert "<!-- page 3 of 4 -->" in filtered
    assert "<!-- page 4 of 4 -->" not in filtered
    assert "2 Auswertung" not in filtered
    with pytest.raises(ValueError, match="页标记不匹配"):
        epub.filter_linear_pages(EPUB_MD.replace("<!-- page 4 of 4 -->", ""), book)


def test_source_contents_that_match_epub_navigation_are_excluded(tmp_path):
    path = tmp_path / "source-toc.epub"
    make_epub(path, source_toc=True)
    book = epub.Book(path)
    assert book.toc_spine == {"OEBPS/toc.xhtml"}

    md = "\n".join(f"<!-- page {i} of 5 -->\n\n正文第{i}页" for i in range(1, 5))
    md += "\n<!-- page 5 of 5 -->\n\nContents\n1 Einleitung\nGrundlagen\n2 Auswertung"
    filtered = epub.filter_linear_pages(md, book)
    assert "正文第1页" in filtered and "正文第4页" in filtered
    assert "Contents" not in filtered


def test_epub_cover_is_read_from_opf_metadata_and_copied(tmp_path):
    path = tmp_path / "cover.epub"
    make_epub(path, cover_metadata=True, non_linear=("cover.xhtml",))
    book = epub.Book(path)
    assert book.cover_path == "OEBPS/images/cover.png"
    assert not book.cover_in_spine
    out = tmp_path / "work"
    markup = figures.epub_cover(book, out, epub.PAGE_SIZE, lambda _: None)
    assert 'class="cover"' in markup and 'src="images/epub_cover.png"' in markup
    assert (out / "images" / "epub_cover.png").read_bytes() == book.read_cover()


def test_epub_rejects_oversized_members(tmp_path, monkeypatch):
    path = tmp_path / "b.epub"
    make_epub(path)
    monkeypatch.setattr(epub, "MAX_MEMBER", 100)
    with pytest.raises(ValueError, match="太大"):
        epub.Book(path)


def test_epub_markdown_keeps_heading_levels_and_does_not_join_across_files():
    md = epub.clean_markdown(EPUB_MD)
    assert "<a id=" not in md and "(#epub-" not in md and "<span" not in md
    assert "Siehe Kapitel 2 und [Web](https://example.org).<sup>1</sup>" in md   # 书内链接去掉，脚注号成上标
    assert "<small>1 Eine Fußnote.</small>" in md
    assert "\n\ncover\n\n" not in md                                              # 图片 alt 文字不当正文
    assert epub.chapter_level(md) == 2                                            # 章是 h2
    blocks = to_blocks(md, [], chapter_level=2)
    heads = [b for b in blocks if b.startswith("#")]
    assert heads == ["# Das Handbuch", "# 1 Einleitung", "## Grundlagen", "# 2 Auswertung"]
    assert "Ein Absatz am Ende der Datei ohne Satzzeichen" in blocks              # 不和下一个文件的内容拼接
    assert "- Zweiter Punkt\n    - Unterpunkt" in "\n".join(blocks)
    assert any(b.startswith("| Spalte") for b in blocks)


def test_epub_caption_is_not_repeated_by_the_alt_text():
    image = "![Image block](doc:1/tier:flash/page:1/block:{})"
    md = "\n\n".join([
        image.format(1), "**Figure 3.1**\xa0\xa0 Maintain Certificates", "Maintain Certificates",               # alt 在图注后
        image.format(2), "SUP during PAC", "**Figure 3.2**\xa0\xa0 SUP during PAC Now, as shown above.",        # alt 在图注前
        image.format(3), "**Figure 3.3** Overview Screen", "Overview ScreenPackaging specification",           # 粘着索引词
        image.format(4), "**Figure 3.4** Data Overview", "Data overview helps you to compare the numbers.",     # 正文
        image.format(5), "inline image", "opens the menu.",
        image.format(6), "Maintain Certificates", "Maintain Certificates"])                                    # 没有编号图注
    rest = [b for b in epub.clean_markdown(md).split("\n\n") if not b.startswith("![")]
    assert rest == ["**Figure 3.1**\xa0\xa0 Maintain Certificates", "**Figure 3.2**\xa0\xa0 SUP during PAC Now, as shown above.",
                    "**Figure 3.3** Overview Screen", "**Figure 3.4** Data Overview",
                    "Data overview helps you to compare the numbers.", "opens the menu.",
                    "Maintain Certificates", "Maintain Certificates"]


def test_sentences_split_by_an_icon_are_joined_again(tmp_path, monkeypatch):
    image = "![Image block](doc:1/tier:flash/page:1/block:{})"
    md = "\n\n".join([
        "3. Start the editor.\n4. Click on the *Settings* icon", image.format(1), "Sheet settings icon", "on the top toolbar.",
        "Click on", image.format(2), ", and enter **From**", image.format(3), "and **To**.",
        "The window opens.", image.format(4), "on the left you see a list.",             # 上一句已经说完
        "Click **Save** as shown", image.format(5), "**Figure 1.2** Saving", "a. first item",
        "Open the dialog", image.format(6), "to continue.",
        "Click the icons", image.format(7), "Filter icon", image.format(8), "to filter."])
    joined = epub.join_inline_images(md)
    blocks = joined.split("\n\n")
    assert blocks[:2] == [f"3. Start the editor.\n4. Click on the *Settings* icon {image.format(1)} on the top toolbar.",
                          f"Click on {image.format(2)}, and enter **From** {image.format(3)} and **To**."]
    assert blocks[2:] == ["The window opens.", image.format(4), "on the left you see a list.", "Click **Save** as shown",
                          image.format(5), "**Figure 1.2** Saving", "a. first item",
                          f"Open the dialog {image.format(6)} to continue.",
                          f"Click the icons {image.format(7)} {image.format(8)} to filter."]

    class Reader:
        def read(self, ref, out):
            tall = ref.endswith(":6")
            fitz.Pixmap(fitz.csRGB, 20, 300 if tall else 20, bytes(20 * (300 if tall else 20) * 3), False).save(out)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    cfg = type("Cfg", (), {"output": tmp_path})()
    out = parse._export_images(cfg, joined, None, [], Reader())
    assert "Click on ![](images/page_1_block_2.png), and enter" in out                   # 不到 1 KB 的小图标也留着
    assert "Open the dialog \n\n![](images/page_1_block_6.png)\n\n to continue." in out    # 不是图标：单独成段


def test_parse_epub_runs_privacy_check_and_parses_the_whole_book(tmp_path, monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        if cmd[1] == "parse":
            out = cmd[cmd.index("-o") + 1]
            out.write_text("# x\n", encoding="utf-8")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(parse, "check_local_only", lambda mineru: calls.append(["privacy"]))
    monkeypatch.setattr(parse.subprocess, "run", run)
    def make_epub(path, body):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            z.writestr("OEBPS/ch1.xhtml", f"<html><body>{body}</body></html>")
    make_epub(tmp_path / "b.epub", "<p>Plain prose.</p><pre>a = 1\nb = 2</pre>")
    cfg = type("Cfg", (), {"output": tmp_path, "input": tmp_path / "b.epub", "mineru": "mineru", "name": "b"})()
    assert parse.parse_epub(cfg) == "# x\n"
    assert calls[1][2] == str(tmp_path / "b.epub")                               # 没有要改的代码清单：解析原文件
    assert calls[0] == ["privacy"]
    cmd = calls[1]
    assert "--pages" not in cmd and cmd[cmd.index("--tier") + 1] == "flash" and "--remote" not in cmd
    assert (tmp_path / "source_all.md").exists()
    parse.parse_epub(cfg)                                                         # 有缓存：不再调 MinerU
    assert len(calls) == 2
    # 有用 <br/> 排的代码：解析改过的副本，解析完删掉，原文件不动
    out2 = tmp_path / "c"
    out2.mkdir()
    make_epub(tmp_path / "c.epub", "<pre>a = 1<br/>b = 2</pre>")
    seen = []
    monkeypatch.setattr(parse.subprocess, "run", lambda cmd, **kw: seen.append(
        zipfile.ZipFile(cmd[2]).read("OEBPS/ch1.xhtml").decode()) or run(cmd, **kw))
    cfg2 = type("Cfg", (), {"output": out2, "input": tmp_path / "c.epub", "mineru": "mineru", "name": "c"})()
    logs = []
    parse.parse_epub(cfg2, logs.append)
    assert seen == ["<html><body><pre>a = 1\nb = 2</pre></body></html>"] and "代码清单" in logs[0]
    assert not (out2 / "source_code.epub").exists()
    assert "<br/>" in zipfile.ZipFile(tmp_path / "c.epub").read("OEBPS/ch1.xhtml").decode()


def test_export_images_reports_progress_for_each_reference(tmp_path, monkeypatch):
    def run(cmd, timeout):
        Path(cmd[-1]).write_bytes(b"x" * 1200)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(parse, "_run", run)
    cfg = type("Cfg", (), {"output": tmp_path, "mineru": "mineru"})()
    progress = []
    md = "![a](doc:one)\n![b](doc:two)"
    assert parse.export_images(cfg, md, lambda done, total: progress.append((done, total))).count("images/") == 2
    assert progress == [(0, 2), (1, 2), (2, 2)]


@pytest.fixture
def epub_book(tmp_path):
    src = tmp_path / "inbox" / "sample.epub"
    make_epub(src, cover_metadata=True)
    work = tmp_path / "work" / "sample"
    (work / "images").mkdir(parents=True)
    (work / "source_all.md").write_text(EPUB_MD, encoding="utf-8")
    solid_png(300, 450, (40, 90, 160)).save(work / "images" / "page_1_block_1.png")
    solid_png(1200, 600, (200, 50, 50)).save(work / "images" / "page_3_block_6.png")
    cfg = tmp_path / "configs" / "sample.toml"
    cfg.parent.mkdir()
    cfg.write_text('input = "../inbox/sample.epub"\noutput = "../work/sample"\ndomain = "ERP"\n'
                   '[structure]\nchapter_words = []\nheadings = "markdown"\n', encoding="utf-8")
    return cfg


def keep_tables(url, model, system, user, **kw):
    """伪模型；Markdown 表格原样返回（真实模型保留表格结构，只译单元格）。"""
    import json
    items = json.loads(user)
    tables = {item["i"]: item["src"] for item in items if item["src"].startswith("|")}
    return [{"i": r["i"], "zh": tables.get(r["i"], r["zh"])} for r in fake_ask_json(url, model, system, user, **kw)]


def test_epub_end_to_end_with_fake_model(epub_book, monkeypatch):
    monkeypatch.setattr(translate, "ask_json", keep_tables)
    monkeypatch.setattr(parse, "check_local_only", lambda mineru: pytest.fail("有解析缓存时不应调用 MinerU"))
    cfg = config.load(epub_book)
    assert cfg.is_epub
    pipeline.run(cfg)
    out = cfg.output
    zh_md = (out / "zh.md").read_text(encoding="utf-8")
    assert "# 译1 Einleitung" in zh_md and "## 译Grundlagen" in zh_md
    assert "<table>" in (out / "zh.html").read_text(encoding="utf-8")            # Markdown 表格排成表格
    assert '<div class="cover">' not in (out / "zh.html").read_text(encoding="utf-8")
    assert not (out / "images" / "epub_cover.png").exists()                     # spine 中已有封面，不重复插入
    html = (out / "zh.html").read_text(encoding="utf-8")
    assert '<body class="epub">' in html and html.count('<div class="front"></div>') == 3
    pdf = fitz.open(out / "zh.pdf")
    assert round(pdf[0].rect.width) == epub.PAGE_SIZE[0]                         # EPUB 没有开本：用默认值
    titles = [t for _, t, _ in pdf.get_toc()]
    assert "目录" in titles and "译1 Einleitung" in titles and "译2 Auswertung" in titles
    html = (out / "zh.html").read_text(encoding="utf-8")
    assert 'src="images/page_3_block_6.jpg" style="width:364pt"' in html         # 宽图缩到版心（432 - 左右页边 68）
    assert 'src="images/page_1_block_1.jpg" style="width:225pt"' in html         # 小图按 96dpi 原大
    nav = html.split('<nav class="toc">', 1)[1].split("</nav>", 1)[0]
    assert nav.count('<div class="l1">') == 2 and '<div class="l2">' not in nav
    for name in ("zh.pdf", "bi.pdf"):
        assert not qa.residue(fitz.open(out / name)), name
    preflight_md = (out / "qa" / "preflight.md").read_text(encoding="utf-8")
    assert "图注格式" not in preflight_md and "书签" not in preflight_md        # 只对 PDF 做的检查跳过
    assert "残留标记 0 类" in (out / "qa" / "report.md").read_text(encoding="utf-8")
    from .test_epub_out import check_epub                                       # EPUB 输入另出一份中文 EPUB
    _, files = check_epub(out / "zh.epub")
    chapters = [text for name, text in files.items() if name.startswith("chapter")]
    assert len(chapters) == 3 and "译1 Einleitung" in chapters[1] and "译2 Auswertung" in chapters[2]
    assert 'src="images/page_3_block_6.png"' in "".join(chapters) and "<table>" in "".join(chapters)

    cfg_path = epub_book
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8") + "[render]\npage_size = [420, 595]\n", encoding="utf-8")
    monkeypatch.setattr(translate, "ask_json", lambda *a, **k: pytest.fail("render 不应调用模型"))
    pipeline.run(config.load(cfg_path), offline=True)
    assert round(fitz.open(out / "zh.pdf")[0].rect.width) == 420                # 开本可配置


def test_bad_page_size_and_headings_are_rejected(epub_book):
    text = epub_book.read_text(encoding="utf-8")
    epub_book.write_text(text + "[render]\npage_size = [10, 10]\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="page_size"):
        config.load(epub_book)
    epub_book.write_text(text.replace('headings = "markdown"', 'headings = "html"'), encoding="utf-8")
    with pytest.raises(SystemExit, match="headings"):
        config.load(epub_book)


def test_dt_picks_up_epub_and_generates_its_config(tmp_path, monkeypatch):
    from doctrans import glossary
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    monkeypatch.setattr(glossary, "build", lambda *a: pytest.fail("EPUB 不从索引生成术语表"))
    book = tmp_path / "inbox" / "Jane Roe - Demo Handbook (2021, Example Press).epub"
    make_epub(book, title="", language="")                                      # 元数据缺失：用文件名、按正文猜语言
    (tmp_path / "inbox" / "notes.txt").write_text("x", encoding="utf-8")
    assert [p.name for p in auto.resolve("inbox")] == [book.name]
    assert auto.resolve("demo handbook (2021, example press)") == [book]
    path = auto.ensure_config(book)
    cfg = config.load(path)
    assert cfg.is_epub and cfg.headings == "markdown" and cfg.pages == "all"
    assert cfg.source_lang == "German" and cfg.chapter_words == [] and cfg.domain == "Demo Handbook"
    assert "\npages =" not in path.read_text(encoding="utf-8")                   # EPUB 整本翻译，不写页码范围


def test_guess_domain_surfaces_invalid_epub(tmp_path):
    path = tmp_path / "broken.epub"
    path.write_bytes(b"not an EPUB")
    with pytest.raises(zipfile.BadZipFile):
        auto.guess_domain(path)


def test_chinese_epub_takes_its_title_from_the_translated_title_heading():
    """中文 EPUB 的书名用译文里书名那一行标题（大小写、加粗不同也认）；找不到就用原书名。"""
    from doctrans import epub_out
    blocks = ["## The Project Gutenberg eBook of Die Verwandlung", "# **DIE VERWANDLUNG**", "Als Gregor Samsa erwachte.", "# I."]
    zh = ["## 古腾堡电子书：《变形记》", "# **变形记**", "格里高尔·萨姆沙醒来。", "# 一"]
    assert epub_out.translated_title("Die Verwandlung", blocks, zh) == "变形记"
    assert epub_out.translated_title("Walden", blocks, zh) == "Walden"
    assert epub_out.translated_title("Die Verwandlung", blocks[:1], zh[:1]) == "Die Verwandlung"   # 只有「eBook of …」不算
    assert epub_out.translated_title("Die Verwandlung", ["# Die Verwandlung"], ["# Die Verwandlung"]) == "Die Verwandlung"


def test_word_and_epub_images_are_shrunk_to_the_page_and_photos_become_jpeg(tmp_path):
    """Word、EPUB 的图按版心宽度、200 DPI 缩小；照片类（JPEG 不到 PNG 一半）改存 JPEG，线条图和带透明的照旧 PNG。"""
    images = tmp_path / "images"
    images.mkdir()
    photo = solid_png(2400, 1600, (120, 90, 60))                       # 噪点多：像照片
    photo.save(images / "page_1_block_1.png")
    diagram = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 600, 400), False)
    diagram.set_rect(diagram.irect, (255, 255, 255))
    diagram.set_rect(fitz.IRect(50, 50, 300, 200), (0, 0, 200))          # 大块纯色：线条图
    diagram.save(images / "page_2_block_1.png")
    alpha = fitz.Pixmap(solid_png(300, 200, (10, 200, 10)), 1)            # 带透明通道
    alpha.save(images / "page_3_block_1.png")
    md = "\n\n".join(f"![](images/page_{i}_block_1.png)" for i in (1, 2, 3))
    before = (images / "page_1_block_1.png").stat().st_size
    figs = figures.scaled_html(md, tmp_path, 400)
    photo_tag = figs["![](images/page_1_block_1.png)"]
    assert 'src="images/page_1_block_1.jpg"' in photo_tag and "width:400pt" in photo_tag
    small = fitz.Pixmap(str(images / "page_1_block_1.jpg"))
    assert small.width == round(400 * 200 / 72) and small.height == round(small.width * 1600 / 2400)
    assert (images / "page_1_block_1.jpg").stat().st_size < before / 4
    assert (images / "page_1_block_1.png").exists()                          # 原图留着（中文 EPUB 还用它）
    assert 'src="images/page_2_block_1.png"' in figs["![](images/page_2_block_1.png)"]
    assert 'src="images/page_3_block_1.png"' in figs["![](images/page_3_block_1.png)"]
    assert "width:225pt" in figs["![](images/page_3_block_1.png)"]            # 小图不放大：300px × 0.75


def test_code_listings_with_br_or_one_element_per_line_become_pre_with_newlines():
    """MinerU 只认 <pre> 里真正的换行：用 <br/>、每行一个 <div>/<p> 排的代码会挤成一行，或拆成正文段落。
    解析前在副本里改成带换行的 <pre>，缩进照留；正文段落和本来就好的 <pre> 不动。"""
    fix = epub.normalize_code_listings
    assert fix("<pre>a = 1<br/>b = 2<br />    c = 3</pre>") == "<pre>a = 1\nb = 2\n    c = 3</pre>"
    assert fix("<pre><div>a = 1</div><div>    b = 2</div></pre>") == "<pre>a = 1\n    b = 2</pre>"
    assert fix('<p class="programlisting">a = 1<br/>&#160;&#160;b = 2</p>') == "<pre>a = 1\n&#160;&#160;b = 2</pre>"
    assert fix('<p>x</p><p class="code">a = 1</p>\n<p class="code">  b = 2</p><p>y</p>') == \
        "<p>x</p><pre>a = 1\n  b = 2</pre><p>y</p>"
    assert fix("<p>See <code>a = 1<br/>b = 2</code> here.</p>") == "<p>See </p><pre>a = 1\nb = 2</pre><p> here.</p>"
    assert fix("<li><code>a = 1<br/>b = 2</code></li>") == "<li><pre>a = 1\nb = 2</pre></li>"   # 不在段落里
    for same in ["<pre>a = 1\nb = 2</pre>", "<p>Prose line one.<br/>Prose line two.</p>", "<p>Use <code>pip</code> now.</p>",
                 '<p class="codeine">Dr. Smith<br/>London</p>',
                 '<div class="sourceCode"><pre class="sourceCode">a = 1\nb = 2</pre></div>']:
        assert fix(same) == same, same


def test_thumbnails_are_replaced_by_the_full_size_images_they_link_to(tmp_path):
    png = lambda w, h: solid_png(w, h, (40, 90, 160)).tobytes("png")
    linked = lambda href, src, extra="": f'<a href="{href}" id="f"><img alt="x" src="{src}"{extra}/></a>'
    body = [linked("img-1.xhtml", "small/a%20b.png", ' width="40" height="20"'),   # 附属页上的高清图
            linked("big/a%20b.png", "small/a%20b.png"),                           # 直接链接到图片
            linked("img-1.xhtml", "small/other.png"),                             # 比例不同：不是同一张图
            linked("big/a%20b.png", "big/a%20b.png"),                             # 已经是高清图
            linked("long.xhtml", "small/a%20b.png"),                              # 附属页，但是正文
            linked("c2.xhtml", "small/a%20b.png"),                                # 主阅读流里的页：图本来就会出现
            linked("https://example.org/a.png", "small/a%20b.png"),
            linked("missing.xhtml", "small/a%20b.png"),
            '<img src="small/a%20b.png"/>']
    full_page = '<div><a href="c1.xhtml#f"><img src="big/a%20b.png"/></a><p>Figure 1 Caption</p></div>'
    pages = {"c1.xhtml": "\n".join(body), "c2.xhtml": full_page, "img-1.xhtml": full_page,
             "long.xhtml": full_page + "<p>" + "word " * 100 + "</p>"}
    aux = ("img-1.xhtml", "long.xhtml")
    items = "".join(f'<item id="{n[:-6]}" href="{n}" media-type="application/xhtml+xml"/>' for n in pages)
    spine = "".join(f'<itemref idref="{n[:-6]}"' + (' linear="no"' if n in aux else "") + "/>" for n in pages)
    src, dst = tmp_path / "a.epub", tmp_path / "b.epub"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="O/c.opf"/></rootfiles></container>')
        z.writestr("O/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata/>'
                   f"<manifest>{items}</manifest><spine>{spine}</spine></package>")
        for name, text in pages.items():
            z.writestr(f"O/{name}", XHTML.format(text))
        for name, data in {"small/a b.png": png(40, 20), "small/other.png": png(40, 40), "big/a b.png": png(120, 60)}.items():
            z.writestr(f"O/{name}", data)
    assert epub.normalized_copy(src, dst) == (0, 2)
    with zipfile.ZipFile(dst) as z, zipfile.ZipFile(src) as before:
        lines = z.read("O/c1.xhtml").decode().split("\n")
        assert z.namelist() == before.namelist()
        assert all(z.read(n) == before.read(n) for n in z.namelist() if n != "O/c1.xhtml")
    assert lines[0].endswith('<a href="img-1.xhtml" id="f"><img alt="x" src="big/a%20b.png"/></a>')
    assert lines[1] == '<a href="big/a%20b.png" id="f"><img alt="x" src="big/a%20b.png"/></a>'
    assert lines[2:8] == body[2:8] and lines[8].startswith(body[8])
