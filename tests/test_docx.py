"""Word（.docx）输入：手工拼出的最小 DOCX 和按 MinerU 4.4.0 实际输出格式伪造的解析结果，不依赖真实文档、MinerU 或模型服务。"""
import zipfile

import pymupdf as fitz
import pytest

from doctrans import auto, config, office, parse, pipeline, qa, translate
from doctrans.structure import to_blocks

from .conftest import solid_png
from .test_epub import keep_tables

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def para(text, style=None):
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def make_docx(path, title="Handbuch der Software", language="de-DE", page=(11906, 16838), styles=True):
    """A4（twips）、标题样式用德文界面的样式 ID（Überschrift1），页眉页脚各一段。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join([
        para("Handbuch der Software", "Titel"), para("Version 2024"),
        para("1 Einleitung", "berschrift1"), para("Die Software unterstützt die Verwaltung der Rechnungen."),
        para("1.1 Grundlagen", "berschrift2"), para("Ein Absatz."),
        para("2 Auswertung", "berschrift1"), para("Sie können die Daten pflegen."),
    ])
    sect = f'<w:sectPr><w:pgSz w:w="{page[0]}" w:h="{page[1]}"/></w:sectPr>' if page else ""
    files = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        "word/document.xml": f'<?xml version="1.0"?><w:document {W}><w:body>{body}{sect}</w:body></w:document>',
        "word/header1.xml": f'<?xml version="1.0"?><w:hdr {W}>{para("Handbuch – Kopfzeile")}</w:hdr>',
        "word/footer1.xml": f'<?xml version="1.0"?><w:ftr {W}>{para("Vertraulich")}<w:p/></w:ftr>',
        "docProps/core.xml": (
            '<?xml version="1.0"?><cp:coreProperties '
            'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title>'
            f'<dc:language>{language}</dc:language></cp:coreProperties>'),
    }
    if styles:
        files["word/styles.xml"] = (
            f'<?xml version="1.0"?><w:styles {W}>'
            '<w:style w:styleId="Titel"><w:name w:val="Title"/></w:style>'
            '<w:style w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style>'
            '<w:style w:styleId="berschrift2"><w:name w:val="heading 2"/></w:style>'
            '</w:styles>')
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return path


# MinerU 4.4.0 解析上面这类文档的实际输出格式：一级标题整段加粗、图注整段加粗、列表跨章续号、页眉页脚追加在末尾
DOCX_MD = """<!-- page 1 of 1 -->

# Handbuch der Software

Version 2024

## **1 Einleitung**

Die Software unterstützt die Verwaltung der Rechnungen und Lieferanten. Sie können die Daten pflegen.

### **1.1 Grundlagen**

Ein Absatz.

#### **1.1.1 Details**

1. Schritt eins
2. Schritt zwei

![Image block](doc:7e60a3a/tier:flash/page:1/block:9)

**Abbildung 1.1: Übersicht**

## **2 Auswertung**

Die Software unterstützt die Verwaltung der Rechnungen und Lieferanten. Sie können die Daten pflegen.

### **2.1 Berichte**

Ein Absatz.

3. Schritt eins
4. Schritt zwei

Handbuch – Kopfzeile

