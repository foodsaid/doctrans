"""中文 EPUB 输出（EPUB 输入时和 PDF 一起生成，方便在手机和阅读器上读）。

章节内容来自译文 Markdown，经排版同一套转换和白名单过滤（render.to_html），再用 tinyhtml5（WeasyPrint 的依赖）
解析、按 XML 序列化成合法的 XHTML。每章一个文件；目录有 EPUB 3 的 nav.xhtml，也有老阅读器认的 toc.ncx。
不嵌字体（阅读器用自己的中文字体），图片只收 images/ 目录里被引用到的文件。
"""
import datetime
import hashlib
import html
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import tinyhtml5

from .render import to_html

XHTML = "http://www.w3.org/1999/xhtml"
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
CSS = """body { margin: 0 4%; line-height: 1.7; text-align: justify; }
h1, h2, h3, h4 { line-height: 1.4; text-align: left; page-break-after: avoid; }
h1 { font-size: 1.5em; margin: 1.2em 0 0.8em; }
h2 { font-size: 1.25em; margin: 1.2em 0 0.6em; }
h3 { font-size: 1.1em; }
p { margin: 0.5em 0; text-indent: 0; }
img { max-width: 100%; height: auto; }
img.icon { height: 1.5em; vertical-align: middle; }
.fig, .cover { text-align: center; margin: 1em 0; }
p.cap { text-align: center; font-size: 0.9em; }
table { border-collapse: collapse; margin: 1em 0; font-size: 0.9em; }
th, td { border: 1px solid #999; padding: 0.2em 0.4em; vertical-align: top; }
pre, code { font-family: monospace; font-size: 0.9em; }
pre { white-space: pre-wrap; background: #f4f4f4; padding: 0.5em; }
blockquote { margin: 0.5em 1.5em; }
"""

ET.register_namespace("", XHTML)


def _xhtml_body(markdown_text):
    """Markdown → 过滤后的 HTML → <body> 里的 XHTML 片段。"""
    root = tinyhtml5.parse(to_html(markdown_text))
    body = root.find(f"{{{XHTML}}}body")
    if body is None:
        return "", None
    text = ET.tostring(body, encoding="unicode")  # 整体序列化：命名空间只声明在 <body> 上，去掉外层后正文不带 xmlns
    m = re.fullmatch(r"<body[^>]*>(.*)</body>|<body[^>]*/>", text, re.S)
    return (m.group(1) or "") if m else "", body


def _page(title, body):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            f'<html xmlns="{XHTML}" xmlns:epub="http://www.idpf.org/2007/ops" lang="zh-CN" xml:lang="zh-CN">'
            f'<head><meta charset="utf-8"/><title>{html.escape(title)}</title>'
            '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
            f'<body>{body}</body></html>')


def _headings(body_element, file_name):
    """章节文件里的一、二级标题 [(级别, 文字, 链接)]，给目录用。"""
    found = []
    if body_element is None:
        return found
    for element in body_element.iter():
        m = re.fullmatch(rf"\{{{XHTML}\}}h([12])", element.tag)
        if m:
            text = " ".join("".join(element.itertext()).split())
            if text:
                anchor = element.get("id")
                found.append((int(m.group(1)), text, f"{file_name}#{anchor}" if anchor else file_name))
    return found


def translated_title(title, blocks, zh):
    """书名那一行标题（「# DIE VERWANDLUNG」）的译文当中文 EPUB 的书名；没有这一行、或者没译出来，用原书名。"""
    plain = lambda text: re.sub(r"[#*_\s]+", " ", text).strip()
    for src, cn in zip(blocks, zh):
        if src.startswith("#") and title and plain(src).casefold() == plain(title).casefold():
            name = plain(cn)
            return name if name and name.casefold() != plain(title).casefold() else title
    return title


