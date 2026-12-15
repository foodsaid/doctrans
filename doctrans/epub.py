"""EPUB 输入：读元数据和目录（生成配置用），整理 MinerU 解析 EPUB 得到的 Markdown。

正文解析交给 MinerU（4.4 起自带 EPUB 解析，flash 档，不用模型，同样只在本机跑）。这里只用标准库读包里的
OPF 和目录文件。EPUB 是使用者给的不可信文件：只读声明过的几个成员，每个限制大小，XML 用标准库解析
（不加载外部实体、不联网）。
"""
import collections
import html
from html.parser import HTMLParser
import posixpath
import re
import shutil
import unicodedata
from urllib.parse import quote, unquote, urlsplit
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pymupdf as fitz

SUFFIXES = (".pdf", ".epub", ".docx")  # dt 收的文件（Word 读取见 office.py）
MAX_MEMBER = 8 * 1024 * 1024  # 单个 OPF / 目录 / 正文文件最多读这么多字节
NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "x": "http://www.w3.org/1999/xhtml",
    "ops": "http://www.idpf.org/2007/ops",
    "ncx": "http://www.daisy.org/z3986/2005/ncx/",
}
LANG_CODES = {"de": "German", "en": "English", "fr": "French", "es": "Spanish", "it": "Italian", "nl": "Dutch"}
PAGE_SIZE = (432, 648)  # EPUB 没有开本：默认 6×9 英寸（常见的技术书开本），可在 [render] page_size 改


def is_epub(path):
    return Path(path).suffix.lower() == ".epub"


class _ImageSources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "img":
            self.sources.extend(value for name, value in attrs if name.lower() == "src" and value)


