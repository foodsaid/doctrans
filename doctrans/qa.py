"""质检报告 qa/report.md：疑似漏译段、术语遵守情况、页数和书签层级，并渲染抽样页供目视检查。"""
import collections
import re

import pymupdf as fitz

from .mathtext import INLINE
from .translate import load_glossary, term_pattern

CJK = re.compile(r"[一-鿿]")
LATIN = re.compile(r"[A-Za-zÀ-ÿ]")
HTML_TAG = re.compile(r"<[^>\n]+>")  # 标签和属性（class="…" 之类）不是正文
NOT_PROSE = re.compile(r"\]\([^)]*\)|https?://\S+|`[^`]*`|```.*?```|「[^」]*」|&lt;.*?&gt;|[A-Za-z]:\\\S+|\S+\.(?:exe|xml|ini|dll)\b",
                       re.S)


INDEX_LINE = re.compile(r"(?:[,，]\s*\d{1,4}(?:[-–]\d{1,4})?)+[.,，。]?$|^\d{1,4}(?:[-–]\d{1,4})?[.,]?$|\(see [^)]+\)$")
PAGE_REF = re.compile(r"[,，]\s*\d{1,4}\b")
CATALOGUE = re.compile(r"\b\d{1,2}s\.\s*(?:\d{1,2}d\.\s*)?net\b|£\d|\b(?:Cr|Fcap|Demy|Pott)\.?\s+\d+(?:vo|mo|00)\b"
                       r"|\bUniv\. Press\b|\bPress, \d{4}\b|\bLtd\.|\b[A-Z][a-z]+(?:-[a-z]+)? Edition\.")
MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
# 技术报告的参考文献：「[1] 作者 (2019) 题名」「[2] 题名 … April 2014.」；年份写成引用的样子，正文里的「In 2019」不算
NUMBERED_REFERENCE = re.compile(rf"^\[\d{{1,3}}\]\s.*(?:\((?:1[89]|20)\d{{2}}[a-z]?\)|\b{MONTH} (?:1[89]|20)\d{{2}}\b)", re.S)
# 论文集的参考文献：「1. Soldatos, J., Lazaro, O.: 题名 … (2019)」。要有「姓, 名缩写.」或 DOI、arXiv，还要有年份；光有编号和年份的正文步骤不算
AUTHOR_YEAR_REFERENCE = re.compile(r"^\d{1,3}\.\s(?=.*\b(?:1[89]|20)\d{2}[a-z]?\b)"
                                   r"(?=[^\W\d_][^\n:]{0,60}?, (?:[A-Z]\.[ -]?)+[,:;( ]|.*(?:doi\.org/|arXiv))", re.S)
CITATION = re.compile(r"^[^:\n]{5,100}\s?[:：]\s?(?:[A-Z]\.\s?)+(?:de |van |von )?[A-Z][a-z]+")  # 「书名: E. B. Wilson …」


def reference_matter(block):
    """书后索引（词条加页码）、参考书目和出版社广告目录（出版社、开本、价格、版次）、大写书名的罗列：
    保留原文是常规做法，质检单独列出，不算疑似漏译。"""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", block)  # EPUB 索引的页码是链接
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    if len(lines) >= 3 and sum(bool(INDEX_LINE.search(line)) for line in lines) >= len(lines) * 0.6:
        return True
    if (len(lines) == 1 and len(text) < 150 and re.search(r"[,，]\s*\d{1,3}[.。]?$", text)
            and not re.search(r"[.!?;][\"”’]?\s", text)):  # 页码最多三位（不是年份），行内没有整句
        return True  # 单独一条索引：「Lowness of structure connected with variability, 149.」
    refs = len(PAGE_REF.findall(text))
    if refs >= 4 and refs * 6 >= len(text.split()):
        return True  # 几十条索引排成了一段
    if (NUMBERED_REFERENCE.match(block) or AUTHOR_YEAR_REFERENCE.match(block)) and len(block) < 600:
        return True
    if CATALOGUE.search(text) and len(text) < 600 or (len(text) < 300 and CITATION.match(text)):
        return True
    letters = LATIN.findall(text)
    return len(letters) >= 40 and sum(c.isupper() for c in letters) >= len(letters) * 0.8


# 原书语言里最常见的虚词：一段保留原文、几乎没有这些词的，是另一种语言的引文（拉丁文、法文诗句等）
FUNCTION_WORDS = {
    "english": {"the", "and", "of", "to", "a", "in", "is", "was", "that", "it", "he", "she", "with", "for", "as", "his",
                "her", "were", "be", "by", "on", "not", "at", "this", "had", "but", "from", "or", "which", "did", "when",
                "only", "they", "we", "you", "i", "my", "are", "have", "all", "so", "no", "there", "their"},
    "german": {"der", "die", "das", "und", "ist", "nicht", "ein", "eine", "zu", "den", "von", "mit", "sich", "des",
               "auf", "für", "im", "dem", "er", "sie", "es", "ich", "war", "aus", "als", "auch", "nach", "wie", "an"},
}


