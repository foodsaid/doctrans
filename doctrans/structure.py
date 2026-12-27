"""把 MinerU 的 Markdown 切成段落块：去页码和页眉、按编号重定标题层级、接回跨页断开的段落。
MinerU 给的 # 层级不可靠（几乎全是 ##，页眉也被标成标题），所以只信编号：
「<章词> N 标题」→ h1，「3.1 标题」→ h2，「3.1.1」→ h3；同一编号只有第一次出现是标题，其余是页眉。
小节不带编号的书改用 PDF 书签定级（OutlineNormalizer）。
EPUB 的标题来自 HTML 的 h1–h6，层级可信：按原层级（以章所在的层级为 1 级）输出（MarkdownNormalizer）。"""
import collections
import html
import re

PAGE_MARK = re.compile(r"^<!-- page \d+ of \d+ -->$")
SENTENCE_END = re.compile(r"[.:!?)»“\"]$")
# 目录页的标题（小写比较）
TOC_TITLES = {"content", "inhalt", "inhaltsverzeichnis", "contents", "table of contents", "sommaire", "índice", "indice", "inhoud"}
# 印刷目录的一行：「1. Introduction 3」「- 4.1 Licensing … 12」「Grundlagen ........ 17」
TOC_ENTRY = re.compile(r"^(?:[-*•]\s+)?(?:(?P<number>\d{1,2}(?:\.\d{1,2})*)\.?\s+)?(?P<title>[^\n]*?[^\W\d_][^\n]*?)"
                       r"(?:\s*(?:\.\s?){2,}\s*|\s*…+\s*|\s+)(?P<page>\d{1,4})$")
PAGE_NUMBER = re.compile(r"^(?:\d{1,4}|\[ *(?:\d{1,4}|[ivxlc]{1,6}) *\])$")  # 「12」「[ 12 ]」「[ vi ]」
# 页脚式的页码「6 / 43」「Page 6 of 43」「Seite 6 von 43」（另一半的书名已作为重复行去掉）。只在输出正文时丢掉；
# 判断页眉时不当页码跳过，免得章首页的「Chapter 2」顶到页首、和别的章一起被当成重复页眉
PAGE_FOOTER = re.compile(r"^(?:\d{1,4} ?/ ?\d{1,4}|(?:page|seite) ?\d{1,4}(?: ?(?:of|von|/) ?\d{1,4})?)$", re.I)
SECTION = re.compile(r"^#*\s*((?:\d+|[A-Z])(?:\.\d+)+)\s+([^\n]{1,100})$")
LIST_TITLE = re.compile(r"- \*\*[^\n]+\*\*")
CAPTION = re.compile(r"^[^\W\d]+\.? (?:\d+|[A-Z])[.-]\d+\b[^\n]{0,150}$")  # 「Figure 1.1 标题」式图注，不带句末标点
BULLET = "[◾▪•■●]"  # 各出版社的列表符号，MinerU 原样保留
# 没被 MinerU 包进代码块的 SQL 行（多是跨页代码的续行）：大写关键字或表别名开头，
# 或大小写混写的关键字开头且带代码符号；都不能像英文句子
CODE_LINE = re.compile(r"^(?:SELECT|FROM|WHERE|DECLARE|IF|INNER|LEFT|RIGHT|ORDER BY|GROUP BY|CREATE|ALTER|BEGIN|END|SET|"
                       r"UNION|AND|OR|ON|CASE|WHEN|ELSE|EXEC|INSERT|UPDATE|DELETE|T\d+\.)\b")
CODE_LINE_ANYCASE = re.compile(CODE_LINE.pattern, re.I)
CODE_MARK = re.compile(r"[=@<>(]|\b[A-Z]\d\.\w")
PROSE = re.compile(r"[a-z]{3,} [a-z]{3,} [a-z]{3,} [a-z]{3,}")
# 英文虚词：「If you need to try it, open the XY …」这类句子凑不出连续四个小写长词，但虚词多
FUNCTION_WORDS = re.compile(r"\b(?:the|you|your|is|are|to|of|this|that|can|will|with|we|it|be|for|isn’t|isn't)\b")
FENCED_LINE = re.compile(r"^```\w*\n([^\n]+)\n```$")  # MinerU 包进代码块的单行
LATEX_TEXT = re.compile(r"^\$\$\s*\\text\s*\{(SELECT|ORDER|WHERE|FROM|GROUP)", re.I)


def is_prose(text):
    return bool(PROSE.search(text)) or len(FUNCTION_WORDS.findall(text)) >= 3


def is_code_line(block):
    if is_prose(block):
        return False
    return bool(CODE_LINE.match(block) or (CODE_LINE_ANYCASE.match(block) and CODE_MARK.search(block)))


def latex_to_text(block):
    """MinerU 偶尔把 SQL 识别成公式（$$\\text{SELECT …}$$）：去掉 LaTeX 外壳还原成文字。"""
    s = block.strip("$\n ")
    s = re.sub(r"\^\s*\{\\prime\}", "'", s)
    s = re.sub(r"\\(?:text|mathrm|mathsf|operatorname)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\[a-zA-Z]+", "", s).replace("{", "").replace("}", "")
    s = re.sub(r"(?<=\d) (?=[\d-])|(?<=-) (?=\d)", "", s)  # 「1 0 - 1 0」→「10-10」
    return re.sub(r"\s+", " ", s).strip()


