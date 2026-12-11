"""PDF 版面里每页都在同一位置重复的文字（侧边导航栏、页眉里的书名等），不是正文。

MinerU 对这类文字的切法每页不一样：同一个导航栏，这页是「## 5.」，那页是「5. Market Research」，
再一页是「Market Research」。只看文字分不清，所以用 PyMuPDF 看位置：同一段文字落在同一位置的页数够多，
就是版面元素。把这些元素按阅读顺序连成一串，Markdown 里的块是这串里连续的一段，就当版面元素丢掉。
标题块（和整块加粗的块）例外：它的文字在别处（不在固定位置）也出现过，就是真标题（如导航栏里也列着的章名、
封面上和页眉同名的书名）。
"""
import collections
import re

from .inspect_pdf import contents_page
from .structure import title_key

GRID = 4  # pt：位置按这个格子取整，抵消排版的细小抖动


def _lines(page):
    """[(文字, x, y, 行框, 所在文字块的序号)]"""
    out = []
    for n, block in enumerate(page.get_text("dict")["blocks"]):
        for line in block.get("lines", []):
            text = " ".join("".join(span["text"] for span in line["spans"]).split())
            if text:
                x, y = line["bbox"][0], line["bbox"][1]
                out.append((text, round(x / GRID), round(y / GRID), line["bbox"], n))
    return out


def furniture(doc, page_indices, share=0.4, min_pages=5):
    """返回判断函数 is_furniture(块)；页数太少或没有重复元素时返回 None。page_indices 从 0 起。"""
    pages = [doc[i] for i in sorted(page_indices) if 0 <= i < doc.page_count]
    if len(pages) < min_pages:
        return None
    per_page = [_lines(page) for page in pages]
    counts = collections.Counter(key for lines in per_page for key in {(t, x, y) for t, x, y, *_ in lines})
    need = max(min_pages, len(pages) * share)
    fixed = {key for key, n in counts.items() if n >= need}
    if not fixed:
        return None
    stream = " " + " ".join(title_key(t) for t, x, y in sorted(fixed, key=lambda k: (k[2], k[1]))) + " "
    # 不在固定位置的文字：单行、同一高度上的几行连起来（编号和标题常是分开的两行）、同一文字块的几行连起来（折行的标题）
    # 印刷目录页上的章名不算「别处」：它和导航栏一样只是列表
    toc = contents_page(doc)
    elsewhere = set()
    for page, lines in zip(pages, per_page):
        if toc and page.number == toc[0]:
            continue
        rows, blocks = collections.defaultdict(list), collections.defaultdict(list)
        for t, x, y, bbox, n in lines:
            if (t, x, y) not in fixed:
                elsewhere.add(title_key(t))
                rows[round((bbox[1] + bbox[3]) / 2 / GRID)].append((bbox[0], t))
                blocks[n].append(t)
        elsewhere.update(title_key(" ".join(t for _, t in sorted(row))) for row in rows.values())
        elsewhere.update(title_key(" ".join(texts)) for texts in blocks.values())
    elsewhere = {k for k in elsewhere if k and not k.isdigit()}

    def is_furniture(block):
        if len(block) > 300 or block.startswith(("![", "<", "```", "|")):
            return False
        key = title_key(" ".join(re.sub(r"^\s*(?:#+|[-*•])\s*", "", line) for line in block.splitlines()))
        if not key or f" {key} " not in stream:
            return False
        heading = block.startswith("#") or re.fullmatch(r"\*\*[^*\n]+\*\*", block)  # 整块加粗的也当标题看
        return not (heading and key in elsewhere)

    return is_furniture