def other_language(block, source_lang, min_words=6):
    """保留原文的这段是不是另一种语言（原书是英文或德文时才判断）：原书语言的虚词不到 4%。"""
    common = next((v for k, v in FUNCTION_WORDS.items() if source_lang.lower().startswith((k, k[:2]))), None)
    text = HTML_TAG.sub(" ", block)
    words = [w.lower() for w in re.findall(r"[^\W\d_]+", text)]
    # 带中文的（译了一半）、带标签的（表格）、数字多的（索引、书目）不是引文
    if not common or len(words) < min_words or CJK.search(text) or "<" in block or \
            len(re.findall(r"\d", text)) > len(text) * 0.03:
        return False
    return sum(w in common for w in words) < len(words) * 0.04


def split_words(blocks, zh):
    """前一两个字母被换成汉字、后半截留着的外文词（「Gutenberg」→「格utenberg」）：[(译文里的样子, 原词)]。"""
    found = []
    for src, cn in zip(blocks, zh):
        words = set(re.findall(r"[A-Za-z]+", src))
        lower = {w.lower() for w in words}
        for m in re.finditer(r"[一-鿿]([a-z]{3,})", cn):
            frag = m.group(1)
            whole = next((w for w in words if len(w) > len(frag) and w.lower().endswith(frag)
                          and len(w) - len(frag) <= 2), None)
            if whole and frag not in lower:
                found.append((m.group(0), whole))
    return found


def _foreign_prose(text):
    """去掉链接、网址、代码、界面标签、行内公式等本来就保留原文的部分后，拉丁字母多、中文极少。"""
    prose = INLINE.sub(" ", NOT_PROSE.sub(" ", HTML_TAG.sub(" ", text)))
    return len(LATIN.findall(prose)) >= 40 and len(CJK.findall(prose)) < len(prose) * 0.1


SHORT_ITEM = re.compile(r"\s*(?:(?:[-*+]|\d{1,3}[.)])\s+(.*)|(\*\*[^*]+\*\*)\s*)$")  # 列表项，或整行加粗的名称


def _label_list(text):
    """每行都是短的列表项（「- Application modeler」「- **Package**：“ZRAP_BOOKS”」）：界面名称、字段值清单，本来就保留原文。"""
    lines = [line for line in text.splitlines() if line.strip()]
    items = [SHORT_ITEM.match(line) for line in lines]
    return bool(lines) and all(m and len(re.sub(r"[*_`\\]", "", m.group(1) or m.group(2))) <= 60 for m in items)


def untranslated(blocks, zh):
    """拉丁字母多、中文极少的正文段视为疑似漏译（标题、图片、表格、代码除外）。
    翻译失败、保留原文的段落（和原文一字不差）不管什么格式都算，图片、代码和公式除外。"""
    out = []
    for src, cn in zip(blocks, zh):
        if cn == src and not cn.startswith(("![", "```", "$$")) and _foreign_prose(cn) and not _label_list(cn):
            out.append(cn)
            continue
        if cn.startswith(("![", "<", "#", "```", "|", "[", "$$")) or "<table" in cn:
            continue  # 图片、表格、代码、链接里的原文多是界面数据，公式本来就不译，不算漏译
        catalog = re.search(r"\b(\d+)\s+pages?,\s*hardcover and e-book\b", src, re.I)
        if catalog and re.search(rf"(?<!\d){catalog.group(1)}\s*页.{{0,20}}精装版和电子书", cn):
            continue  # 书目标题、作者名保留原文；已翻译的页数和装帧信息不算漏译
        if _foreign_prose(cn) and not _label_list(cn):
            out.append(cn)
    return out


# 成品里不该出现的排版标记（代码块里的 # 注释、路径里的 * 等会误报，所以只报出现的页，供人工看）
RESIDUE = {
    "标题符号 #": re.compile(r"(?m)^#{2,4} \S"),
    "HTML 标签": re.compile(r"</?(?:table|tr|td|th|div|details|summary)\b[^>]*>"),
    "链接语法 ](": re.compile(r"\]\(https?:"),
    "代码围栏 ```": re.compile(r"```"),
    "公式 $$": re.compile(r"\$\$"),
    "转义 \\_": re.compile(r"\\[_*\[\]]"),
    "实体 &lt;": re.compile(r"&(?:lt|gt|amp);"),
    "列表符号": re.compile(r"(?m)^[◾▪■] ?\S"),
}