def plain_code(text):
    """正文里的代码行带着 Markdown 转义（\\_、&lt;），放进代码块前还原。"""
    return re.sub(r"\\([_*\[\]#<>&|`~-])", r"\1", html.unescape(text))


LIST_START = ("#", "![", "|", "- ", "– ", "◾", "▪", "•", "■", "●")  # 这些开头的块不是上一段的延续
NOT_LIST_BODY = LIST_START + ("```", "<", "$$")  # 代码块、表格等不并进列表项：排版引擎不认缩进的围栏


def listify(blocks):
    """把列表符号转成 Markdown 列表：「◾ 」「▪ 」等（含整行加粗的「**◾ …**」）→ 一级，「– 」→ 二级。
    在翻译之后对原文和译文各做一遍（模型会保留这些符号），切段结果不变，已有翻译缓存继续有效。
    四个空格的缩进只有跟在列表项后面才是二级列表，否则会被排版成代码块，所以要看上一块。"""
    out = []
    for block in blocks:
        block = re.sub(rf"^\*\*{BULLET} ?", "- **", block)
        block = re.sub(rf"^{BULLET} ?", "- ", block)
        in_list = bool(out) and bool(re.match(r"- |    |\d+\. ", out[-1]))
        if block.startswith("– "):
            block = ("    - " if in_list else "- ") + block[2:]
        elif block.startswith("    ") and not in_list:
            block = block.lstrip()
        if block.startswith("- ") and "\n\n    " in block:  # 列表项的说明有多行时每行都要缩进
            head, body = block.split("\n\n    ", 1)
            block = head + "\n\n    " + re.sub(r"\n(?!    |\n)", "\n    ", body)
        out.append(block)
    return out


def chapter_pattern(words):
    """章标题，如「Kapitel 7 Grundlagen」「Anhang A …」「Chapter 3 …」。
    没有章词时只匹配带标题标记的数字章名，避免空 alternation 把「A Sample …」误判为章。"""
    if not words:
        # 分组和下面一致：1 = 章号（「Chapter 4」或「4」），2 = 章名（可能没有）
        return re.compile(r"^#+\s*((?:chapter\s+(?:\d+|[A-Z]))|\d+)(?:\s+([^\n]{1,80}))?$", re.I)
    alt = "|".join(re.escape(w) for w in words)
    return re.compile(rf"^#*\s*((?:{alt}) (?:\d+|[A-Z]))(?:\s+([^\n]{{1,80}}))?$")


class Normalizer:
    def __init__(self, chapter_words):
        self.chapter = chapter_pattern(chapter_words)
        self.words = chapter_words
        self.seen = set()
        self.pending = None  # 「## Kapitel 7」单独一行时，章名在下一个标题里
        self.titles = set()  # 章名：奇数页页眉常只印章名、不带编号

    def __call__(self, block):
        """返回规范化后的块，None 表示丢弃（页码、页眉、重复标题）。"""
        if PAGE_NUMBER.match(block) or PAGE_FOOTER.match(block):
            return None
        m = re.match(r"^(\d{1,2}) (\S)[^\n]{0,80}$", block)
        if m and m.group(2).isupper() and any(f"{w} {m.group(1)}" in self.seen for w in self.words):
            return None  # 「2 Einführung in …」式页眉
        m = self.chapter.match(block)
        if m:
            if m.group(1) in self.seen:
                return None
            self.seen.add(m.group(1))
            if not m.group(2):
                self.pending = m.group(1)
                return None
            self.pending = None
            self.titles.add(m.group(2))
            return f"# {m.group(1)} {m.group(2)}"
        if self.pending and block.startswith("#"):
            self.titles.add(block.lstrip("# "))
            title, self.pending = f"# {self.pending} {block.lstrip('# ')}", None
            return title
        if block in self.titles:
            return None
        m = SECTION.match(block)
        if m and (block.startswith("#") or len(block) < 100):
            if m.group(1) in self.seen:
                return None
            self.seen.add(m.group(1))
            depth = min(m.group(1).count(".") + 1, 4)
            return f"{'#' * depth} {m.group(1)} {m.group(2)}"
        if block.startswith("#") and not re.match(rf"^#+ ?{BULLET}", block):
            text = block.lstrip("# ")
            if text.endswith(":"):
                return text  # 冒号结尾的引导句被误标成标题
            return f"# {text}" if block.startswith("# ") else f"#### {text}"
        return block


def title_key(text):
    """比较标题用：去掉 #、标点、商标符号和大小写差异。"""
    return re.sub(r"[\W_]+", " ", text.lstrip("# ").lower()).strip()


NUMBER_WORDS = ("one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|"
                "seventeen|eighteen|nineteen|twenty")
