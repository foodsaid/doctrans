"""EPUB 输入：读元数据和目录（生成配置用），整理 MinerU 解析 EPUB 得到的 Markdown。

正文解析交给 MinerU（4.3 起自带 EPUB 解析，flash 档，不用模型，同样只在本机跑）。这里只用标准库读包里的
OPF 和目录文件。EPUB 是使用者给的不可信文件：只读声明过的几个成员，每个限制大小，XML 用标准库解析
（不加载外部实体、不联网）。
"""
import collections
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

SUFFIXES = (".pdf", ".epub")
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
        self.manifest = {item.get("id"): item for item in opf.iterfind("opf:manifest/opf:item", NS)}
        self.spine = [self._href(self.manifest[ref.get("idref")]) for ref in opf.iterfind("opf:spine/opf:itemref", NS)
                      if ref.get("idref") in self.manifest]
        self.toc = self._nav() or self._ncx(opf)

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


def clean_markdown(md):
    """去掉锚点和书内链接（脚注号变上标），脚注只留文字；图片后单个词的说明（alt 文字如「cover」）丢掉。"""
    md = ANCHOR.sub("", md)
    md = INTERNAL_LINK.sub(lambda m: f"<sup>{m.group(1)}</sup>" if re.fullmatch(r"\[?\d{1,3}\]?|\*", m.group(1))
                           else m.group(1), md)
    md = FOOTNOTE_SPAN.sub(r"\1", md)
    blocks, out = md.split("\n\n"), []
    for block in blocks:
        prev = out[-1].strip() if out else ""
        if IMAGE_LINE.match(prev) and re.fullmatch(r"\S{1,40}", block.strip()) and not block.startswith(("#", "!")):
            continue
        out.append(block)
    return "\n\n".join(out)


def chapter_level(md):
    """章标题的层级：每个正文文件（<!-- page -->）第一个标题最常用的层级。没有标题时为 1。"""
    firsts = collections.Counter()
    for part in re.split(r"(?m)^<!-- page \d+ of \d+ -->$", md):
        if m := re.search(r"(?m)^(#{1,6}) \S", part):
            firsts[len(m.group(1))] += 1
    return firsts.most_common(1)[0][0] if firsts else 1