class _LinkLabels(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self._link = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._link = [dict(attrs).get("href", ""), []]

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._link is not None:
            self.links.append((self._link[0], "".join(self._link[1])))
            self._link = None

    def handle_data(self, data):
        if self._link is not None:
            self._link[1].append(data)


class Book:
    """EPUB 包：标题、语言、目录 [(层级, 标题)]、正文文件顺序。"""

    def __init__(self, path):
        self.path = Path(path)
        container = self._xml("META-INF/container.xml")
        rootfile = container.find(".//c:rootfile", NS)
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError(f"{Path(path).name} 不是有效的 EPUB：找不到 OPF")
        self.opf_path = rootfile.get("full-path")
        opf = self._xml(self.opf_path)
        meta = opf.find("opf:metadata", NS)
        text = lambda tag: (meta.findtext(f"dc:{tag}", "", NS) if meta is not None else "").strip()
        self.title, self.language = text("title"), text("language")
        self.authors = [c.text.strip() for c in meta.iterfind("dc:creator", NS) if c.text and c.text.strip()] \
            if meta is not None else []
        self.manifest = {item.get("id"): item for item in opf.iterfind("opf:manifest/opf:item", NS)}
        self.spine_items = [(self._href(self.manifest[ref.get("idref")]), ref.get("linear", "yes") != "no")
                            for ref in opf.iterfind("opf:spine/opf:itemref", NS)
                            if ref.get("idref") in self.manifest]
        self.spine = [href for href, linear in self.spine_items if linear]
        self.cover_path, self.cover_media_type = self._cover(meta)
        self.cover_in_spine = self._cover_in_spine()
        self.toc = self._nav() or self._ncx(opf)
        self.toc_spine = self._toc_spine()

    def _read(self, name):
        """每次读都重新打开（不长时间占着文件：Windows 上占着的文件删不掉）。"""
        with zipfile.ZipFile(self.path) as z:
            info = z.getinfo(name)
            if info.file_size > MAX_MEMBER:
                raise ValueError(f"EPUB 成员 {name} 太大（{info.file_size} 字节）")
            return z.read(info)

    def _xml(self, name):
        return ET.fromstring(self._read(name))

    def _href(self, item):
        return posixpath.normpath(posixpath.join(posixpath.dirname(self.opf_path), item.get("href", "")))

    def _cover(self, meta):
        item = next((i for i in self.manifest.values()
                     if "cover-image" in (i.get("properties") or "").split()), None)
        if item is None and meta is not None:
            cover = meta.find("opf:meta[@name='cover']", NS)
            item = self.manifest.get(cover.get("content")) if cover is not None else None
        media_type = item.get("media-type", "") if item is not None else ""
        if not media_type.startswith("image/"):
            return None, None
        return self._href(item), media_type

    def read_cover(self):
        """读 OPF 声明的封面图片；没有封面时返回 None。"""
        return self._read(self.cover_path) if self.cover_path else None

    def _cover_in_spine(self):
        if not self.cover_path:
            return False
        uncertain = False
        for name in self.spine:
            try:
                data = self._read(name)
            except (KeyError, ValueError):
                uncertain = True
                continue
            parser = _ImageSources()
            parser.feed(data.decode("utf-8", errors="replace"))
            for source in parser.sources:
                uri = urlsplit(source)
                if uri.scheme or uri.netloc or not uri.path:
                    continue
                path = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(uri.path)))
                if path == self.cover_path:
                    return True
        return None if uncertain else False

    def _nav(self):
        """EPUB 3：manifest 里 properties 含 nav 的文件，取 epub:type="toc" 的 <nav>。"""
        item = next((i for i in self.manifest.values() if "nav" in (i.get("properties") or "").split()), None)
        if item is None:
            return []
        root = self._xml(self._href(item))
        nav = next((n for n in root.iter(f"{{{NS['x']}}}nav") if n.get(f"{{{NS['ops']}}}type") == "toc"), None)
        out = []

        def walk(ol, level):
            for li in ol.findall("x:li", NS):
                label = li.find("x:a", NS)
                label = label if label is not None else li.find("x:span", NS)
                if label is not None:
                    out.append((level, " ".join("".join(label.itertext()).split())))
                for sub in li.findall("x:ol", NS):
                    walk(sub, level + 1)

        for ol in (nav.findall("x:ol", NS) if nav is not None else []):
            walk(ol, 1)
        return out

    def _ncx(self, opf):
        """EPUB 2：spine 的 toc 属性指向的 NCX 文件。"""
        spine = opf.find("opf:spine", NS)
        item = self.manifest.get(spine.get("toc")) if spine is not None else None
        if item is None:
            return []
        out = []

        def walk(parent, level):
            for point in parent.findall("ncx:navPoint", NS):
                label = point.findtext("ncx:navLabel/ncx:text", "", NS)
                out.append((level, " ".join(label.split())))
                walk(point, level + 1)

        nav_map = self._xml(self._href(item)).find("ncx:navMap", NS)
        if nav_map is not None:
            walk(nav_map, 1)
        return out

    def _toc_spine(self):
        """Find a linear spine document whose links reproduce the EPUB navigation TOC."""
        labels = {self._normalize_label(label) for _, label in self.toc}
        if len(labels) < 2:
            return set()
        required = min(8, max(2, (len(labels) + 19) // 20))
        found = set()
        spine_names = {name for name, linear in self.spine_items if linear}
        for name, linear in self.spine_items:
            if not linear or Path(name).suffix.lower() not in {".html", ".htm", ".xhtml"}:
                continue
            parser = _LinkLabels()
            parser.feed(self._read(name).decode("utf-8", errors="replace"))
            links = []
            for href, label in parser.links:
                uri = urlsplit(href)
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(uri.path)))
                if label.strip() and not uri.scheme and not uri.netloc and target in spine_names and target != name:
                    links.append(self._normalize_label(label))
            matched = {label for label in links if label in labels}
            if (len(matched) >= required and len(matched) / len(links) >= 0.8
                    and len(matched) / len(labels) >= 0.1):
                found.add(name)
        return found

    @staticmethod
    def _normalize_label(label):
        return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", label)).strip().casefold()

    def sample_text(self, limit=200_000):
        """正文的纯文字（去标签），用于猜语言。"""
        parts, size = [], 0
        for name in self.spine:
            try:
                raw = self._read(name).decode("utf-8", errors="replace")
            except (KeyError, ValueError):
                continue
            body = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", raw))
            parts.append(body)
            size += len(body)
            if size >= limit:
                break
        return " ".join(parts)[:limit]