PART_WORDS = "part|teil|partie|parte|deel|часть"
APPENDIX_WORDS = "appendix|annex|anhang|annexe|apéndice|anexo|appendice|allegato|bijlage|приложение"
CHAPTER_WORDS = "chapter|kapitel|chapitre|capítulo|capitolo|hoofdstuk|глава"
_WORDS = f"{CHAPTER_WORDS}|{PART_WORDS}|{APPENDIX_WORDS}"
_NUMBER = rf"\d{{1,3}}|[IVXLC]{{1,7}}|{NUMBER_WORDS}"
# 标题前的章号标签：「Chapter One:」「Глава 1.」「Erstes Kapitel.」「1. Kapitel:」「第1章」「§ 1」「IV.」「3 」
TITLE_LABEL = re.compile(
    rf"^(?P<label>(?:{_WORDS})\s+(?:{_NUMBER}|[A-Z])|[^\W\d_]+\s+(?:{CHAPTER_WORDS}|{PART_WORDS})(?=[.:])|\d{{1,3}}\.\s*(?:{CHAPTER_WORDS}|{PART_WORDS})"
    rf"|第\s*[\d一二三四五六七八九十百]+\s*[章部编編篇]|§+\s*\d{{1,3}}|[IVXLC]{{1,7}}(?=[.:])|\d{{1,3}}(?![.\d]*\d))"
    r"(?:\s*[.:—–-]\s*|\s+)(?P<title>\S.*)$", re.I)
PART_TITLE = re.compile(rf"^(?:(?:{PART_WORDS})\s+(?:{_NUMBER}|[A-Z])\b|[^\W\d_]+\s+(?:{PART_WORDS})(?:[.:]|$)"
                        r"|第\s*[\d一二三四五六七八九十]+\s*[部编編篇])", re.I)
CHAPTER_NUMBER = re.compile(r"^(?:[^\W\d_]+\s+|第\s*|§+\s*)?(\d{1,3})(?![.\d]*\d)(?=\W|章|$)")  # 「3 …」「Chapter 3: …」，不含「3.1」
NUMBERED_HEADING = re.compile(r"^#+\s*(?P<number>(?:\d{1,3}|[A-Z](?=\.\d))(?:\.\d{1,3})*)\.?\s+(?P<title>\S[^\n]*)$")
NOT_CHAPTERS = TOC_TITLES | {"index", "register", "stichwortverzeichnis", "indice analitico", "índice alfabético", "cover",
                             "cover page", "front cover", "back cover", "title page", "half title", "copyright",
                             "copyright page", "imprint", "impressum", "titel", "umschlag"}


def strip_label(title):
    """比较章名用：去掉「Chapter 3」「第3章」这类标签，各种定级方式、书签和正文的写法才能互相对上。"""
    title = " ".join(title.lstrip("# ").split())
    m = TITLE_LABEL.match(title)
    key = title_key(m.group("title") if m else title)
    return key if m else re.sub(r"^(?:\d{1,3}|[ivxlc]{1,7}|[a-z]) (?=\S)", "", key)  # 「I. 章名」定级后写成「I 章名」


def flatten_parts(toc):
    """「部分」下面的章和「部分」同级（都是一级）：章才会另起一页、进页眉，小节也不会被挤到最低一级。
    两种情况算「部分」：标题写着「Part II」「Teil 2」；或者不管叫什么，下一层的章号跨过它连续往下编（1、2 | 3、4）。
    下一层是「1.1」式小节的不动：那个「Part 1」本身就是章。"""
    children, parent = collections.defaultdict(list), None
    for i, (level, *_) in enumerate(toc):
        if level == 1:
            parent = i
        elif level == 2 and parent is not None:
            children[parent].append(" ".join(toc[i][1].split()))
    numbers = {i: [int(m.group(1)) for t in titles if (m := CHAPTER_NUMBER.match(t))] for i, titles in children.items()}
    run = [n for i in sorted(numbers) for n in numbers[i]]
    holders = {i for i, ns in numbers.items() if ns}
    continuous = (len(run) >= 3 and len(holders) >= 2 and all(b == a + 1 for a, b in zip(run, run[1:]))
                  and not any(CHAPTER_NUMBER.match(" ".join(toc[i][1].split())) and not PART_TITLE.match(toc[i][1].strip())
                              for i in holders))
    parts = {i for i, titles in children.items()
             if (continuous and i in holders) or (PART_TITLE.match(" ".join(toc[i][1].split()))
                                                  and sum(bool(SECTION.match(t)) for t in titles) * 2 < len(titles))}
    out, inside = [], False
    for i, (level, t, p) in enumerate(toc):
        if level == 1:
            inside = i in parts
        out.append((level - 1 if inside and level > 1 else level, t, p))
    return out


def arrange_outline(toc):
    """书签 → 章在第 1 级的大纲。返回 (大纲, 被去掉的根书签标题)。"""
    toc, roots = list(toc), set()
    while toc and sum(level == toc[0][0] for level, *_ in toc) == 1:
        # 顶层只有一个书签（整份文档的标题）：去掉它，下面各层上提一级
        top = toc[0][0]
        roots.add(title_key(toc[0][1]))
        toc = [(level - 1 if level > top else level, t, p) for level, t, p in toc[1:]]
    # 有的出版社把全书书签都挂在「Contents」下面，顶层另外只有封面之类没有下级的书签：去掉这一层，下面的各上提一级
    parents = [i for i, (level, *_) in enumerate(toc) if level == 1 and i + 1 < len(toc) and toc[i + 1][0] > 1]
    if len(parents) == 1 and title_key(toc[parents[0]][1]) in TOC_TITLES:
        toc = [(max(level - 1, 1), t, p) for i, (level, t, p) in enumerate(toc) if i != parents[0]]
    return flatten_parts(toc), roots


