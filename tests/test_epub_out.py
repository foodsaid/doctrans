"""中文 EPUB 输出和同名不同格式的配置命名。用合成文档和伪模型，不依赖真实书、MinerU 或模型服务。"""
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

import pytest

from doctrans import auto, config, epub, epub_out, pipeline
from doctrans.inspect_pdf import config_name
from doctrans.structure import chapter_pattern

from .conftest import solid_png
from .test_docx import make_docx
from .test_epub import make_epub

OPF = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}


def check_epub(path):
    """EPUB 的基本结构：mimetype 第一个且不压缩、container 指向 OPF、清单里的文件都在、
    所有 XHTML 是合法 XML、正文里引用的图片都在清单里。返回 (OPF, {文件名: 内容})。"""
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        assert infos[0].filename == "mimetype" and infos[0].compress_type == zipfile.ZIP_STORED
        assert z.read("mimetype") == b"application/epub+zip"
        assert z.testzip() is None
        rootfile = ET.fromstring(z.read("META-INF/container.xml")).find(
            ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile").get("full-path")
        opf = ET.fromstring(z.read(rootfile))
        base = posixpath.dirname(rootfile)
        files = {}
        for item in opf.iterfind("opf:manifest/opf:item", OPF):
            name = posixpath.join(base, item.get("href"))
            data = z.read(name)                                                   # 清单里的文件都在包里
            if item.get("media-type") == "application/xhtml+xml":
                ET.fromstring(data)                                               # 合法 XML
                files[item.get("href")] = data.decode("utf-8")
        manifest = {i.get("href") for i in opf.iterfind("opf:manifest/opf:item", OPF)}
        for text in files.values():
            for src in re.findall(r'src="([^"]+)"', text):
                assert src in manifest, src
        spine = [i.get("idref") for i in opf.iterfind("opf:spine/opf:itemref", OPF)]
        ids = {i.get("id") for i in opf.iterfind("opf:manifest/opf:item", OPF)}
        assert spine and set(spine) <= ids
        assert opf.find("opf:metadata/dc:language", OPF).text == "zh-CN"
        assert opf.find("opf:metadata/opf:meta[@property='dcterms:modified']", OPF) is not None
    return opf, files


def test_epub_chapters_split_at_chapter_headings():
    chapter = chapter_pattern([])
    blocks = ["Vorwort", "# 1 Einleitung", "Text", "## 1.1 Mehr", "# 2 Auswertung", "Ende"]
    zh = ["前言文字", "# 1 引言", "正文", "## 1.1 更多", "# 2 分析", "结尾"]
    parts = pipeline.epub_chapters(blocks, zh, 1, chapter.match)
    assert parts == [("前言", "前言文字"), ("", "# 1 引言\n\n正文\n\n## 1.1 更多"), ("", "# 2 分析\n\n结尾")]
    assert pipeline.epub_chapters(["a", "b"], ["甲", "乙"], 0, chapter.match) == [("", "甲\n\n乙")]   # 没有标题：一整份


def test_write_epub_builds_a_valid_book_with_nav_ncx_cover_and_images(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    solid_png(40, 30, (10, 120, 200)).save(images / "page_1_block_1.png")
    solid_png(60, 80, (200, 10, 10)).save(images / "epub_cover.png")
    chapters = [("前言", "这是前言。"),
                ("", "# 1 引言\n\n正文 <b>加粗</b> & 符号\n\n![](images/page_1_block_1.png)\n\n## 1.1 小节\n\n"
                     "| 甲 | 乙 |\n|---|---|\n| 1 | 2 |"),
                ("", "<script>alert(1)</script>\n\n# 2 分析\n\n结尾<br>换行")]
    out = epub_out.write(tmp_path / "zh.epub", chapters, "Das Handbuch", images, authors=["A. Autor"],
                         cover=images / "epub_cover.png", source_id="abc")
    opf, files = check_epub(out)
    assert opf.find("opf:metadata/dc:creator", OPF).text == "A. Autor"
    covers = [i for i in opf.iterfind("opf:manifest/opf:item", OPF) if i.get("properties") == "cover-image"]
    assert [c.get("href") for c in covers] == ["images/epub_cover.png"]
    body = "".join(files.values())
    assert "<script" not in body and "&lt;script&gt;" in body                   # 和排版同一套白名单过滤：只剩文字
    assert "<table>" in body and 'src="images/page_1_block_1.png"' in body
    nav = files["nav.xhtml"]
    assert ">前言<" in nav and ">1 引言<" in nav and ">1.1 小节<" in nav and ">2 分析<" in nav
    with zipfile.ZipFile(out) as z:
        ncx = z.read("OEBPS/toc.ncx").decode()
        orders = [int(n) for n in re.findall(r'playOrder="(\d+)"', ncx)]
        assert orders == list(range(1, len(orders) + 1)) and len(orders) == 4
    again = epub_out.write(tmp_path / "again.epub", chapters, "Das Handbuch", images, source_id="abc")
    ident = lambda p: check_epub(p)[0].find("opf:metadata/dc:identifier", OPF).text
    assert ident(out) == ident(again)                                            # 同一本书重跑书号不变
    book = epub.Book(out)                                                         # 自己的 EPUB 读取器也能读
    assert book.title == "Das Handbuch" and [t for _, t in book.toc][:2] == ["前言", "1 引言"]
    with pytest.raises(ValueError):
        epub_out.write(tmp_path / "empty.epub", [("", "   ")], "x", images)


def test_config_names_for_the_same_book_in_several_formats(tmp_path):
    configs = tmp_path / "configs"
    configs.mkdir()
    book_pdf, book_epub, other_pdf = tmp_path / "a" / "Buch.pdf", tmp_path / "Buch.epub", tmp_path / "b" / "Buch.pdf"

    def write(name, target):
        (configs / f"{name}.toml").write_text(f'input = "{target.as_posix()}"\noutput = "../work/{name}"\n',
                                              encoding="utf-8")

    assert config_name(book_pdf, configs, "Buch") == ("Buch", False)
    write("Buch", book_pdf)
    assert config_name(book_pdf, configs, "Buch") == ("Buch", True)              # 同一个文件：沿用
    assert config_name(book_epub, configs, "Buch") == ("Buch (epub)", False)     # 另一种格式：按格式命名
    write("Buch (epub)", book_epub)
    assert config_name(book_epub, configs, "Buch") == ("Buch (epub)", True)
    assert config_name(other_pdf, configs, "Buch") == ("Buch (2)", False)        # 同格式的另一个文件：编号
    write("buch", book_pdf)
    assert config_name(tmp_path / "buch.docx", configs, "buch") == ("buch-docx", False)   # 短名用连字符


def test_dt_keeps_pdf_and_epub_of_the_same_book_apart_and_shares_the_glossary(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    inbox = tmp_path / "inbox"
    make_epub(inbox / "Handbuch.epub")
    make_docx(inbox / "Handbuch.docx")
    first = auto.ensure_config(inbox / "Handbuch.epub")
    second = auto.ensure_config(inbox / "Handbuch.docx")
    assert first.stem == "Handbuch" and second.stem == "Handbuch (docx)"
    a, b = config.load(first), config.load(second)
    assert a.output != b.output and b.output.name == "Handbuch (docx)"
    globs = re.search(r"^glossaries = (.*)$", second.read_text(encoding="utf-8"), re.M).group(1)
    assert globs.index("Handbuch (docx)/") < globs.index("glossary/Handbuch/") < globs.index("common")  # 共用 EPUB 那份的术语表
    assert "glossary/Handbuch/" not in first.read_text(encoding="utf-8").split("glossaries", 1)[1].replace(
        '"../glossary/Handbuch/*.csv"', "", 1)                                    # 第一份只有自己的和 common
    assert auto.ensure_config(inbox / "Handbuch.docx") == second                  # 再跑一次：认得是同一份配置
    with pytest.raises(SystemExit, match="加上扩展名"):
        auto.resolve("Handbuch")
    assert auto.resolve("Handbuch.docx") == [(inbox / "Handbuch.docx").absolute()]