def chapter_words(titles):
    """目录里的章节词（「Kapitel 3 …」「Chapter 3 …」，编号全书不重复）。章名直接以编号开头时返回 []；
    认不出来返回 None（用语言默认词）。同 inspect_pdf.suggest 对书签的判断。"""
    numbers = collections.defaultdict(list)
    for t in titles:
        if m := re.match(r"^([^\W\d_]+) (\d+|[A-Z])\b", t.strip()):
            numbers[m.group(1)].append(m.group(2))
    words = [w for w, ns in sorted(numbers.items(), key=lambda kv: -len(kv[1]))
             if len(ns) >= 2 and len(set(ns)) == len(ns)]
    if words:
        return words
    bare = sum(bool(re.match(r"^\d{1,2}(?:[.:—–-]\s+|\s+)\S", t.strip())) for t in titles)
    return [] if bare >= 2 else None


# ---- MinerU 解析 EPUB 的 Markdown → 和 PDF 流程同样的 Markdown ----

ANCHOR = re.compile(r'^<a id="[^"]*"></a>\n?', re.M)            # 每个标题前的锚点
INTERNAL_LINK = re.compile(r"\[([^\]\n]*)\]\(#[^)\s]*\)")       # 书内跳转（锚点已去掉）
FOOTNOTE_SPAN = re.compile(r"<span\b[^>]*>(.*?)</span>", re.S)  # 脚注：<small><span id=… class=… style=…>
IMAGE_LINE = re.compile(r"^!\[[^\]]*\]\(doc:[^)]+\)$")


# ---- 代码清单：解析前改成带真换行的 <pre>（MinerU 只认 <pre> 里的换行字符） ----

BR = re.compile(r"<br\s*/?>", re.I)
CODE_CLASS = r'class="[^"]*\b(?:code|programlisting|listing|sourcecode|source-code)\b[^"]*"'
PRE = re.compile(r"(<pre\b[^>]*>)((?:(?!</pre>).)*)</pre>", re.I | re.S)
LINE_BREAK_TAGS = re.compile(r"</(?:div|p)>\s*<(?:div|p)\b[^>]*>", re.I)
BLOCK_TAG = re.compile(r"</?(?:div|p)\b[^>]*>", re.I)
CODE_PARA = re.compile(rf"<(p|div)\b[^>]*{CODE_CLASS}[^>]*>((?:(?!</?\1\b).)*)</\1>", re.I | re.S)
PARA = re.compile(r"<p\b[^>]*>(?:(?!</p>).)*</p>", re.I | re.S)
CODE_WITH_BR = re.compile(r"<code\b[^>]*>((?:(?!</code>).)*<br\s*/?>(?:(?!</code>).)*)</code>", re.I | re.S)


def _lines(inner):
    return BLOCK_TAG.sub("", LINE_BREAK_TAGS.sub("\n", BR.sub("\n", inner)))


def normalize_code_listings(xhtml):
    """MinerU 解析 EPUB 时只认 <pre> 里真正的换行字符：用 <br/>、每行一个 <div> 排的代码挤成一行，
    排成 class 带 code/listing 的 <p>（每行一个，或一段里用 <br/>）的，成了正文段落、换行变空格。
    把这几种都改成带换行的 <pre>；正文段落、本来就好的 <pre> 原样不动。"""
    xhtml = PRE.sub(lambda m: m.group(1) + _lines(m.group(2)) + "</pre>", xhtml)
    out, pos, run = [], 0, []
    for m in CODE_PARA.finditer(xhtml):
        if "<pre" in m.group(2).lower():  # 外面包一层 class="sourceCode" 的 <pre>：上面已经处理过
            continue
        if run and xhtml[run[-1].end():m.start()].strip():
            out.append("<pre>" + "\n".join(_lines(r.group(2)) for r in run) + "</pre>")
            out.append(xhtml[run[-1].end():m.start()])
            run = []
        elif not run:
            out.append(xhtml[pos:m.start()])
        run.append(m)
        pos = m.end()
    if run:
        out.append("<pre>" + "\n".join(_lines(r.group(2)) for r in run) + "</pre>")
    out.append(xhtml[pos:])
    xhtml = "".join(out)

    def split_paragraph(m):
        para = m.group(0)
        if not CODE_WITH_BR.search(para):
            return para
        open_tag = para[:para.index(">") + 1]
        return CODE_WITH_BR.sub(lambda c: f"</p><pre>{_lines(c.group(1))}</pre>{open_tag}", para)
    xhtml = PARA.sub(split_paragraph, xhtml)
    return CODE_WITH_BR.sub(lambda c: f"<pre>{_lines(c.group(1))}</pre>", xhtml)  # 不在段落里的