PAGE_LABEL = re.compile(r"^(?:(?:page|slide|seite|folie|sheet|blank)\s*)?[\divxlc]*$|\.(?:indd|pdf|docx?|pptx?|tiff?|jpe?g|png)$", re.I)


def usable_bookmarks(toc):
    """书签能不能用来定层级：除目录、索引、封面外至少 3 条不同的标题，且多数不是页码标签（「Page 12」）或文件名。"""
    titles = {title_key(t): " ".join(t.split()) for _, t, _ in toc if title_key(t) not in NOT_CHAPTERS}
    good = [t for t in titles.values() if not PAGE_LABEL.search(t)]
    return len(good) >= 3 and len(good) * 2 > len(titles)


def missing_chapters(toc, blocks, selected):
    """自检：书签里的章（选中页范围内）在切段结果里是不是一级标题。返回 (没找到的章, 应有的章数)。
    selected 是 0 起的页索引。"""
    expected = [" ".join(t.split()) for level, t, page in arrange_outline(toc)[0]
                if level == 1 and page - 1 in selected and title_key(t) not in NOT_CHAPTERS]
    found = collections.Counter(strip_label(b) for b in blocks if b.startswith("# "))
    missing = []
    for title in expected:
        key = strip_label(title)
        if found[key]:
            found[key] -= 1
        else:
            missing.append(title)
    return missing, len(expected)


def numbered_chapters(blocks):
    """从头连续编号的一级标题个数（1、2、3 …，可以从中间某章开始）；断号或倒退时返回 0。"""
    numbers = [int(m.group(1)) for b in blocks if b.startswith("# ") and (m := CHAPTER_NUMBER.match(b[2:]))]
    return len(numbers) if all(b == a + 1 for a, b in zip(numbers, numbers[1:])) else 0


APPENDIX_TITLE = re.compile(rf"^#+\s*(?:{APPENDIX_WORDS})\b", re.I)
FIRST_CHAPTER = re.compile(r"^# (?:(?:[^\W\d_]+|§+) |第 ?)?(?:\d{1,3}|[IVXLC]{1,7})(?=[.:]? |章|\. |$)")


def front_matter(blocks):
    """按大纲定级时，正文第一章（或第一部分）的位置：它前面的前言等是前置内容。只看一级标题，不依赖章节词：
    数字章配「Appendix A」的书里章节词只有 Appendix，按它找会把整本书当成前置内容。认不出时返回 0。"""
    return next((i for i, b in enumerate(blocks) if b.startswith("# ") and not APPENDIX_TITLE.match(b)
                 and (FIRST_CHAPTER.match(b) or PART_TITLE.match(b[2:]) or re.match(rf"# (?:{CHAPTER_WORDS}) ", b, re.I))), 0)


def chapter_test(words):
    """EPUB、Word：判断一块是不是章标题。章节词只有「Appendix」一类时，「# 3 …」也是章。"""
    pattern = chapter_pattern(words)
    appendix_only = bool(words) and all(APPENDIX_TITLE.match(f"# {w}") for w in words)
    return lambda block: bool(pattern.match(block) or appendix_only and re.match(r"^# \d{1,2}[.:]? \S", block))


