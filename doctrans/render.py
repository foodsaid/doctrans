"""Markdown → HTML → PDF（WeasyPrint）。生成带页码的目录和书签（章/节/小节三级）。

排版的输入（原文和模型译文）不可信：原文可能夹带 HTML，模型可能被原文里的指令诱导输出标签。所以
- Markdown 转出的 HTML 按白名单过一遍：只留流水线自己会生成的标签和属性，其余标签作为文字显示；
- 排版引擎只能读取输出目录下的图片和声明的字体文件，不联网、不读其它本地文件、不嵌入附件。
"""
import html
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from string import Template
from urllib.parse import unquote, urlsplit

import markdown

from .mathtext import CODE, inline_math
from .pango import homebrew_libraries

with homebrew_libraries():  # macOS：Homebrew 的 Pango 不在默认查找路径里
    from weasyprint import HTML
    from weasyprint.urls import URLFetcher

CSS = Template((Path(__file__).parent / "book.css").read_text(encoding="utf-8"))

# WSL 里看不到 Windows 字体（不在 fontconfig 中），要按文件路径声明；其它平台靠字体族名回退
FONT_CANDIDATES = [
    ("/mnt/c/Windows/Fonts/msyh.ttc", "/mnt/c/Windows/Fonts/msyhbd.ttc"),
    ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
]


def font_files(regular, bold):
    if not regular:
        regular, bold = next(((r, b) for r, b in FONT_CANDIDATES if Path(r).exists()), ("", ""))
    return [Path(f) for f in (regular, bold) if f]