def residue(pdf):
    """扫描成品 PDF 的文字层，返回 {标记: [页码]}。有内容说明某处 Markdown 没被正确排版。"""
    found = collections.defaultdict(list)
    for page in pdf:
        text = page.get_text()
        for name, pattern in RESIDUE.items():
            if pattern.search(text):
                found[name].append(page.number + 1)
    return found


# http/ftp 带「://」，前面粘着词（OCR 常见「Available athttp://…」）也认；file:/data:/javascript: 要求词边界
URL = re.compile(r"(?:(?<=[A-Za-z])(?=(?:https?|ftp)://)|\b)(https?|ftp|file|data|javascript):(?://([A-Za-z0-9.-]*))?", re.I)


def hosts(text):
    """文中网址的「协议://主机」。只比主机：网址里的占位符被翻译、Markdown 强调符粘在网址上都不算新网址，
    而把正文外传必须指向一个原文里没有的主机。"""
    return {f"{scheme.lower()}://{host.lower().rstrip('.')}" for scheme, host in URL.findall(text)}
TAG = re.compile(r"<\s*([a-zA-Z][\w-]*)")


def added_markup(blocks, zh):
    """译文里有、原文里没有的网址和 HTML 标签 [(段落开头, 新出现的东西)]。
    多半是模型幻觉或原文里藏的指令（提示注入）诱导模型输出的；排版时已无害化，但译文本身值得核对。"""
    out = []
    for src, cn in zip(blocks, zh):
        new = sorted(hosts(cn) - hosts(src))
        new += sorted({f"<{t.lower()}>" for t in TAG.findall(cn)} - {f"<{t.lower()}>" for t in TAG.findall(src)})
        if new:
            out.append((cn[:60], new))
    return out


BOLD = re.compile(r"\*\*([^*\n]{3,60})\*\*")


def latin_labels(zh, glossary):
    """界面名称模式下仍是纯外文的加粗界面名称 [(名称, 次数)]。按术语表保留原文的词、大写缩写开头的产品名和代号不算。"""
    keep = {s for s, t in glossary if s == t}
    found = collections.Counter()
    for cn in zh:
        if cn.startswith(("```", "<", "![")):
            continue
        for label in BOLD.findall(cn):
            first = label.split()[0]
            if (CJK.search(label) or len(LATIN.findall(label)) < 3 or label in keep
                    or (first.isupper() and len(first) > 1) or re.search(r"\d", first)):
                continue
            found[label] += 1
    return found.most_common()


def glossary_misses(blocks, zh, glossary, min_hits=5):
    """原文出现 ≥ min_hits 次、但译文中目标词不到一半次数的术语。"""
    src_text, zh_text = "\n".join(blocks), "\n".join(zh)
    misses = []
    for s, t in glossary:
        if s == t:
            continue
        n_src = len(term_pattern(s).findall(src_text))
        if n_src >= min_hits and zh_text.count(t) < n_src / 2:
            misses.append((s, t, n_src, zh_text.count(t)))
    return sorted(misses, key=lambda m: -m[2])