def write(out_path, chapters, title, images_dir, authors=(), cover=None, language="zh-CN", source_id=""):
    """chapters：[(章名, Markdown)]，章名为空时用正文里的第一个标题。cover：封面图片路径（images 目录里），可无。
    source_id 用于生成稳定的书号（同一本书重跑时不变）。"""
    out_path, images_dir = Path(out_path), Path(images_dir)
    files, toc, used = [], [], set()
    if cover:
        cover = Path(cover)
        used.add(cover.name)
        files.append(("cover.xhtml", _page(title, f'<div class="cover"><img src="images/{html.escape(cover.name)}" '
                                                 f'alt="{html.escape(title)}"/></div>')))
    for n, (name, markdown_text) in enumerate(chapters, start=1):
        file_name = f"chapter{n:03d}.xhtml"
        body, element = _xhtml_body(markdown_text)
        if not body.strip():
            continue
        heads = _headings(element, file_name)
        label = name or (heads[0][1] if heads else f"第 {n} 部分")
        for src in re.findall(r'<img [^>]*?src="images/([^"/]+)"', body):
            if (images_dir / html.unescape(src)).is_file():
                used.add(html.unescape(src))
        files.append((file_name, _page(label, body)))
        subs = [(text, link) for level, text, link in heads if level == 2]
        toc.append((label, file_name, subs))
    if not toc:
        raise ValueError("没有可写进 EPUB 的内容")

    book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, 'doctrans:' + (source_id or title))}"
    modified = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    esc = html.escape
    link = lambda href, text: f'<a href="{esc(href)}">{esc(text)}</a>'
    nav_items = []
    for label, f, subs in toc:
        inner = "".join(f"<li>{link(href, text)}</li>" for text, href in subs)
        nav_items.append(f"<li>{link(f, label)}" + (f"<ol>{inner}</ol>" if inner else "") + "</li>")
    nav = _page("目录", f'<nav epub:type="toc" id="toc"><h1>目录</h1><ol>{"".join(nav_items)}</ol></nav>')
    order = 0

    def nav_point(text, href):
        nonlocal order
        order += 1
        return (f'<navPoint id="p{order}" playOrder="{order}"><navLabel><text>{esc(text)}</text></navLabel>'
                f'<content src="{esc(href)}"/>')

    points = []
    for label, f, subs in toc:
        head = nav_point(label, f)
        inner = "".join(nav_point(text, href) + "</navPoint>" for text, href in subs)
        points.append(head + inner + "</navPoint>")
    ncx = ('<?xml version="1.0" encoding="utf-8"?>\n<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
           f'<head><meta name="dtb:uid" content="{esc(book_id)}"/></head><docTitle><text>{esc(title)}</text></docTitle>'
           f'<navMap>{"".join(points)}</navMap></ncx>')

    images = sorted(name for name in used if Path(name).suffix.lower() in MEDIA_TYPES)
    image_id = {name: f"img{i}" for i, name in enumerate(images, start=1)}
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
                '<item id="css" href="style.css" media-type="text/css"/>']
    manifest += [f'<item id="f{i}" href="{f}" media-type="application/xhtml+xml"/>' for i, (f, _) in enumerate(files)]
    manifest += [f'<item id="{image_id[name]}" href="images/{esc(name)}" media-type="{MEDIA_TYPES[Path(name).suffix.lower()]}"'
                 + (' properties="cover-image"' if cover and name == cover.name else "") + "/>" for name in images]
    spine = "".join(f'<itemref idref="f{i}"/>' for i in range(len(files)))
    creators = "".join(f"<dc:creator>{esc(a)}</dc:creator>" for a in authors if a)
    cover_meta = f'<meta name="cover" content="{image_id[cover.name]}"/>' if cover and cover.name in image_id else ""
    opf = ('<?xml version="1.0" encoding="utf-8"?>\n'
           '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" xml:lang="zh-CN">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f'<dc:identifier id="bookid">{esc(book_id)}</dc:identifier><dc:title>{esc(title)}</dc:title>'
           f'<dc:language>{esc(language)}</dc:language>{creators}'
           f'<meta property="dcterms:modified">{modified}</meta>{cover_meta}</metadata>'
           f'<manifest>{"".join(manifest)}</manifest><spine toc="ncx">{spine}</spine></package>')
    container = ('<?xml version="1.0" encoding="utf-8"?>\n'
                 '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                 '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 '</rootfiles></container>')

    tmp = out_path.with_suffix(".epub.tmp")
    with zipfile.ZipFile(tmp, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip", compress_type=zipfile.ZIP_STORED)  # 必须第一个、不压缩
        deflate = {"compress_type": zipfile.ZIP_DEFLATED}
        z.writestr("META-INF/container.xml", container, **deflate)
        z.writestr("OEBPS/content.opf", opf, **deflate)
        z.writestr("OEBPS/nav.xhtml", nav, **deflate)
        z.writestr("OEBPS/toc.ncx", ncx, **deflate)
        z.writestr("OEBPS/style.css", CSS, **deflate)
        for name, page in files:
            z.writestr(f"OEBPS/{name}", page, **deflate)
        for name in images:
            z.write(images_dir / name, f"OEBPS/images/{name}", compress_type=zipfile.ZIP_STORED)  # PNG/JPEG 已压缩
    tmp.replace(out_path)
    return out_path


def source_id(path):
    """原书文件的指纹，用作书号的一部分。"""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16]