def system_cjk_family(run=subprocess.run, which=shutil.which):
    """没按文件声明字体时，book.css 里的中文字体族名哪个能被 fontconfig 找到（macOS 的苹方、冬青黑体，Linux 的 Noto）。"""
    body = re.search(r"body \{ font-family: ([^;]+);", CSS.template).group(1)
    families = [f.strip().strip('"') for f in body.split(",")][1:-1]  # 去掉 DocFont 和 sans-serif
    if not which("fc-match"):
        return None
    for family in families:
        try:
            out = run(["fc-match", "-f", "%{family}", family], capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        if family in [f.strip() for f in out.split(",")]:
            return family
    return None


def font_faces(regular, bold):
    files = font_files(regular, bold)
    faces = []
    for k, f in enumerate(files):
        weight = " font-weight: bold;" if k else ""
        faces.append(f"@font-face {{ font-family: DocFont;{weight} src: url({f.resolve().as_uri()}); }}")
    return "\n".join(faces)


# ---- HTML 白名单 ----

ALLOWED = {  # 标签: 允许的属性
    **{t: set() for t in ("p", "ul", "li", "strong", "em", "b", "i", "u", "s", "del", "ins", "sub", "sup",
                          "blockquote", "hr", "br", "pre", "thead", "tbody", "tfoot", "tr", "caption", "dl", "dt",
                          "dd", "span", "small", "mark", "abbr", "kbd", "var", "samp", "colgroup", "col")},
    **{f"h{n}": {"id"} for n in range(1, 7)},
    "ol": {"start"},
    "code": {"class"},
    "span": {"class"},
    "div": {"class"},
    "table": set(),
    "th": {"colspan", "rowspan", "align", "style"},
    "td": {"colspan", "rowspan", "align", "style"},
    "img": {"src", "alt", "style"},
    "a": {"href", "id"},
}
VOID = {"br", "hr", "img", "col"}
DIV_CLASSES = {"cover", "fig", "de", "front"}
CELL_STYLE = re.compile(r"text-align:\s*(left|right|center);?")  # Markdown 表格的对齐
IMG_STYLE = re.compile(r"width:\d+(?:\.\d+)?pt")                   # 图片按原书尺寸
IMG_SRC = re.compile(r"images/[\w.-]+")                            # 只有流水线导出的图片
SAFE_HREF = re.compile(r"(#|https?://|mailto:)", re.I)             # 链接只做跳转，不会被排版引擎读取
CLASS = re.compile(r"[\w -]+")


def allowed_value(tag, name, value):
    if name in ("id", "alt", "align"):
        return True
    if name in ("colspan", "rowspan", "start"):
        return value.isdigit()
    if name == "class" and tag == "span":
        return value == "over"  # 公式的上横线（见 mathtext）
    if name == "class":
        return (value in DIV_CLASSES) if tag == "div" else bool(CLASS.fullmatch(value))
    if name == "style":
        return bool((IMG_STYLE if tag == "img" else CELL_STYLE).fullmatch(value.strip()))
    if name == "src":
        return bool(IMG_SRC.fullmatch(value)) and ".." not in value
    if name == "href":
        return bool(SAFE_HREF.match(value.strip()))
    return False


class Sanitizer(HTMLParser):
    """白名单内的标签按规范重写（只留允许的属性），其余标签原样作为文字显示，注释丢弃。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []

    def tag(self, tag, attrs, raw):
        if tag not in ALLOWED or (tag == "img" and not any(k == "src" and allowed_value(tag, k, v or "")
                                                          for k, v in attrs)):
            self.out.append(html.escape(raw))
            return
        kept = "".join(f' {k}="{html.escape(v or "", quote=True)}"' for k, v in attrs
                       if k in ALLOWED[tag] and allowed_value(tag, k, v or ""))
        self.out.append(f"<{tag}{kept}>")

    def handle_starttag(self, tag, attrs):
        self.tag(tag, attrs, self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self.tag(tag, attrs, self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag in ALLOWED and tag not in VOID:
            self.out.append(f"</{tag}>")
        elif tag not in ALLOWED:
            self.out.append(html.escape(f"</{tag}>"))

    def handle_data(self, data):
        self.out.append(html.escape(data, quote=False))

    def handle_decl(self, decl):
        self.out.append(html.escape(f"<!{decl}>"))

    def unknown_decl(self, data):
        self.out.append(html.escape(f"<![{data}]>"))

    def handle_pi(self, data):
        self.out.append(html.escape(f"<?{data}>"))


def sanitize(fragment):
    s = Sanitizer()
    s.feed(fragment)
    s.close()
    return "".join(s.out)


# ---- 排版引擎只能读的文件 ----

class LocalOnlyFetcher(URLFetcher):
    """只允许 data: 和指定目录/文件下的 file:。其余（http、https、ftp、目录外的本地文件）一律拒绝。"""

    def __init__(self, folders, files):
        super().__init__(allowed_protocols={"file", "data"}, allow_redirects=False)
        self.folders = [Path(f).resolve() for f in folders]
        self.files = {Path(f).resolve() for f in files}

    def fetch(self, url, headers=None):
        parts = urlsplit(url)
        if parts.scheme.lower() == "file":
            if parts.netloc not in ("", "localhost"):
                raise ValueError(f"排版不读取网络路径: {url}")
            path = Path(unquote(parts.path.lstrip("/") if re.match(r"/[A-Za-z]:", parts.path) else parts.path))
            real = path.resolve()
            if real not in self.files and not any(real.is_relative_to(d) for d in self.folders):
                raise ValueError(f"排版不读取输出目录以外的文件: {url}")
        elif parts.scheme.lower() != "data":
            raise ValueError(f"排版不联网: {url}")
        return super().fetch(url, headers)


def _plain_text(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def build_toc(body, toc_headings=None):
    """生成 PDF 目录；可选地只保留指定标题，页码由 WeasyPrint 的 target-counter 填。"""
    allowed = {_plain_text(to_html(heading)) for heading in toc_headings} if toc_headings is not None else None
    items = []
    for level, hid, text in re.findall(r'<h([12]) id="([^"]+)">(.*?)</h\1>', body):
        plain = _plain_text(text)
        if plain and (allowed is None or plain in allowed):
            items.append(f'<div class="l{level}"><a href="#{hid}">{plain}</a></div>')
    return f'<nav class="toc"><h1>目录</h1>{"".join(items)}</nav>' if items else ""


LEADER = re.compile(r"\.{4,}|…{2,}|·{4,}")                          # 价目表、目录里的点线
NOT_PLAIN = re.compile(r"\s*(?:[|<#>*+-]|\d+[.)]\s)")                 # 表格、HTML、标题、引用、列表


def keep_leader_lines(block):
    """一行一项、带点线的清单（原书排成等宽表格）：保留换行，缩进换成一个全角空格。普通段落不动。"""
    lines = block.split("\n")
    if len(lines) < 3 or sum(bool(LEADER.search(line)) for line in lines) * 2 < len(lines) \
            or any(NOT_PLAIN.match(line) for line in lines):
        return block
    return "<br>\n".join(("\u3000" if line[:1].isspace() else "") + line.strip() for line in lines)


def unescape_outside_code(text):
    """代码以外：点线清单保留换行；MinerU 给价格加的转义 \\$ 还原成 $（行内公式已先换掉）。"""
    parts = CODE.split(text)
    for k in range(0, len(parts), 2):
        blocks = parts[k].split("\n\n")
        parts[k] = "\n\n".join(keep_leader_lines(b) for b in blocks).replace("\\$", "$")
    return "".join(parts)


TABLE_LINK = re.compile(r"\[([^\[\]\n]+)\]\(([^()\s]+(?:\([^()\s]*\))?)\)")


# 句子里的小图标：不是独占一段的图，也不是带宽度的插图、封面
ICON = re.compile(r'(?<!<p>)(?<!">)<img (?![^>]*style=)([^>]*)>|<p><img (?![^>]*style=)([^>]*)>(?!</p>)')


def to_html(text):
    text = re.sub(r"\\\\(?=[_*])", "", text)  # MinerU 偶尔在表格里输出双重转义（\\\\_）
    text = inline_math(text)  # 行内公式 $F_x$ → F<sub>x</sub>（行间公式在 PDF 里已换成原书截图）
    text = unescape_outside_code(text)
    # HTML 表格里的 Markdown 链接不会被解析：转成 <a>，地址照样过白名单
    link = lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>'
    text = re.sub(r"<table\b.*?</table>", lambda t: TABLE_LINK.sub(link, t.group()), text, flags=re.S)
    md = markdown.Markdown(extensions=["tables", "md_in_html", "toc", "fenced_code"])
    md.parser.blockprocessors["olist"].LAZY_OL = False  # 步骤被截图隔开时接着原来的编号（<ol start="2">），不从 1 重数
    for name, tag in (("olist", "ol"), ("ulist", "ul")):  # 编号步骤紧跟在圆点列表后面时另起列表，不并成圆点
        md.parser.blockprocessors[name].SIBLING_TAGS = [tag]
    html_text = sanitize(md.convert(text))
    # 排版引擎不看 start 属性，用计数器写明（值只会是数字，白名单已过滤）
    html_text = re.sub(r'<ol start="(\d+)">', lambda m: f'<ol start="{int(m.group(1))}" style="counter-reset: list-item {int(m.group(1)) - 1}">', html_text)
    html_text = ICON.sub(lambda m: f'{"<p>" if m.group(2) else ""}<img class="icon" {m.group(1) or m.group(2)}>', html_text)
    return re.sub(r"<p>((?:图|表) \d+(?:\.\d+)+\s*(?:[：:]|[–—](?!\s*\d)|</p>))", r'<p class="cap">\1', html_text)


def render(front_md, body_md, out_path, title, page_size, fonts, toc_headings=None, is_epub=False):
    """front_md：第一章之前的内容（封面、版权页、前言），排在生成的目录前面。写出 .html 和 .pdf。"""
    css = CSS.substitute(font_faces=font_faces(*fonts), page_width=f"{page_size[0]:.0f}", page_height=f"{page_size[1]:.0f}")
    front, body = to_html(front_md), to_html(body_md)
    body_class = ' class="epub"' if is_epub else ""
    html_doc = (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
                f'<style>{css}</style></head><body{body_class}>{front}{build_toc(body, toc_headings)}{body}</body></html>')
    out_path.with_suffix(".html").write_text(html_doc, encoding="utf-8")
    fetcher = LocalOnlyFetcher(folders=[out_path.parent / "images"], files=font_files(*fonts))
    HTML(string=html_doc, base_url=str(out_path.parent), url_fetcher=fetcher).write_pdf(out_path.with_suffix(".pdf"))