# ---- 缩略图：正文里放小图、链接到附属页上的高清图，解析前换成高清图 ----

LINKED_IMAGE = re.compile(r"(<a\b[^>]*>\s*)(<img\b[^>]*>)(?=\s*</a>)", re.I)
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif")
PAGE_SUFFIXES = (".xhtml", ".html", ".htm")
MAX_CAPTION_WORDS = 80  # 高清图页上除了图只有图注；字比这多的是正文页


def _attr(tag, name):
    m = re.search(rf"""\s{name}\s*=\s*(?:"([^"]*)"|'([^']*)')""", tag, re.I)
    return html.unescape(m.group(1) if m.group(1) is not None else m.group(2)) if m else None


class _FullSizeImages:
    """把「缩略图 + 指向高清图的链接」换成高清图。链接指向图片文件，或指向不在主阅读流里（linear="no"）、
    只有一张图和图注的页面才算；而且必须是同一张图：比例相同、尺寸更大。别的带链接的图不动。"""

    def __init__(self, z, auxiliary):
        self.z, self.auxiliary, self.sizes = z, auxiliary, {}
        self.members = {info.filename: info for info in z.infolist()}

    def _read(self, name):
        info = self.members.get(name)
        return self.z.read(info) if info is not None and info.file_size <= MAX_MEMBER else None

    def _resolve(self, page, ref):
        """page 里的相对地址 ref 指向的包内文件名；外部链接、页内跳转返回 None。"""
        uri = urlsplit(ref or "")
        if uri.scheme or uri.netloc or not uri.path:
            return None
        return posixpath.normpath(posixpath.join(posixpath.dirname(page), unquote(uri.path)))

    def _size(self, name):
        if name not in self.sizes:
            size = None
            if (data := self._read(name)) is not None:
                try:
                    pixmap = fitz.Pixmap(data)
                    size = pixmap.width, pixmap.height
                except (RuntimeError, ValueError):  # 认不出、坏掉的图
                    pass
            self.sizes[name] = size
        return self.sizes[name]

    def _target(self, page, href):
        """链接指向的高清图文件名，不是高清图链接时返回 None。"""
        name = self._resolve(page, href)
        if name is None or name not in self.members:
            return None
        if name.lower().endswith(IMAGE_SUFFIXES):
            return name
        if name not in self.auxiliary or not name.lower().endswith(PAGE_SUFFIXES) or (data := self._read(name)) is None:
            return None
        text = re.sub(r"(?is)<head\b.*?</head>", " ", data.decode("utf-8", errors="replace"))
        images = re.findall(r"<img\b[^>]*>", text, re.I)
        if len(images) != 1 or len(re.sub(r"<[^>]+>", " ", text).split()) > MAX_CAPTION_WORDS:
            return None
        return self._resolve(name, _attr(images[0], "src"))

    def replace(self, page, xhtml):
        """返回 (换好的正文, 换了几张)。"""
        count = 0

        def swap(m):
            nonlocal count
            small, full = self._resolve(page, _attr(m.group(2), "src")), self._target(page, _attr(m.group(1), "href"))
            if not small or not full or small == full or not (a := self._size(small)) or not (b := self._size(full)):
                return m.group(0)
            if b[0] <= a[0] or abs(a[0] * b[1] - a[1] * b[0]) > 0.03 * a[0] * b[1]:
                return m.group(0)
            count += 1
            src = html.escape(quote(posixpath.relpath(full, posixpath.dirname(page) or ".")))
            # 写死的显示尺寸是缩略图的：去掉
            img = re.sub(r"""\s(?:width|height|srcset|style)\s*=\s*(?:"[^"]*"|'[^']*')""", "", m.group(2), flags=re.I)
            return m.group(1) + re.sub(r"""(\ssrc\s*=\s*)(?:"[^"]*"|'[^']*')""", lambda s: f'{s.group(1)}"{src}"', img, flags=re.I)

        return LINKED_IMAGE.sub(swap, xhtml), count


