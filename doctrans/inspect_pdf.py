"""体检 PDF 并生成配置草稿：文字层、语言、开本、书签 → 建议页码范围（跳过原目录和索引）、章节词、图注词。
EPUB 读 OPF 和目录、Word 读核心属性和一级标题：语言、章节词；整本翻译，标题按原层级。"""
import collections
import glob
import json
import os
import re
import tomllib
from pathlib import Path

import pymupdf as fitz

from . import epub, fonts, office
from .structure import TOC_TITLES, title_key, usable_bookmarks

LANGS = {  # 语言: (常见虚词, 章节词, 图注词)
    "German": ({"der", "die", "und", "nicht", "mit", "für", "ist", "werden", "sie"}, ["Kapitel", "Anhang"], "Abbildung"),
    "English": ({"the", "and", "of", "to", "is", "for", "with", "you", "this"}, ["Chapter", "Appendix"], "Figure"),
    "French": ({"le", "la", "les", "et", "des", "est", "pour", "avec", "vous"}, ["Chapitre", "Annexe"], "Figure"),
    "Spanish": ({"el", "la", "los", "y", "de", "es", "para", "con", "que"}, ["Capítulo", "Apéndice"], "Figura"),
    "Italian": ({"il", "la", "che", "e", "di", "è", "per", "con", "non"}, ["Capitolo", "Appendice"], "Figura"),
    "Dutch": ({"de", "het", "en", "van", "een", "is", "voor", "met", "niet"}, ["Hoofdstuk", "Bijlage"], "Afbeelding"),
}
INDEX_TITLES = {"index", "register", "stichwortverzeichnis", "indice analitico", "índice alfabético"}