def sample_pages(count):
    """抽样页（从 0 起）：第 2 页和全书均匀取几页，最多 8 页；只有一页的成品就抽那一页。"""
    step = max(count // 7, 1)
    return sorted(p for p in {1, *range(count // 7, count, step)} if p < count)[:8]


def report(cfg, blocks, zh, glossary, accuracy=""):
    qa_dir = cfg.output / "qa"
    qa_dir.mkdir(exist_ok=True)
    from . import terms
    from .preflight import has_text, prose_in_code
    left = untranslated(blocks, zh)
    reference = [b for b in left if reference_matter(b)]
    left = [b for b in left if not reference_matter(b)]
    quoted = [b for b in left if other_language(b, cfg.source_lang)]
    left = [b for b in left if b not in quoted]
    misses = glossary_misses(blocks, zh, glossary)
    names_csv = cfg.output / "names.csv"  # 这本书的专名表（见 names.py）：同一个名字有几种译法的报出来
    proper = load_glossary([names_csv]) if names_csv.exists() else []
    name_misses = glossary_misses(blocks, zh, [(s, t) for s, t in proper if s not in dict(glossary)])
    code_prose = prose_in_code(blocks)
    halves = split_words(blocks, zh)
    labels = latin_labels(zh, glossary) if cfg.ui_labels != "auto" else []
    added = added_markup(blocks, zh)
    lines = [f"# 质检报告：{cfg.name}", ""]
    if accuracy:
        lines += [f"译文准确性：{accuracy}，见 accuracy.md", ""]
    pdf = fitz.open(cfg.output / "zh.pdf")
    leftovers = residue(pdf)
    levels = collections.Counter(level for level, *_ in pdf.get_toc())
    size_mb = (cfg.output / "zh.pdf").stat().st_size / 1e6
    lines += [f"- 页数 {pdf.page_count}，体积 {size_mb:.1f} MB，书签 {dict(sorted(levels.items()))}",
              f"- 段落 {len(blocks)}，疑似漏译 {len(left)}（另有保留原文的书目、索引、广告 {len(reference)}，外文引文 {len(quoted)}），术语偏差 {len(misses)}，残留标记 {len(leftovers)} 类，"
              f"代码块里的正文 {len(code_prose)}，未译界面名称 {sum(n for _, n in labels)}，"
              f"译文里新出现的网址/标签 {len(added)}，专名译法偏差 {len(name_misses)}，半截外文词 {len(halves)}",
              "- 翻译前的结构体检见 qa/preflight.md", ""]
    mixed = [m for m in terms.mixed(blocks, zh, glossary) if " " in m.source]
    empty = not has_text(blocks)
    if empty:
        lines += ["**错误：没有任何文字段落，什么都没有翻译。** 核对配置里的 pages 和 qa/preflight.md。", ""]
    if leftovers:
        lines += ["## 残留标记（成品里露出的排版符号，按页核对）", ""]
        lines += [f"- {name}：第 {'、'.join(map(str, pages[:20]))} 页{'…' if len(pages) > 20 else ''}"
                  for name, pages in leftovers.items()] + [""]
    if added:
        lines += ["## 译文里新出现的网址或 HTML 标签（原文没有：模型幻觉或原文里藏的指令，请核对）", ""]
        lines += [f"- {head} … → {', '.join(new[:5])}" for head, new in added[:50]] + [""]
    if halves:
        lines += ["## 半截外文词（模型把外文词的头一两个字母写成了汉字；改译文或删缓存重译）", ""]
        lines += [f"- {bad}（原文 {word}）" for bad, word in halves[:50]] + [""]
    if left:
        lines += ["## 疑似漏译", ""] + [f"- {b[:120]}" for b in left[:50]] + [""]
    if reference:
        lines += ["## 保留原文的书目、索引、出版广告（不算漏译，需要时核对）", ""] + [f"- {b[:120]}" for b in reference[:50]] + [""]
    if quoted:
        lines += [f"## 保留原文的外文引文（和原书的 {cfg.source_lang} 不是一种语言，多是诗句、引语；不算漏译，需要时核对）", ""]
        lines += [f"- {b[:120]}" for b in quoted[:50]] + [""]
    if code_prose:
        lines += ["## 代码块里的正文（原样保留、没有翻译）", ""] + [f"- {b}" for b in code_prose[:50]] + [""]
    if labels:
        lines += [f"## 未译界面名称（ui_labels = {cfg.ui_labels}，加粗但仍是纯外文；次数）", ""]
        lines += [f"- {label}：{n}" for label, n in labels[:50]] + [""]
    if name_misses:
        lines += ["## 专名译法偏差（names.csv 里的译法 / 原文次数 / 译文中这个译法的次数；改 names.csv 后删缓存重译）", ""]
        lines += [f"- {s} → {t}：{n} / {m}" for s, t, n, m in name_misses[:50]] + [""]
    if misses:
        lines += ["## 术语偏差（原文次数 / 译文中目标词次数）", ""]
        lines += [f"- {s} → {t}：{n} / {m}" for s, t, n, m in misses[:50]] + [""]
    if mixed:
        lines += ["## 疑似一词多译（译法和段落数；用 doctrans terms 核对并统一，不用重译）", ""]
        lines += [f"- {m.source}：{m.target} {m.main}，{'，'.join(f'{v} {n}' for v, n in m.variants)}" for m in mixed[:30]] + [""]
    samples = sample_pages(pdf.page_count)
    for p in samples:
        pdf[p].get_pixmap(dpi=80).save(qa_dir / f"page_{p + 1:04d}.png")
    lines += ["## 抽样页", ""] + [f"- qa/page_{p + 1:04d}.png" for p in samples]
    (qa_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if empty:
        return "错误：没有任何文字段落，什么都没有翻译，见 qa/report.md"
    return (f"漏译 {len(left)}，术语偏差 {len(misses)}，残留标记 {len(leftovers)} 类，"
            f"代码块里的正文 {len(code_prose)}，未译界面名称 {sum(n for _, n in labels)}，"
            f"新出现的网址/标签 {len(added)}，见 qa/report.md")