Vertraulich
"""


def test_docx_metadata_headings_page_size_and_furniture(tmp_path):
    d = office.Document(make_docx(tmp_path / "a.docx"))
    assert d.title == "Handbuch der Software" and d.language == "de-DE"
    assert d.headings == ["1 Einleitung", "2 Auswertung"]                       # 一级标题样式（按内部名，不看界面语言）
    assert d.page_size == (595, 842)                                             # A4，twips → pt
    assert d.furniture == {"Handbuch – Kopfzeile", "Vertraulich"}
    assert "Rechnungen" in d.sample_text()


def test_docx_without_styles_or_page_size_and_invalid_files(tmp_path, monkeypatch):
    d = office.Document(make_docx(tmp_path / "a.docx", page=None, styles=False))
    assert d.page_size is None and d.headings == []
    assert office.Document(make_docx(tmp_path / "b.docx", page=(10, 10))).page_size is None  # 不合理的尺寸不用
    bad = tmp_path / "bad.docx"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("other.xml", "<x/>")
    with pytest.raises(ValueError, match="document.xml"):
        office.Document(bad)
    monkeypatch.setattr(office, "MAX_MEMBER", 100)
    with pytest.raises(ValueError, match="太大"):
        office.Document(make_docx(tmp_path / "c.docx"))


def test_docx_markdown_is_unbolded_and_keeps_heading_levels(tmp_path):
    d = office.Document(make_docx(tmp_path / "a.docx"))
    md = office.clean_markdown(DOCX_MD, d)
    assert "## 1 Einleitung" in md and "#### 1.1.1 Details" in md and "**" not in md
    assert "\n\nAbbildung 1.1: Übersicht\n\n" in md
    assert "Kopfzeile" not in md and "Vertraulich" not in md                    # 页眉页脚丢掉
    assert office.chapter_level(md) == 2                                         # 文档标题只出现一次，章在第 2 级
    blocks = to_blocks(md, [], chapter_level=office.chapter_level(md))
    assert "# Handbuch der Software" in blocks and "# 1 Einleitung" in blocks
    assert "## 1.1 Grundlagen" in blocks and "### 1.1.1 Details" in blocks
    assert office.chapter_level("# A\n\n## B") == 1


def test_parse_docx_runs_privacy_check_and_parses_the_whole_document(tmp_path, monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append([str(c) for c in cmd])
        if cmd[1] == "parse":
            cmd[cmd.index("-o") + 1].write_text("# x\n", encoding="utf-8")
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(parse, "check_local_only", lambda mineru: calls.append(["privacy"]))
    monkeypatch.setattr(parse.subprocess, "run", run)
    cfg = type("Cfg", (), {"output": tmp_path, "input": make_docx(tmp_path / "b.docx"), "mineru": "mineru"})()
    assert parse.parse_docx(cfg) == "# x\n"
    assert calls[0] == ["privacy"]
    cmd = calls[1]
    assert "--pages" not in cmd and cmd[cmd.index("--tier") + 1] == "flash" and "--remote" not in cmd


@pytest.fixture
def word_doc(tmp_path):
    make_docx(tmp_path / "inbox" / "sample.docx")
    work = tmp_path / "work" / "sample"
    (work / "images").mkdir(parents=True)
    (work / "source_all.md").write_text(DOCX_MD, encoding="utf-8")
    solid_png(1200, 600, (200, 50, 50)).save(work / "images" / "page_1_block_9.png")
    cfg = tmp_path / "configs" / "sample.toml"
    cfg.parent.mkdir()
    cfg.write_text('input = "../inbox/sample.docx"\noutput = "../work/sample"\ndomain = "ERP"\n'
                   '[structure]\nchapter_words = []\nheadings = "markdown"\n', encoding="utf-8")
    return cfg


def test_docx_end_to_end_with_fake_model(word_doc, monkeypatch):
    monkeypatch.setattr(translate, "ask_json", keep_tables)
    monkeypatch.setattr(parse, "check_local_only", lambda mineru: pytest.fail("有解析缓存时不应调用 MinerU"))
    cfg = config.load(word_doc)
    assert cfg.is_docx and not cfg.is_epub
    pipeline.run(cfg)
    out = cfg.output
    zh_md = (out / "zh.md").read_text(encoding="utf-8")
    assert "# 译1 Einleitung" in zh_md and "## 译1.1 Grundlagen" in zh_md and "Vertraulich" not in zh_md
    html = (out / "zh.html").read_text(encoding="utf-8")
    assert '<body class="epub">' in html and html.count('<div class="front"></div>') == 3
    assert 'src="images/page_1_block_9.jpg" style="width:527pt"' in html          # 宽图缩到版心（595 - 68）
    pdf = fitz.open(out / "zh.pdf")
    assert (round(pdf[0].rect.width), round(pdf[0].rect.height)) == (595, 842)   # 开本取 Word 文档的页面
    titles = [t for _, t, _ in pdf.get_toc()]
    assert "译1 Einleitung" in titles and "译2 Auswertung" in titles
    for name in ("zh.pdf", "bi.pdf"):
        assert not qa.residue(fitz.open(out / name)), name


def test_dt_picks_up_docx_and_generates_its_config(tmp_path, monkeypatch):
    from doctrans import glossary
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    monkeypatch.setattr(glossary, "build", lambda *a: pytest.fail("Word 不从索引生成术语表"))
    doc = tmp_path / "inbox" / "Jane Roe - Demo Handbook (2021, Example Press).docx"
    make_docx(doc, title="", language="")                                        # 元数据缺失：用文件名、按正文猜语言
    assert [p.name for p in auto.resolve("inbox")] == [doc.name]
    assert auto.resolve("demo handbook (2021, example press)") == [doc]
    path = auto.ensure_config(doc)
    cfg = config.load(path)
    assert cfg.is_docx and cfg.headings == "markdown" and cfg.pages == "all"
    assert cfg.source_lang == "German" and cfg.chapter_words == [] and cfg.domain == "Demo Handbook"
    assert "\npages =" not in path.read_text(encoding="utf-8")


def test_legacy_word_files_are_rejected(tmp_path, monkeypatch):
    from doctrans.inspect_pdf import inspect
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    old = tmp_path / "inbox" / "Altes Handbuch.doc"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"\xd0\xcf\x11\xe0" + b"\0" * 100)                          # OLE2 文件头
    make_docx(tmp_path / "inbox" / "neu.docx")
    with pytest.raises(SystemExit, match=r"不支持 \.doc，只支持 \.pdf \.epub \.docx"):
        auto.resolve(str(old))
    with pytest.raises(SystemExit, match="不支持 .doc"):
        auto.resolve("Altes Handbuch.doc")                                       # 在 inbox 里找到的也一样
    with pytest.raises(SystemExit, match="不支持 .doc"):
        inspect(old, tmp_path / "configs")
    assert [p.name for p in auto.resolve("inbox")] == ["neu.docx"]               # 整个目录：.doc 不处理


def test_images_mineru_cannot_decode_are_skipped_and_reported(word_doc, monkeypatch):
    """Word 里的 WMF/EMF 图 MinerU 解不开：略过这张图，不中断整份翻译；其它导出错误照常报错。"""
    calls = []

    def run(cmd, timeout):
        calls.append(cmd[2])
        return type("R", (), {"returncode": 1, "stdout": "",
                              "stderr": "Error: cannot identify image file <_io.BytesIO object at 0x7f>"})()

    monkeypatch.setattr(parse, "_run", run)
    monkeypatch.setattr(translate, "ask_json", keep_tables)
    monkeypatch.setattr(parse, "check_local_only", lambda mineru: None)
    cfg = config.load(word_doc)
    (cfg.output / "images" / "page_1_block_9.png").unlink()
    pipeline.run(cfg)
    assert calls == ["doc:7e60a3a/tier:flash/page:1/block:9"]
    assert "images/" not in (cfg.output / "zh.md").read_text(encoding="utf-8")
    report = (cfg.output / "qa" / "preflight.md").read_text(encoding="utf-8")
    assert "图片无法导出" in report and "block:9" in report
    pipeline.run(cfg)                                                            # 续跑：不再重试，照样记进报告
    assert len(calls) == 1 and "图片无法导出" in (cfg.output / "qa" / "preflight.md").read_text(encoding="utf-8")

    monkeypatch.setattr(parse, "_run", lambda cmd, timeout: type(
        "R", (), {"returncode": 1, "stdout": "", "stderr": "Error: Local mineru server is not running."})())
    (cfg.output / "images" / "page_1_block_9.png").unlink()
    with pytest.raises(RuntimeError, match="not running"):
        parse.export_images(cfg, "![Image block](doc:7e60a3a/tier:flash/page:1/block:9)")


def test_image_alt_text_blocks_from_mineru_are_dropped(tmp_path):
    """MinerU 4.4 在 Word 的每张图后面附 <details><summary>image content</summary>替代文字</details>：图已排进去，这段去掉。"""
    d = office.Document(make_docx(tmp_path / "a.docx"))
    md = ("Text vor dem Bild.\n\n![Image block](doc:1/tier:flash/page:1/block:5)\n\n<details>\n<summary>image content</summary>\n\n"
          "KiCad Flowchart\n</details>\n\nText nach dem Bild.")
    out = office.clean_markdown(md, d)
    assert "details" not in out and "Flowchart" not in out
    assert out == "Text vor dem Bild.\n\n![Image block](doc:1/tier:flash/page:1/block:5)\n\nText nach dem Bild."