def _auxiliary_pages(src):
    """不在主阅读流里的正文文件。包的结构读不出来时当作没有。"""
    try:
        return {name for name, linear in Book(src).spine_items if not linear}
    except (KeyError, ValueError, AttributeError, ET.ParseError):
        return set()


def normalized_copy(src, dst):
    """把 EPUB 里正文文件的代码清单改好（见 normalize_code_listings）、缩略图换成高清图（见 _FullSizeImages），写到 dst，
    返回 (改了代码清单的文件数, 换了几张图)。其它成员原样复制，mimetype 仍放第一个、不压缩；超过 MAX_MEMBER 的正文文件不改。
    一处都没改时不留 dst。"""
    changed = images = 0
    auxiliary = _auxiliary_pages(src)
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        full_size = _FullSizeImages(z, auxiliary)
        infos = sorted(z.infolist(), key=lambda i: i.filename != "mimetype")
        for info in infos:
            if info.is_dir():
                continue
            if info.filename == "mimetype":
                out.writestr("mimetype", z.read(info), compress_type=zipfile.ZIP_STORED)
                continue
            if info.filename.lower().endswith(PAGE_SUFFIXES) and info.file_size <= MAX_MEMBER:
                text = z.read(info).decode("utf-8", errors="replace")
                fixed = normalize_code_listings(text)
                changed += fixed != text
                swapped = 0
                if info.filename not in auxiliary:
                    fixed, swapped = full_size.replace(info.filename, fixed)
                    images += swapped
                if fixed != text:
                    out.writestr(info.filename, fixed.encode("utf-8"))
                    continue
            with z.open(info) as member, out.open(info.filename, "w") as target:
                shutil.copyfileobj(member, target, 1 << 20)
    if not changed and not images:
        Path(dst).unlink()
    return changed, images


CONTINUES = re.compile(r"(?![^\W\d_]\. )(?:[^\W\d_A-ZÀ-ÖØ-Þ]|[,.;:)]\s|[.]$)")  # 接着上文的后半句：小写字母或标点开头
CAPTION_LABEL = re.compile(r"^\W*[^\W\d_]+\s+[A-Z]?\d*(?:\.\d+)*\W+")  # 「**Figure 3.1**    」


def _words(text):
    return " ".join(re.findall(r"\w+", re.sub(r"<[^>]+>", "", text))).casefold()


def caption_text(block):
    """图注去掉编号后的文字（比对用）；不是带编号的图注时返回空。"""
    m = CAPTION_LABEL.match(block)
    return _words(block[m.end():]) if m and re.search(r"\d", m.group()) else ""


def repeats_caption(block, caption, before=False):
    """图片旁边单独成段的 alt 文字，和图注说的是同一句（「**Figure 3.1** Maintain Certificates」「Maintain Certificates」）。
    出版社的索引词会粘在后面（「Overview ScreenPackaging specification」），也算；后面隔着空格接下去的是正文，不算。
    before：alt 在图注前面，这时图注后面可能粘着正文（「**Figure 6.10** SUP Now, as shown …」）。"""
    if not caption or "\n" in block.strip() or block.startswith(("#", "!", "|", "<")):
        return False
    words = _words(block)
    glued = words.startswith(caption) and words[len(caption):len(caption) + 1] != " "
    return glued or bool(before and words and f"{caption} ".startswith(f"{words} "))


