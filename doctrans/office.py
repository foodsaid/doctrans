"""Word（.docx）输入：读元数据、章标题、页面尺寸和页眉页脚文字（生成配置、排版用），整理 MinerU 解析 Word 得到的 Markdown。

正文解析交给 MinerU（flash 档：直接读 OOXML，不用模型，同样只在本机跑），流程和 EPUB 相同：整份解析、标题按原有层级。
这里只用标准库读包里的几个 XML。DOCX 是使用者给的不可信文件：只读固定的几个成员，每个限制大小，
XML 用标准库解析（不加载外部实体、不联网）。
"""
import collections
import posixpath
import re
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from . import metafile

MAX_MEMBER = 32 * 1024 * 1024  # 单个 XML 最多读这么多字节（document.xml 比 EPUB 的单个正文文件大得多）
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {
    "w": W,
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dc": "http://purl.org/dc/elements/1.1/",
}
TWIPS_PER_PT = 20


def is_docx(path):
    return Path(path).suffix.lower() == ".docx"


def unsupported(path, suffixes):
    """不支持的输入格式返回说明，支持时返回 None。"""
    suffix = Path(path).suffix.lower()
    if suffix in suffixes:
        return None
    return f"{Path(path).name}：不支持 {suffix or '无扩展名的文件'}，只支持 {' '.join(suffixes)}"


def _text(element):
    """段落的纯文字（所有 w:t 连起来）。"""
    return "".join(t.text or "" for t in element.iter(f"{{{W}}}t")).strip()


class Document:
    """DOCX 包：标题、语言、章标题（一级标题样式的段落）、页面尺寸（pt）、页眉页脚里的文字。"""

    def __init__(self, path):
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as z:
            names = set(z.namelist())
        if "word/document.xml" not in names:
            raise ValueError(f"{self.path.name} 不是有效的 Word 文档：找不到 word/document.xml")
        core = self._xml("docProps/core.xml") if "docProps/core.xml" in names else None
        text = lambda tag: (core.findtext(f"dc:{tag}", "", NS) if core is not None else "").strip()
        self.title, self.language = text("title"), text("language")
        body = self._xml("word/document.xml")
        top = self._heading1_styles(self._xml("word/styles.xml") if "word/styles.xml" in names else None)
        self.headings = [t for p in body.iter(f"{{{W}}}p")
                         if (style := p.find("w:pPr/w:pStyle", NS)) is not None
                         and style.get(f"{{{W}}}val") in top and (t := _text(p))]
        self.page_size = self._page_size(body)
        self.furniture = {t for name in sorted(names) if re.fullmatch(r"word/(?:header|footer)\d*\.xml", name)
                          for p in self._xml(name).iter(f"{{{W}}}p") if (t := _text(p))}
        self._body = body

    def _read(self, name):
        """每次读都重新打开（不长时间占着文件：Windows 上占着的文件删不掉）。"""
        with zipfile.ZipFile(self.path) as z:
            info = z.getinfo(name)
            if info.file_size > MAX_MEMBER:
                raise ValueError(f"Word 文档成员 {name} 太大（{info.file_size} 字节）")
            return z.read(info)

    def _xml(self, name):
        return ET.fromstring(self._read(name))

    @staticmethod
    def _heading1_styles(styles):
        """一级标题的样式 ID。Word 内置样式的内部名不随界面语言变（德文界面也是「heading 1」），
        自定义样式看大纲级别 0。"""
        found = {"Heading1"}
        if styles is None:
            return found
        for style in styles.iterfind("w:style", NS):
            name = style.find("w:name", NS)
            level = style.find("w:pPr/w:outlineLvl", NS)
            if ((name is not None and name.get(f"{{{W}}}val", "").lower() == "heading 1")
                    or (level is not None and level.get(f"{{{W}}}val") == "0")):
                found.add(style.get(f"{{{W}}}styleId"))
        return found

    @staticmethod
    def _page_size(body):
        """正文最后一节的页面尺寸（pt）。没写时返回 None（用默认开本）。"""
        size = None
        for sz in body.iter(f"{{{W}}}pgSz"):
            try:
                w, h = int(sz.get(f"{{{W}}}w")), int(sz.get(f"{{{W}}}h"))
            except (TypeError, ValueError):
                continue
            if 144 * TWIPS_PER_PT <= w <= 2000 * TWIPS_PER_PT and 144 * TWIPS_PER_PT <= h <= 2000 * TWIPS_PER_PT:
                size = (round(w / TWIPS_PER_PT), round(h / TWIPS_PER_PT))
        return size

    def sample_text(self, limit=200_000):
        """正文的纯文字，用于猜语言。"""
        return " ".join(_text(p) for p in self._body.iter(f"{{{W}}}p"))[:limit]


# ---- 矢量图换成 PNG（MinerU 解析前） ----

METAFILE = re.compile(r"word/media/[^/]+\.(?:wmf|emf)", re.I)
RELS = re.compile(r"(?:.*/)?_rels/[^/]+\.rels")
TARGET = re.compile(r'(\bTarget=")([^"]+)(")')
PNG_DEFAULT = '<Default Extension="png" ContentType="image/png"/>'


