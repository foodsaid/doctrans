"""按字号定标题层级（headings = "fonts"）：PDF 既没有书签、标题也不带编号、又没有印刷目录时用。

正文字号取全书字数最多的那个字号；比它明显大的短行是标题，字号从大到小依次是第 1、2、3 级。
得出的 [(层级, 标题, 页)] 和书签同格式，交给 structure.OutlineNormalizer 和 MinerU 的标题块逐条比对，
所以只会给 MinerU 认成标题（或较短）的块定级，不会把正文改成标题。

去掉的：各页重复出现的同一行（页眉、页脚）、只出现一次的字号（封面上的书名、大号引文）、
纯数字和太长的行（大号页码、图里的说明文字）。
"""
import collections
import re

LARGER = 1.12      # 比正文大这么多倍才算标题字号
MAX_LEVELS = 3
MAX_CHARS = 120
REPEATED = 0.3     # 同一行出现在这么多页以上：页眉页脚
TITLE_PAGE_CHARS = 200


def _size(span):
    return round(span["size"] * 2) / 2  # 取到 0.5pt，抵消排版的细小差别


def _lines(page):
    """[(文字, 字号, 上沿, 下沿)]：相邻、同字号的行合并（折行的标题），字号取行里字数最多的 span。
    同一文字块里的直接合并；分在两个文字块里的（网页另存的 PDF 常这样），两行之间的空隙不到一个字号才合并。"""
    out = []
    for block in page.get_text("dict")["blocks"]:
        first = True
        for line in block.get("lines", []):
            sizes = collections.Counter()
            for span in line["spans"]:
                sizes[_size(span)] += len(span["text"].strip())
            text = " ".join("".join(span["text"] for span in line["spans"]).split())
            if not text or not sizes:
                continue
            size, (_, top, _, bottom) = sizes.most_common(1)[0][0], line["bbox"]
            prev = out[-1] if out else None
            if prev and prev[1] == size and (not first or top - prev[3] < size):
                out[-1] = (f"{prev[0]} {text}", size, prev[2], bottom)
            else:
                out.append((text, size, top, bottom))
            first = False
    return out


def body_size(doc, page_indices):
    chars = collections.Counter()
    for i in page_indices:
        for text, size, _, _ in _lines(doc[i]):
            chars[size] += len(text)
    return chars.most_common(1)[0][0] if chars else None


def outline(doc, page_indices):
    """[(层级, 标题, 页码（从 1 起）)]；认不出标题字号时返回 []。"""
    page_indices = list(page_indices)
    body = body_size(doc, page_indices)
    if not body:
        return []
    found = []
    for n, i in enumerate(page_indices):
        lines = _lines(doc[i])
        if n == 0 and sum(len(t) for t, size, _, _ in lines if size == body) < TITLE_PAGE_CHARS:
            continue  # 第一页几乎没有正文：封面或扉页，上面的大字是书名、作者、日期
        for text, size, _, _ in lines:
            if size >= body * LARGER and len(text) <= MAX_CHARS and re.search(r"[^\W\d_]{2}", text):
                found.append((size, text, i + 1))
    pages_with = collections.Counter()
    for text in {(text, page) for _, text, page in found}:
        pages_with[text[0]] += 1
    repeated = {t for t, n in pages_with.items() if n >= max(3, len(page_indices) * REPEATED)}
    found = [(s, t, p) for s, t, p in found if t not in repeated]
    counts = collections.Counter(s for s, _, _ in found)
    sizes = sorted((s for s, n in counts.items() if n >= 2), reverse=True)[:MAX_LEVELS]
    level = {s: k + 1 for k, s in enumerate(sizes)}
    merged = merge_labels([(level[s], t, p) for s, t, p in found if s in level and not DATE.match(t)])
    rank = {lv: k + 1 for k, lv in enumerate(sorted({lv for lv, _, _ in merged}))}  # 标签并掉后层级重新连续
    return [(rank[lv], t, p) for lv, t, p in merged]


MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE = re.compile(rf"^(?:(?:{MONTHS})\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\.?\s+(?:{MONTHS})\s+\d{{4}}|\d{{4}}-\d{{2}}-\d{{2}})$", re.I)
LABEL = re.compile(r"^[^\W\d_]+\s+(?:\d+|[IVXLC]+|[A-Z])\.?$")


def merge_labels(entries):
    """「Chapter 1」「Part II」这类标签和同一页紧跟的标题常排成两行、字号不同：合成一条章标题，层级取高的。"""
    out = []
    for entry in entries:
        if out and LABEL.match(out[-1][1]) and out[-1][2] == entry[2] and not LABEL.match(entry[1]):
            label = out.pop()
            entry = (min(label[0], entry[0]), f"{label[1].rstrip('.')} {entry[1]}", entry[2])
        out.append(entry)
    return out


def mostly_numbered(entries):
    """大纲里一半以上的标题带编号（「3.1 …」「2 …」）：按编号定级就够了。"""
    numbered = sum(bool(re.match(r"^\s*(?:\d+|[A-Z])(?:\.\d+)*\.?\s+\S", t)) for _, t, _ in entries)
    return bool(entries) and numbered * 2 >= len(entries)