def detect_language(doc):
    return language_of(" ".join(doc[i].get_text() for i in range(0, doc.page_count, max(doc.page_count // 20, 1))))


def language_of(sample):
    words = collections.Counter(w.lower() for w in re.findall(r"[^\W\d_]+", sample))
    return max(LANGS, key=lambda lang: sum(words[w] for w in LANGS[lang][0]))


GARBLED = 0.5  # 文字层「像词」的比例低于这个值，就当乱码
WORD_TOKEN = re.compile(r"^[^\W\d_]{2,}[.,;:!?)]*$")  # 由字母组成的词（可带句末标点）


def text_layer_quality(doc, samples=40):
    """文字层里「像词」的片段所占比例（抽样页的中位数）。正常排版的书在 0.85 以上；扫描件自带的 OCR 层
    认错时满是「_'"」「=.'(:+_-)」这类碎片，比例很低。抽样页都没什么字时返回 None。"""
    step = max(1, doc.page_count // samples)
    scores = []
    for i in range(0, doc.page_count, step):
        tokens = doc[i].get_text().split()
        if len(tokens) >= 30:
            scores.append(sum(bool(WORD_TOKEN.match(t)) for t in tokens) / len(tokens))
    return sorted(scores)[len(scores) // 2] if scores else None


def contents_page(doc, limit=15):
    """没有书签时找印刷目录页：前 limit 页里有「Contents / Inhalt …」标题、且至少 5 行是页码或以页码结尾的页。
    返回 (页索引, 条目是否带编号)，找不到返回 None。"""
    for i in range(min(limit, doc.page_count)):
        lines = [" ".join(line.split()) for line in doc[i].get_text().splitlines() if line.strip()]
        if not any(title_key(line) in TOC_TITLES for line in lines):
            continue
        if sum(bool(re.search(r"(?:^|\s|\.)\d{1,4}$", line)) for line in lines) >= 5:
            numbered = sum(bool(re.match(r"^\d{1,2}(?:\.\d{1,2})*\.?(?:\s|$)", line)) for line in lines) >= 5
            return i, numbered
    return None


CATALOGUE_ENTRY = re.compile(r"\b\d{1,2}s\.\s*(?:\d{1,2}d\.\s*)?net\b|\b(?:Cr|Fcap|Demy|Pott)\.?\s+\d+(?:vo|mo|00)\b"
                             r"|\b[A-Z][a-z]+(?:-[a-z]+)? Edition\b")  # 出版社广告目录：开本、价格、版次


def trailing_catalogue(doc, min_pages=2):
    """老书末尾常附出版社的广告目录（开本、价格、版次），后面还可能有空白页、借书卡。
    从最后一页往前：短页（不到 200 字）跳过，每页至少 3 处开本/价格/版次的算广告页，遇到正常内容就停。
    广告页至少 min_pages 页时返回第一页广告的页码（从 1 起），否则 None。"""
    first, ads = None, 0
    for i in range(doc.page_count - 1, -1, -1):
        text = doc[i].get_text()
        if len(text.strip()) < 200:
            continue
        if len(CATALOGUE_ENTRY.findall(text)) < 3:
            break
        first, ads = i + 1, ads + 1
    return first if ads >= min_pages else None


CONTENTS_LINE = re.compile(r"^\s*\d{1,2}(?:\.\d{1,2})*\.?\s{2,}\S|(?:^|\s|\.)\d{1,4}\s*$")  # 行首是章节编号，或行尾是页码


def is_contents_page(page):
    """像印刷目录的页：六成以上的行（至少两行）以章节编号开头或以页码结尾。按版面顺序取文字，标题和页码才在同一行。"""
    lines = [line for line in page.get_text(sort=True).splitlines() if line.strip()]
    hits = sum(bool(CONTENTS_LINE.search(line)) for line in lines)
    return hits >= 2 and hits >= len(lines) * 0.6


def contents_end(doc, first, last):
    """目录书签的范围（第 first 到 last 页，从 1 起）可信时返回 last。后面没有别的书签（范围一直到书末），
    或超过 30 页、全书 10%（短文档按 10 页算）的不可信：从 first 往后逐页看，遇到不像目录的页就停，最多 40 页或全书 10%。"""
    count = doc.page_count
    if last < count and last - first + 1 <= min(30, max(10, count / 10)):
        return last
    limit = min(last, first + max(3, min(40, count // 10)) - 1)
    end = first
    while end < limit and is_contents_page(doc[end - 1]) and is_contents_page(doc[end]):
        end += 1
    return end


CAPTION_WORD = re.compile(r"^(?:table|figure|fig|tabelle|abbildung|tableau|tabla|figura|tabella|tabel|afbeelding)$", re.I)


def suggest(doc):
    """返回 (页码范围, 索引页范围, 书签里出现的章节词, 标题定级方式)。没有书签时返回全书。"""
    toc_entries = doc.get_toc()
    chapter_like = lambda t: re.match(r"^([^\W\d_]+) (\d+|[A-Z])\b", t.strip())
    # 章节词的编号全书不重复；「Case 10」「Step 2」这类每章重新编号的不是章
    numbers = collections.defaultdict(list)
    for level, t, _ in toc_entries:
        if m := chapter_like(t):
            numbers[m.group(1)].append((level, m.group(2)))
    chapter_words = {w for w, ns in numbers.items() if len(set(n for _, n in ns)) == len(ns) and not CAPTION_WORD.match(w)}
    # 有的书把各章挂在「Contents」书签下面：取章节词所在的那一层，连同它上面的层一起展平
    hits = collections.Counter(level for w in chapter_words for level, _ in numbers[w])
    bare = False
    if not hits:  # 章名直接以编号开头（「5 Installing …」）、没有章节词：取这种书签最多的一层
        hits = collections.Counter(
            level for level, t, _ in toc_entries
            if re.match(r"^\d{1,2}(?:[.:—–-]\s+|\s+)\S", t.strip())
        )
        bare = bool(hits)
    depth = max(hits, key=hits.get) if hits else 1
    top = [(title.strip(), page) for level, title, page in toc_entries if level <= depth]

    def bounds(k):
        later = [p for _, p in top[k + 1:] if p > top[k][1]]
        return top[k][1], (later[0] - 1) if later else doc.page_count

    toc = next((bounds(k) for k, (t, _) in enumerate(top) if t.lower() in TOC_TITLES), None)
    if toc:
        toc = (toc[0], contents_end(doc, *toc))
    index = next((bounds(k) for k, (t, _) in enumerate(top) if t.lower() in INDEX_TITLES), None)
    if index:  # 索引后面常跟版权、广告页：截到最后一页「行尾是页码」的行仍占三成以上的页
        last = index[0]
        for p in range(index[0], index[1] + 1):
            lines = [l for l in doc[p - 1].get_text().splitlines() if l.strip()]
            if not lines or sum(bool(re.search(r"\d\s*$", l)) for l in lines) < len(lines) * 0.3:
                break
            last = p
        index = (index[0], last)
    words = collections.Counter(m.group(1) for t, _ in top if (m := chapter_like(t)) and m.group(1) in chapter_words)
    # 书签写明了层级，能用就用，不看章节怎么编号、用什么词：书签没收录的标题由 OutlineNormalizer 按编号补
    by_bookmarks = bare or usable_bookmarks(toc_entries)
    headings = "bookmarks" if by_bookmarks else "numbers"
    end = index[0] - 1 if index else (trailing_catalogue(doc) or doc.page_count + 1) - 1
    ranges = []
    if toc and toc[0] > 1:
        ranges.append((1, toc[0] - 1))
    start = toc[1] + 1 if toc else 1
    if start <= end:
        ranges.append((start, end))
    pages = ",".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges) or "all"
    # 章节词：[] 表示章名直接以编号开头；None 表示没识别出来，用该语言的默认词
    found = [w for w, n in words.most_common() if n >= 1]
    if not by_bookmarks and not toc and (printed := contents_page(doc)):  # 没有（能用的）书签、有印刷目录：按印刷目录定级
        return pages, index, [] if printed[1] else None, "contents"
    if not by_bookmarks:  # 连印刷目录也没有：标题不带编号时按字号定级
        from .preflight import page_indices
        entries = fonts.outline(doc, page_indices(pages, doc.page_count))
        if len(entries) >= 3 and not fonts.mostly_numbered(entries):
            return pages, index, found or None, "fonts"
    return pages, index, [] if bare else (found or None), headings


def inspect(pdf, configs_dir, name=None, domain="", ui_labels=None, extra_glossaries=()):
    """生成配置草稿。name 为配置名和输出目录名（默认由文件名生成短名）；domain、ui_labels 给出时直接写入；
    extra_glossaries 是额外的术语表目录（如共用的 glossary/common），列在本书术语表之后。"""
    pdf = Path(pdf).absolute()  # 不解析软链接，保留别名作为配置名
    if reason := office.unsupported(pdf, epub.SUFFIXES):
        raise SystemExit(reason)
    if epub.is_epub(pdf):
        return inspect_epub(pdf, configs_dir, name, domain, ui_labels, extra_glossaries)
    if office.is_docx(pdf):
        return inspect_docx(pdf, configs_dir, name, domain, ui_labels, extra_glossaries)
    doc = fitz.open(pdf)
    with_text = sum(1 for p in doc if p.get_text().strip())
    lang = detect_language(doc)
    pages, index, words, headings = suggest(doc)
    rect = doc[doc.page_count // 2].rect
    print(f"{pdf.name}: {doc.page_count} 页，有文字层 {with_text} 页，开本 {rect.width:.0f}×{rect.height:.0f}pt，"
          f"书签 {len(doc.get_toc())} 条，语言 {lang}")
    quality = text_layer_quality(doc) if with_text >= doc.page_count * 0.8 else None
    if with_text < doc.page_count * 0.8:
        print("  注意: 多数页没有文字层（扫描件），MinerU 会走 OCR，速度慢、需抽查识别质量")
    elif quality is not None and quality < GARBLED:
        print(f"  注意: 文字层像是乱码（像词的片段只占 {quality:.0%}，正常的书在 85% 以上），多半是扫描件自带的 OCR 层。"
              "这样的书按扫描件对待：速度慢、需抽查识别质量；语言、章节词、目录页的自动判断也可能不准，请核对")
    if headings == "contents":
        print("  没有书签：按印刷目录定标题层级（headings = \"contents\"）；目录里没列的标题排成最低一级")
    if headings == "fonts":
        print("  没有书签、编号和印刷目录：按字号定标题层级（headings = \"fonts\"）；请抽查成品目录")
    from .preflight import page_indices
    chosen, warning = len(page_indices(pages, doc.page_count)), ""
    if chosen < doc.page_count * 0.5:
        warning = f"注意: 建议只翻 {chosen}/{doc.page_count} 页，请核对 pages"
        print(f"  {warning}")
        warning = f"# {warning}\n"
    index_note = f"{index[0]}-{index[1]}" if index else "未识别"
    return write_config(pdf, configs_dir, name, domain, ui_labels, extra_glossaries, lang=lang, words=words,
                        headings=headings, pages_block=f"""# 要翻译的页：已跳过原目录和索引（索引在 {index_note}，可用 doctrans glossary 生成术语表）。
# 前置页里的「概览/简明目录」类页面也建议去掉，生成的中文目录会替代它们。
{warning}pages = "{pages}"
""")


def inspect_epub(path, configs_dir, name=None, domain="", ui_labels=None, extra_glossaries=()):
    book = epub.Book(path)
    lang = epub.LANG_CODES.get(book.language.split("-")[0].lower()) or language_of(book.sample_text())
    words = epub.chapter_words([t for _, t in book.toc])
    print(f"{path.name}: EPUB，{len(book.spine)} 个正文文件，目录 {len(book.toc)} 条，语言 {lang}")
    return write_config(path, configs_dir, name, domain, ui_labels, extra_glossaries, lang=lang, words=words,
                        headings="markdown",
                        pages_block="# EPUB 整本翻译（没有页码范围）；开本默认 6×9 英寸，可在 [render] page_size 改\n")


def inspect_docx(path, configs_dir, name=None, domain="", ui_labels=None, extra_glossaries=()):
    document = office.Document(path)
    lang = epub.LANG_CODES.get(document.language.split("-")[0].lower()) or language_of(document.sample_text())
    words = epub.chapter_words(document.headings)
    size = "×".join(map(str, document.page_size)) + " pt" if document.page_size else "未写明，用默认 6×9 英寸"
    print(f"{path.name}: Word，一级标题 {len(document.headings)} 个，页面 {size}，语言 {lang}")
    return write_config(path, configs_dir, name, domain, ui_labels, extra_glossaries, lang=lang, words=words,
                        headings="markdown",
                        pages_block="# Word 整份翻译（没有页码范围）；开本默认取文档页面，可在 [render] page_size 改\n")


def _configured_input(path):
    """配置里 input 指向的文件（按配置所在目录解析）。读不出来时返回 None。"""
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        return (path.parent / raw["input"]).resolve()
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return None


def config_name(pdf, configs_dir, base):
    """配置名（也是输出目录名、术语表目录名）。已有同名配置指向别的文件时另起名字：
    同一本书的另一种格式叫「名字 (epub)」，同格式的不同文件叫「名字 (2)」……
    返回 (名字, 是否已有指向这个文件的配置)。"""
    real = Path(pdf).resolve()
    fmt = real.suffix.lower().lstrip(".")
    spaced = not re.fullmatch(r"[a-z0-9-]+", base)  # 自动生成的短名（slug）用连字符，书名用括号
    numbered = [f"{base} ({n})" if spaced else f"{base}-{n}" for n in range(2, 1000)]
    first = _configured_input(Path(configs_dir) / f"{base}.toml")
    other_format = first is not None and first != real and first.suffix.lower() != real.suffix.lower()
    by_format = [f"{base} ({fmt})" if spaced else f"{base}-{fmt}"] if other_format else []
    for name in [base, *by_format, *numbered]:
        path = Path(configs_dir) / f"{name}.toml"
        if not path.exists():
            return name, False
        if _configured_input(path) == real:
            return name, True
    raise SystemExit(f"{Path(pdf).name}：同名配置太多，请改文件名")


def write_config(pdf, configs_dir, name, domain, ui_labels, extra_glossaries, lang, words, headings, pages_block):
    base = name or re.sub(r"[^A-Za-z0-9]+", "-", pdf.stem).strip("-").lower()[:40] or "doc"
    configs_dir = Path(configs_dir).resolve()
    configs_dir.mkdir(parents=True, exist_ok=True)
    slug, existing = config_name(pdf, configs_dir, base)
    out = configs_dir / f"{slug}.toml"
    if existing:
        print(f"  已存在 {out}，未覆盖")
        return out
    if slug != base:
        print(f"  已有同名配置（另一个文件），这份叫「{slug}」")
    rel = lambda p: Path(os.path.relpath(p, configs_dir)).as_posix()
    _, default_words, figure_word = LANGS[lang]
    q = lambda s: json.dumps(s, ensure_ascii=False)  # TOML 基本字符串：引号、反斜杠要转义
    gloss = [f"{glob.escape(rel(configs_dir.parent / 'glossary' / slug))}/*.csv"]
    gloss += [f"{glob.escape(rel(d))}/*.csv" for d in extra_glossaries]
    ui_line = f'ui_labels = "{ui_labels}"     # 界面名称：中文后括号带原文\n' if ui_labels else ""
    out.write_text(f"""# doctrans 配置草稿（由 inspect 生成，请核对页码范围后再运行）
input = {q(rel(pdf))}
output = {q(rel(configs_dir.parent / 'work' / slug))}
{pages_block}source_lang = "{lang}"
domain = {q(domain)}            # 书的主题，如 "ERP software"，写进提示词帮助选术语
{ui_line}glossaries = {json.dumps(gloss, ensure_ascii=False)}

[structure]
chapter_words = {json.dumps(default_words if words is None else words, ensure_ascii=False)}
figure_word = "{figure_word}"
headings = "{headings}"   # numbers：按「3.1」式编号定标题层级；bookmarks：按 PDF 书签定级，书签没收录的标题按编号补；contents：按印刷目录定级（没有书签的 PDF）；fonts：按字号定级（书签、编号、印刷目录都没有的 PDF）；markdown：EPUB / Word 按原标题层级

[llm]
# 模型名和地址默认取工作区里的 doctrans.toml（dt setup 生成），所有书共用；只有这本书要换模型时才在这里写
# model = "qwen4"
""", encoding="utf-8")
    print(f"  配置草稿 -> {out}")
    return out