class OutlineNormalizer:
    """按书签定标题层级。书签按文档顺序排队，标题块只和队头附近的书签比，避免各章都有的
    「Summary」之类配错；章书签「Chapter 1: 标题」输出为「# Chapter 1 标题」。
    书签对不上的标题再用编号补：书签不带编号、正文带的（「2.1 Scope」对「Scope」）去掉编号再比；
    书签没收录的「3.1」式标题按编号的段数定级，按全书书签里编号和层级的关系校正。"""
    LOOKAHEAD = 20

    def __init__(self, toc, chapter_words):
        prefixes = list(dict.fromkeys([*chapter_words, "Chapter"]))
        prefix_pattern = "|".join(map(re.escape, prefixes))
        chapter = re.compile(rf"^(?:(?P<prefix>{prefix_pattern})\s+)?(?P<number>\d+|[A-Z]|[IVXLC]{{2,7}}(?=[.:]))"
                             r"(?:\s*[:—–-]\s*|\.\s+|\s+)(?P<title>.+)$", re.I)
        self.queue, self.labels = [], set()
        toc, self.roots = arrange_outline(toc)  # roots：被去掉的根书签（文档标题），「文档标题 章名」式页脚要丢掉
        self.page = None  # 当前页（PDF 物理页），to_blocks 遇到分页标记时更新；不知道时不核对页码
        self.chapters = {k for level, t, _ in toc if level == 1
                         for k in (title_key(t), re.sub(r"^\d+ ", "", title_key(t)))}  # 页脚里的章名常不带编号
        self.pages = []
        for level, title, page in toc:
            normalized = " ".join(title.split())
            m = chapter.match(normalized)
            self.pages.append(page)
            if m:
                prefix, number, heading = m.group("prefix"), m.group("number"), m.group("title")
                display = " ".join(part for part in (prefix, number, heading) if part)
                keys = [title_key(normalized), title_key(display), title_key(heading), title_key(f"{number} {heading}")]
                keys.extend(title_key(f"{word} {number} {heading}") for word in prefixes)
                self.labels.update(title_key(f"{word} {number}") for word in prefixes)
                self.queue.append((level, tuple(dict.fromkeys(keys)), display))
            elif label := TITLE_LABEL.match(normalized):  # 「Chapter One: …」「第1章 …」：正文里标签和章名常分成两行
                self.labels.add(title_key(label.group("label")))
                self.queue.append((level, (title_key(normalized), title_key(label.group("title"))), normalized))
            else:
                self.queue.append((level, (title_key(normalized),), normalized))
        self.unnumbered = [not (SECTION.match(t) or TITLE_LABEL.match(t)) for *_, t in self.queue]
        sections = [(level, m.group(1)) for level, _, t in self.queue if (m := SECTION.match(t))]
        self.numbers = {number for _, number in sections}  # 书签里已有的编号：正文再出现多半是页眉，不另外定级
        shifts = collections.Counter(level - number.count(".") - 1 for level, number in sections)
        self.shift = shifts.most_common(1)[0][0] if shifts else 0
        self.pos = 0
        self.passed = set()  # 已出现过的章名：再出现就是页眉
        self.rest = None  # 折行标题：MinerU 只把第一行标成标题，第二行成了下一块

    def _by_number(self, block):
        """书签对不上的带编号标题：去掉编号和不带编号的书签比；仍对不上的「3.1」式标题按编号定级。认不出返回 None。"""
        m = NUMBERED_HEADING.match(block)
        if not m:
            return None
        number, key = m.group("number"), title_key(m.group("title"))
        for j in range(self.pos, min(self.pos + self.LOOKAHEAD, len(self.queue))):
            level, keys, title = self.queue[j]
            if self.unnumbered[j] and key == keys[0] and not (self.page and self.pages[j] and self.pages[j] > self.page + 1):
                self.pos = j + 1
                self.numbers.add(number)
                if level == 1:
                    self.passed.update(keys)
                return f"{'#' * min(level, 4)} {number} {title}"
        if "." not in number or number in self.numbers:
            return None
        self.numbers.add(number)
        return f"{'#' * min(max(number.count('.') + 1 + self.shift, 2), 4)} {number} {m.group('title')}"

    def __call__(self, block):
        if PAGE_NUMBER.match(block) or PAGE_FOOTER.match(block):
            return None
        key = title_key(block)
        rest, self.rest = self.rest, None
        if rest and key == rest:
            return None
        if key in self.labels or (not block.startswith("#") and key in self.passed):
            return None  # 「Chapter 1」或章名式页眉
        if any(key == r or key.startswith(r + " ") and key[len(r) + 1:] in self.chapters for r in self.roots):
            return None  # 「文档标题 章名」式页脚
        if block.startswith("#") or len(block) < 120:
            for j in range(self.pos, min(self.pos + self.LOOKAHEAD, len(self.queue))):
                level, keys, title = self.queue[j]
                if self.page and self.pages[j] and self.pages[j] > self.page + 1:
                    continue  # 书签指向后面的页：这里是前言「本书结构」里列的章名，不是正式的章
                matched = next((k for k in keys if k == key), None)
                wrapped = next((k for k in keys if block.startswith("#") and len(key) >= 15
                                and k.startswith(key + " ")), None)
                if matched or wrapped:
                    self.rest = wrapped[len(key):].strip() if wrapped else None
                    self.pos = j + 1
                    if level == 1:
                        self.passed.update(keys)
                    return f"{'#' * min(level, 4)} {title}"
        if block.startswith("#") and not re.match(rf"^#+ ?{BULLET}", block):
            text = block.lstrip("# ")
            if text.endswith(":"):
                return text
            return self._by_number(block) or f"#### {text}"
        return block


class MarkdownNormalizer:
    """EPUB：信 Markdown 自带的标题层级。chapter_level 是章标题所在的层级，映射为 1 级，更深的依次往下，
    最深到 4 级；比章更高的（如书名页的 h1）也算 1 级。正文不做页码、页眉判断（EPUB 没有版式文字）。"""

    def __init__(self, chapter_level=1):
        self.shift = chapter_level - 1

    def __call__(self, block):
        m = re.match(r"^(#{1,6}) +(\S[^\n]*)$", block)
        if not m or re.match(rf"^{BULLET}", m.group(2)):
            return block
        return f"{'#' * min(max(len(m.group(1)) - self.shift, 1), 4)} {m.group(2).strip()}"


def split_blocks(md):
    """按空行切块；代码围栏内部的空行不切。"""
    out, cur, fence = [], [], False
    for line in md.split("\n"):
        if line.strip().startswith("```"):
            fence = not fence
        if not line.strip() and not fence:
            if cur:
                out.append("\n".join(cur).strip())
            cur = []
        else:
            cur.append(line)
    if cur:
        out.append("\n".join(cur).strip())
    return [b for b in out if b]