def rasterize_metafiles(src, dst):
    """把 Word 包里的 WMF/EMF 图换成 PNG，写到 dst（MinerU 解不开这类图，见 metafile.py）。
    关系文件里的引用跟着改，[Content_Types].xml 补上 PNG 类型，其它成员原样复制。
    返回 (换掉的张数, 换不了的张数)；一张都没换时不写 dst。"""
    with zipfile.ZipFile(src) as z:
        infos = z.infolist()
        taken = {i.filename for i in infos}
        renamed, pngs, failed = {}, {}, 0
        for info in infos:
            if not METAFILE.fullmatch(info.filename):
                continue
            png = metafile.to_png(z.read(info), Path(info.filename).suffix) if info.file_size <= MAX_MEMBER else None
            if png is None:
                failed += 1
                continue
            stem = info.filename.rsplit(".", 1)[0]
            new = next(n for n in (f"{stem}.png", *(f"{stem}_{k}.png" for k in range(1, len(taken) + 2)))
                       if n not in taken)
            taken.add(new)
            renamed[info.filename], pngs[new] = new, png
        if not renamed:
            return 0, failed
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
            for info in infos:
                name = info.filename
                if name in renamed:
                    out.writestr(renamed[name], pngs[renamed[name]])
                elif RELS.fullmatch(name) and info.file_size <= MAX_MEMBER:
                    out.writestr(info, _retarget(name, z.read(info).decode("utf-8"), renamed))
                elif name == "[Content_Types].xml" and info.file_size <= MAX_MEMBER:
                    out.writestr(info, _content_types(z.read(info).decode("utf-8"), renamed))
                else:
                    with z.open(info) as f, out.open(info, "w") as g:
                        shutil.copyfileobj(f, g)
    return len(renamed), failed


def _retarget(rels_name, text, renamed):
    """关系文件里指向换掉的图的 Target 改成新文件名（相对路径以关系文件所属部件的目录为基准）。"""
    base = posixpath.dirname(posixpath.dirname(rels_name))  # word/_rels/x.rels → word

    def swap(m):
        target = m.group(2)
        if "://" in target:
            return m.group(0)
        part = target[1:] if target.startswith("/") else posixpath.normpath(posixpath.join(base, target))
        if part not in renamed:
            return m.group(0)
        head = target.rsplit("/", 1)[0] + "/" if "/" in target else ""
        return m.group(1) + head + posixpath.basename(renamed[part]) + m.group(3)
    return TARGET.sub(swap, text)


def _content_types(text, renamed):
    """补上 PNG 的默认类型；指名换掉的图的 Override 去掉（新文件按扩展名取类型）。"""
    for old in renamed:
        text = re.sub(rf'<Override\b[^>]*PartName="/{re.escape(old)}"[^>]*/>', "", text, flags=re.I)
    if not re.search(r'<Default\b[^>]*Extension="png"', text, re.I):
        text = re.sub(r"<Types\b([^>]*?)(/?)>",
                      lambda m: f"<Types{m.group(1)}>{PNG_DEFAULT}" + ("</Types>" if m.group(2) else ""), text, count=1)
    return text


# ---- MinerU 解析 Word 的 Markdown → 和 PDF 流程同样的 Markdown ----

BOLD_HEADING = re.compile(r"(?m)^(#{1,6}) +\*\*(.+?)\*\*[ \t]*$")       # 「## **1 Einleitung**」
# MinerU 4.4 给 Word 里的每张图后面附一段折叠的替代文字；图已经排进成品，这段多余，原样留下会露出 HTML 标签
IMAGE_ALT = re.compile(r"\n*<details>\s*<summary>image content</summary>.*?</details>[ \t]*", re.S)
BOLD_CAPTION = re.compile(r"(?m)^\*\*([^\W\d_]+\.? (?:\d+|[A-Z])[.-]\d+\b[^\n*]{0,150})\*\*[ \t]*$")  # 整段加粗的图注


def clean_markdown(md, document):
    """去掉标题和图注外面的整段加粗、图片后面附的替代文字；页眉页脚里的文字（MinerU 追加在正文末尾）丢掉。"""
    md = IMAGE_ALT.sub("", md)
    md = BOLD_HEADING.sub(r"\1 \2", md)
    md = BOLD_CAPTION.sub(r"\1", md)
    furniture = {" ".join(t.split()) for t in document.furniture}
    blocks = [b for b in md.split("\n\n") if " ".join(b.split()) not in furniture]
    return "\n\n".join(blocks)


def chapter_level(md):
    """章标题的层级：至少出现两次的最高一级标题（文档标题样式通常只出现一次，比章高一级）。没有时为 1。"""
    levels = collections.Counter(len(m.group(1)) for m in re.finditer(r"(?m)^(#{1,6}) \S", md))
    repeated = [level for level, n in levels.items() if n >= 2]
    return min(repeated or levels or [1])