def clean_markdown(md):
    """去掉锚点和书内链接（脚注号变上标），脚注只留文字；图片的 alt 文字 MinerU 排成单独一段，没有信息的丢掉：
    单个词（「cover」）、「inline image」、和前后的图注重复的。"""
    md = ANCHOR.sub("", md)
    md = INTERNAL_LINK.sub(lambda m: f"<sup>{m.group(1)}</sup>" if re.fullmatch(r"\[?\d{1,3}\]?|\*", m.group(1))
                           else m.group(1), md)
    md = FOOTNOTE_SPAN.sub(r"\1", md)
    blocks, out = md.split("\n\n"), []
    for i, block in enumerate(blocks):
        prev = out[-1].strip() if out else ""
        if IMAGE_LINE.match(prev) and not block.startswith(("#", "!")) and (
                re.fullmatch(r"\S{1,40}|inline image", block.strip())
                or repeats_caption(block, caption_text(blocks[i + 1]) if i + 1 < len(blocks) else "", before=True)):
            continue
        if i > 1 and IMAGE_LINE.match(blocks[i - 2].strip()) and repeats_caption(block, caption_text(prev)):
            continue
        out.append(block)
    return "\n\n".join(out)


def join_inline_images(md):
    """句子中间的小图标，MinerU 排成单独一段，把一句话拆成两段（「Click on the icon」「图」「on the top toolbar.」）：接回一段，
    图留在句子里。只认前一段没说完（不以句末标点结尾）、后一段以小写字母或标点开头的；图和后一段之间可以隔着一行图标名。
    图是不是真的只有图标大小，导出时再看（parse.export_images）：大图照旧单独成段。"""
    def is_label(text):
        return 0 < len(text) <= 60 and not CONTINUES.match(text) and "\n" not in text and text[:1].isalpha() and text[-1] not in ".!?:;,"

    blocks, out, i = md.split("\n\n"), [], 0
    while i < len(blocks):
        prev = out[-1].rstrip() if out else ""
        if (IMAGE_LINE.match(blocks[i].strip()) and prev and prev[-1] not in ".!?:。！？："
                and not prev.startswith(("#", "!", "|", "<", "```"))):
            icons, j = [], i
            while j < len(blocks) and IMAGE_LINE.match(blocks[j].strip()):  # 也可能连着几个图标
                icons.append(blocks[j].strip())
                j += 1
                if j + 1 < len(blocks) and is_label(blocks[j].strip()) and (
                        CONTINUES.match(blocks[j + 1]) or IMAGE_LINE.match(blocks[j + 1].strip())):
                    j += 1
            rest = blocks[j].strip() if j < len(blocks) else ""
            if CONTINUES.match(rest):
                out[-1] = f"{prev} {' '.join(icons)}{'' if rest[0] in ',.;:)' else ' '}{rest}"
                i = j + 1
                continue
        out.append(blocks[i])
        i += 1
    return "\n\n".join(out)


def chapter_level(md):
    """章标题的层级：每个正文文件（<!-- page -->）第一个标题最常用的层级。没有标题时为 1。"""
    firsts = collections.Counter()
    for part in re.split(r"(?m)^<!-- page \d+ of \d+ -->$", md):
        if m := re.search(r"(?m)^(#{1,6}) \S", part):
            firsts[len(m.group(1))] += 1
    return firsts.most_common(1)[0][0] if firsts else 1


PAGE_MARKER = re.compile(r"(?m)^<!-- page (\d+) of (\d+) -->[ \t]*\r?\n?")


def filter_linear_pages(md, book):
    """过滤非线性页面和重复的原书目录；页标记不吻合时拒绝猜测映射。"""
    if all(linear and name not in book.toc_spine for name, linear in book.spine_items):
        return md
    markers = list(PAGE_MARKER.finditer(md))
    expected = len(book.spine_items)
    if (len(markers) != expected or (markers and md[:markers[0].start()].strip())
            or any(int(m.group(1)) != i + 1 or int(m.group(2)) != expected
                   for i, m in enumerate(markers))):
        raise ValueError(f"EPUB 的 OPF spine 有 {expected} 项，但 MinerU Markdown 的页标记不匹配；拒绝错误过滤")
    kept = []
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(md)
        name, linear = book.spine_items[i]
        if linear and name not in book.toc_spine:
            kept.append(md[marker.start():end])
    return "".join(kept)