def _header_key(block):
    """页眉比较用的文字：去掉标题符号和首尾的页码（「## 4 SPECIAL THEORY」「THEORY 5」→「SPECIAL THEORY」）。
    第二项表示原文带着页码。"""
    text = re.sub(r"^#+\s*", "", block).strip()
    key = re.sub(r"^\d{1,4}\s+|\s+\d{1,4}$", "", text).strip()
    return title_key(key), key != text


ROMAN_PAGE = re.compile(r"^[ivxlc]{1,7}$")  # 前言里不带括号的罗马数字页码「vi」


def _page_number(block):
    return bool(PAGE_NUMBER.match(block) or ROMAN_PAGE.match(block))


def drop_repeated_page_tops(raw, min_pages=3):
    """页眉：同一段短文字（去掉页码后）在至少 min_pages 页上都是页首第一块。左右页交替印的页眉只占一半页面，
    章首页还不印，按位置（见 layout）认不出；扫描件 OCR 的位置也不准。这类块在页首出现时丢掉，
    只留第一次（可能是章首页上的真标题，如书名页的书名、章名页的章名）；带页码或紧跟着页码的一律丢掉。"""
    tops = collections.Counter()
    at_top = False
    for block in raw:
        if PAGE_MARK.match(block):
            at_top = True
        elif not _page_number(block):
            if at_top and len(block) <= 80 and "\n" not in block:
                tops[_header_key(block)[0]] += 1
            at_top = False
    headers = {k for k, n in tops.items() if n >= min_pages and k}
    out, at_top, seen = [], False, set()
    page, titles = 0, {}  # 真标题 → 所在页：节名页眉（如索引页的「INDEX」）只重复一两次，够不上 min_pages
    for i, block in enumerate(raw):
        if PAGE_MARK.match(block):
            at_top, page = True, page + 1
        elif not _page_number(block):
            top, at_top = at_top, False
            key, numbered = _header_key(block) if len(block) <= 80 and "\n" not in block else ("", False)
            if block.startswith("#") and key:
                titles[key] = page
            elif (top and key and key in titles and page - titles[key] <= 15
                  and (numbered or (i + 1 < len(raw) and _page_number(raw[i + 1])))):
                continue  # 页首的普通文字，和前面不远处的真标题同名、又带着页码：这一节的页眉
            elif top and key in titles and page > titles[key] and SECTION.match(block):
                continue  # 页首的「2.3 节名」和前面的真标题编号、名字都一样：页眉。留着会粘到上一页没写完的句子后面
            if top and key in headers:
                first = key not in seen
                seen.add(key)
                if not first or numbered or (i + 1 < len(raw) and _page_number(raw[i + 1])):
                    continue
        out.append(block)
    return out


def drop_early_running_headers(raw):
    """页眉印的是本页所在的小节：小节从页中开始时，页顶的页眉比真标题先出现。同页下文还有同号标题的，页顶那个是页眉。"""
    out, top = [], False
    for i, block in enumerate(raw):
        if PAGE_MARK.match(block):
            top = True
        elif top and not PAGE_NUMBER.match(block):
            top = False
            m = SECTION.match(block)
            if m:
                rest = raw[i + 1:]
                page = rest[:next((k for k, b in enumerate(rest) if PAGE_MARK.match(b)), len(rest))]
                if any((n := SECTION.match(b)) and n.group(1) == m.group(1) for b in page):
                    continue
        out.append(block)
    return out


ROMAN_ENTRY = re.compile(r"^(?P<number>[IVXLC]{1,7})\.\s+(?P<title>[^\n]*?[^\W\d_][^\n]*?)"
                         r"(?:[\s.·]*\s(?:\d{1,4}|I))?[\s.·]*$")
LEADER_LINE = re.compile(r"(?:[.·]\s?){3,}\s*\d{1,4}\s*$")  # 目录末尾 OCR 认坏的条目（如「3IBLIOGRAPHY . . . 133」）


def roman_contents(lines, min_entries=5, max_gap=8):
    """扫描老书的印刷目录：章号是罗马数字（「XII. 章名」），OCR 常丢页码、条目折行、跨页夹着页眉，
    按页码找不到一长串。从目录标题往下收集罗马数字条目（页码可有可无），隔了 max_gap 行还没有新条目就算结束。
    返回 (大纲 [(1, 标题, 页码或 None)], 要从 Markdown 里去掉的行号)：目录标题到最后一条之间除分页标记外都去掉。"""
    head = lines[:max(len(lines) // 3, 200)]
    start = next((i for i, line in enumerate(head) if title_key(line) in TOC_TITLES), None)
    if start is None:
        return [], set()
    outline, last, gap = [], start, 0
    for i in range(start + 1, len(head)):
        line = head[i].strip()
        if not line or PAGE_MARK.match(line):
            continue
        m = ROMAN_ENTRY.match(line)
        if m:
            page = re.search(r"\s(\d{1,4})[\s.·]*$", line)
            title = re.split(r"\s*(?:[.·]\s?){3,}", m.group("title"))[0]  # 一行挤进两条时，点线后面是下一条
            outline.append((1, f"{m.group('number')}. {' '.join(title.split())}",
                            int(page.group(1)) if page else None))
            last, gap = i, 0
        elif (gap := gap + 1) > max_gap:
            break
    if len(outline) < min_entries:
        return [], set()
    end = last
    while end + 1 < len(head) and (not head[end + 1].strip() or LEADER_LINE.search(head[end + 1])):
        end += 1
    return outline, {i for i in range(start, end + 1) if not PAGE_MARK.match(lines[i].strip())}


def printed_contents(md, min_entries=5):
    """没有书签的 PDF：从 MinerU 解析出的印刷目录生成大纲 [(层级, 标题, 页码)]，层级按编号的段数
    （「4」一级、「4.1」二级，不带编号的算一级）；同时从 Markdown 里去掉目录行和目录页标题。
    只认文档前三分之一里最早的、至少 min_entries 条且页码不倒退的一串目录行。找不到时返回 ([], md)。"""
    lines = md.split("\n")
    entries = {}  # 行号 → 匹配
    for i, line in enumerate(lines[:max(len(lines) // 3, 200)]):
        if line.strip():
            entries[i] = TOC_ENTRY.match(line.strip())
    best, run = [], []
    for i, m in entries.items():
        if m and (not run or int(m.group("page")) >= int(entries[run[-1]].group("page"))):
            run.append(i)
            continue
        if len(run) >= min_entries:
            break
        run = [i] if m else []
    best = run if len(run) >= min_entries else []
    roman, roman_drop = roman_contents(lines, min_entries)
    if len(roman) > len(best):
        return roman, "\n".join(line for i, line in enumerate(lines) if i not in roman_drop)
    if not best:
        return [], md
    outline = []
    for i in best:
        m = entries[i]
        number, title = m.group("number"), " ".join(m.group("title").split())
        outline.append((number.count(".") + 1 if number else 1, f"{number} {title}" if number else title, int(m.group("page"))))
    drop = set(best)
    before = next((j for j in range(best[0] - 1, -1, -1) if lines[j].strip()), None)
    if before is not None and title_key(lines[before]) in TOC_TITLES:
        drop.add(before)
    return outline, "\n".join(line for i, line in enumerate(lines) if i not in drop)


PAGE_FOOTNOTE = re.compile(r'^<small><span\b[^>]*data-block-type="page_footnote"')
FOOTNOTE_MARK = re.compile(r'^(<small><span\b[^>]*>)(\d{1,2})<sub>([A-Z])</sub>')  # 脚注号 1 + 首字母 A 被认成下标


def _before_footnotes(blocks):
    """最后几块都是页底脚注时，返回脚注前那一块的位置，否则 None。"""
    i = len(blocks)
    while i and PAGE_FOOTNOTE.match(blocks[i - 1]):
        i -= 1
    return i - 1 if 0 < i < len(blocks) else None


def _continues(prev, block):
    """prev 没以句末标点结束、也不是标题、图表、代码等，block 也不是列表、代码：block 是 prev 被分页截断的后半段。"""
    return (not prev.startswith(("#", "![", "|", "```", "<")) and not LIST_TITLE.fullmatch(prev)
            and not CAPTION.match(prev) and not block.startswith(LIST_START + ("```",))
            and not SENTENCE_END.search(prev))


# 以小写词开头、至少八个词：不会是新的一段，一定是前面哪句话的后半截
FRAGMENT = re.compile(r"[a-zà-ÿ]+[’'\w-]*,? (?:\S+\s+){6}\S")
FIGURE_CAPTION = re.compile(r"^(?:\*\*)?(?:Fig(?:ure|\.)?|Table|Abb(?:ildung|\.)|Tab(?:elle|\.)) ?(?:\d+|[A-Z])[.\d-]*\b", re.I)
FRAGMENT_LOOKBACK = 8


def _split_sentence(blocks, block):
    """block 是被插图、图注、页脚隔开的后半句时，返回前半句所在的位置，否则 None。
    后半句要以小写词开头；往前只跳过图、表、图注、脚注和不成句的短块，碰到标题、代码、公式、列表或写完了的段落就停。
    跳过的图没有图注时多半是独立成行的公式（「…the equation ![] where C is …」）：公式在句子中间，不能接。"""
    if not FRAGMENT.match(block):
        return None
    figure = caption = False
    for i in range(len(blocks) - 1, max(len(blocks) - 1 - FRAGMENT_LOOKBACK, -1), -1):
        prev = blocks[i]
        if prev.startswith(("![", "|", "<table")):
            figure = True
            continue
        if FIGURE_CAPTION.match(prev):
            caption = True
            continue
        if PAGE_FOOTNOTE.match(prev):
            continue
        if prev.startswith(NOT_LIST_BODY) or LIST_TITLE.fullmatch(prev):
            return None
        if len(prev) >= 60:  # 短的多是页边标签、作者名，不是没写完的正文
            return i if re.search(r"[\w,;-]$", prev) and (caption or not figure) else None
        if SENTENCE_END.search(prev) and len(prev) > 30:
            return None
    return None


LONE_ROMAN = re.compile(r"^(#+)\s*([IVXLC]{1,7})\.?$")


def join_roman_chapter_numbers(raw):
    """「## I」单独一个标题、章名在下一个标题里时，合成「## I. 章名」（用章名的层级）。后面不是标题的保留原样。"""
    out = []
    for block in raw:
        prev = out[-1] if out else ""
        m = LONE_ROMAN.match(prev)
        if m and block.startswith("#") and not LONE_ROMAN.match(block):
            hashes, title = re.match(r"^(#+)\s*(.*)$", block, re.S).groups()
            out[-1] = f"{hashes} {m.group(2)}. {title}"
            continue
        out.append(block)
    return out


def to_blocks(md, chapter_words, outline=None, chapter_level=None, furniture=None, outline_pages=False):
    """outline 给出 PDF 书签（[(层级, 标题, 页)]）时按书签定标题层级，否则按编号。
    outline_pages：outline 里的页码是 PDF 物理页（书签；印刷目录的不是），标题要在书签指的那页上才算。
    chapter_level 给出时是 EPUB：按 Markdown 标题层级（见 MarkdownNormalizer）；<!-- page --> 是正文文件的分界，
    不是分页，所以不去页眉页脚、不接跨页段落。furniture 是判断版面元素（侧边导航栏等）的函数（见 layout），可无。"""
    raw = split_blocks(md)
    paged = chapter_level is None
    # 一半以上的页面都出现的短块是页眉页脚里的版式文字（如密级标记「PUBLIC」）
    pages = sum(bool(PAGE_MARK.match(b)) for b in raw)
    # 较长的单行（如每隔一页印一次的页脚、版权行）原样重复这么多次，也只能是版式文字
    counts = collections.Counter(b for b in raw if len(b) <= 150 and "\n" not in b and not b.startswith(LIST_START))
    boiler = {b for b, n in counts.items() if paged and pages >= 20 and n >= (pages / 2 if len(b) <= 40 else pages / 4)}
    raw = [b for b in raw if b not in boiler and not (furniture and not PAGE_MARK.match(b) and furniture(b))]
    raw = join_roman_chapter_numbers(raw)
    if paged:
        raw = drop_early_running_headers(drop_repeated_page_tops(raw) if pages >= 20 else raw)
    if not paged:
        normalize = MarkdownNormalizer(chapter_level)
    else:
        normalize = OutlineNormalizer(outline, chapter_words) if outline else Normalizer(chapter_words)
    blocks, after_page_break = [], False
    for block in raw:
        if PAGE_MARK.match(block):
            after_page_break = paged
            if outline_pages and outline:
                normalize.page = int(re.search(r"\d+", block).group())
            continue
        block = normalize(block)
        if block is None:
            continue
        block = FOOTNOTE_MARK.sub(r"\1<sup>\2</sup>\3", block)
        fenced = FENCED_LINE.match(block)
        if fenced and is_prose(fenced.group(1)) and SENTENCE_END.search(fenced.group(1)):
            block = fenced.group(1)  # MinerU 把整句正文（如提示框「Note …」）误包成了代码块
        block = re.sub(rf"^#+ ?{BULLET} ?", "- **", block)  # 带方块符号的小标题其实是列表项
        if block.startswith("- **") and "**" not in block[4:]:
            block += "**"
        if LATEX_TEXT.match(block):
            block = latex_to_text(block)
        prev = blocks[-1] if blocks else ""
        # 没包进代码块的代码行只出现在 PDF 里（跨页、版面识别漏掉）；EPUB 的代码块本来就完整
        if paged and prev.startswith("```") and (
                is_code_line(block)
                or (after_page_break and block.startswith("```"))):
            # 代码续行（或跨页拆成两段的代码块）并回上一个代码块
            body = block.split("\n", 1)[1].rsplit("```", 1)[0] if block.startswith("```") else plain_code(block) + "\n"
            blocks[-1] = prev.rstrip()[:-3].rstrip("\n") + "\n" + body + "```"
        elif paged and is_code_line(block):
            blocks.append(f"```\n{plain_code(block)}\n```")
        elif LIST_TITLE.fullmatch(prev) and not block.startswith(NOT_LIST_BODY):
            blocks[-1] = f"{prev}\n\n    {block}"  # 列表小标题和它的说明合成一个列表项
        elif after_page_break and (target := _before_footnotes(blocks)) is not None and _continues(blocks[target], block):
            # 页底脚注夹在被分页截断的段落中间：续文接回脚注前的正文，脚注留在段后
            text = blocks[target]
            blocks[target] = text[:-1] + block if text.endswith("-") else text + " " + block
        elif paged and (target := _split_sentence(blocks, block)) is not None:
            text = blocks[target]
            blocks[target] = text[:-1] + block if text.endswith("-") else text + " " + block
        elif (
            after_page_break and prev
            and not prev.startswith(("#", "![", "|", "```"))
            and not LIST_TITLE.fullmatch(prev)
            and not CAPTION.match(prev)  # 页底的图注
            and not block.startswith(LIST_START + ("```",))
            and not SENTENCE_END.search(prev)
        ):
            # 上一段没以句末标点结束就视为被分页截断（德语名词大写，不能靠首字母判断）
            blocks[-1] = prev[:-1] + block if prev.endswith("-") else prev + " " + block
        else:
            blocks.append(block)
        after_page_break = False
    # 「Note」「Procedure」这类小标题，MinerU 时而标成标题时而当正文：多数是标题的就统一成标题
    minor = collections.Counter(b[5:] for b in blocks if b.startswith("#### "))
    return [f"#### {b}" if len(b) <= 30 and minor[b] >= 5 else b for b in blocks]
