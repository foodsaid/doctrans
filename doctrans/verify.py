"""译文准确性检查第 1 层（设计见 docs/accuracy-check.md；模型复核和重译见 review.py）。
只用规则，不调模型。逐段核对数字、单位、编号和代码、否定词、漏句，找读起来通顺但意思错了的地方。
宁可漏报，不要误报：报告里大半是假的，就没人看了。阈值是常量，不开放配置，免得为一本书放宽。"""
import collections
import html
import math
import re
from dataclasses import dataclass

from .qa import CJK, HTML_TAG, reference_matter
from .translate import cut_short

NUMBER, UNIT, CODE, NEGATION, OMISSION = "数字", "单位", "编号代码", "否定", "漏译"


@dataclass(frozen=True)
class Finding:
    index: int   # 段号（从 0 起，对应 blocks）
    kind: str
    detail: str  # 给人看的说明，也写进重译请求
    source: str = ""       # 模型复核引用的原句，规则检查没有
    translation: str = ""


LINK = re.compile(r"!?\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\([^)]*\)|https?://[^\s一-鿿，。；：、！？（）「」]+")


def plain(text):
    """去掉标签、链接地址、Markdown 强调和转义，只留读者看到的文字。"""
    text = LINK.sub(lambda m: m.group(1) or " ", text)
    text = html.unescape(HTML_TAG.sub(" ", text))
    return re.sub(r"\\([_*\[\]#$.-])", r"\1", text).replace("**", "").replace("`", " ")


# ---- 数字 ----

_DIGITS = r"\d+(?:[.,’']\d+)*(?:(?<=\d)[  ]\d{3}(?!\d))*"
SCALES = {"thousand": 1e3, "million": 1e6, "billion": 1e9, "trillion": 1e12, "tausend": 1e3, "millionen": 1e6, "mio": 1e6,
          "milliarde": 1e9, "milliarden": 1e9, "mrd": 1e9, "billionen": 1e12, "k": 1e3, "t": 1e3}
SOURCE_NUMBER = re.compile(rf"({_DIGITS})(?:[\s-]*(thousand|million(?:en)?|billion(?:en)?|trillion|tausend|mio|milliarden?|mrd)\b|\s?(k\b|T(?=\s*(?:€|EUR))))?", re.I)
ZH_SCALES = {"十": 10, "百": 100, "千": 1e3, "万": 1e4, "十万": 1e5, "百万": 1e6, "千万": 1e7, "亿": 1e8, "十亿": 1e9,
             "百亿": 1e10, "千亿": 1e11, "万亿": 1e12}
ZH_NUMBER = re.compile(rf"({_DIGITS})\s*(万亿|千亿|百亿|十亿|千万|百万|十万|[十百千万亿])?")
ZH_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"两": 2, "〇": 0}
ZH_SPELLED = re.compile(r"[零〇一二三四五六七八九十百千万亿两]+")
WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                                    "sixteen seventeen eighteen nineteen twenty".split())}
WORDS |= {w: 10 * i for i, w in enumerate("thirty forty fifty sixty seventy eighty ninety hundred".split(), 3)}
WORDS |= {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
          "single": 1, "once": 1, "both": 2, "twice": 2, "double": 2, "pair": 2, "half": 2, "quarter": 4, "dozen": 12, "final": 1, "last": 1,
          "ein": 1, "eine": 1, "einen": 1, "einem": 1, "einer": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7,
          "acht": 8, "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12, "zwanzig": 20, "dreißig": 30, "hundert": 100, "beide": 2, "erste": 1,
          "zweite": 2, "dritte": 3, "vierte": 4}
WORDS |= {w + s: WORDS[w] for w in ("erste", "zweite", "dritte", "vierte") for s in "nrsm"}
WORDS |= {"первый": 1, "первой": 1, "первого": 1, "один": 1, "одного": 1, "одной": 1, "два": 2, "две": 2, "три": 3}
SPELLED_SCALE = re.compile(r"\b([a-zäöüß]+)[\s-]+(thousand|million|billion|trillion|tausend|mio|millionen|mrd|milliarden?)\b")
COMPOUND = re.compile(r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)-(one|two|three|four|five|six|seven|eight|nine)\b")
MONTHS = ("jan", "feb", "mar|mär", "apr", "may|mai", "jun", "jul", "aug", "sep", "oct|okt", "nov", "dec|dez")
MONTHS = tuple(f"{a}|{b}" for a, b in zip(MONTHS, ("янв", "фев", "март", "апр", "ма[йя]", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")))
MONTH_WORDS = [re.compile(rf"(?<![a-zа-я])(?:{m})[a-zäа-я]*\b", re.I) for m in MONTHS]
DECADE = re.compile(r"\b(?:1[6-9]|20)(\d0)(?:s|er)\b", re.I)


def readings(token):
    """一个数字写法可能的值：「300.000」既可能是三十万也可能是 300，两种都算对得上；「2.3.1」按原样比。"""
    if re.search(r"[  ]", token):  # 「t = 2 430 €」：空格也可能只是隔开两个数
        return readings(re.sub(r"[  ]", "", token)) | readings(re.split(r"[  ]", token)[-1])
    token = re.sub(r"[’']", "", token)
    out = {token.lstrip("0") or "0"}
    if re.fullmatch(r"\d+", token):
        out.add(float(token))
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
        out.add(float(re.sub(r"[.,]", "", token)))
    if re.fullmatch(r"\d+[.,]\d+", token):
        out.add(float(token.replace(",", ".")))
    if m := re.fullmatch(r"(\d{1,3}(?:([.,])\d{3})+)([.,])(\d+)", token):
        if m.group(2) != m.group(3):
            out.add(float(re.sub(r"[.,]", "", m.group(1)) + "." + m.group(4)))
    return out


def _scaled(token, factor):
    return {v * factor for v in readings(token) if isinstance(v, float)}


def spelled(word):
    """中文数字的值：「二十四」「八亿」「三百」；逐位写的「二〇二〇」；读不出来返回 None。"""
    if all(c in ZH_DIGITS for c in word):
        return float("".join(str(ZH_DIGITS[c]) for c in word))
    total = section = digit = 0
    for c in word:
        if c in ZH_DIGITS:
            digit = ZH_DIGITS[c]
        elif c in "十百千":
            section, digit = section + (digit or 1) * {"十": 10, "百": 100, "千": 1000}[c], 0
        else:
            total, section, digit = (total + section + digit or 1) * {"万": 1e4, "亿": 1e8}[c], 0, 0
    return float(total + section + digit)


def _same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9)
    return a == b


def _in(values, pool):
    return any(_same(a, b) for a in values for b in pool)


def number_errors(src, zh):
    """返回 (原文有、译文没有的数字, 译文多出来的数字)，都是文中的写法。"""
    src = re.sub(r"(?<=[A-Za-z]\d),(?=\d)", ", ", src)  # 「A4,8.5x11」：逗号隔开的是两个数
    source = [(m.group(0).strip(), _scaled(m.group(1), SCALES[(m.group(2) or m.group(3)).lower()]) | (
        readings(m.group(1)) if m.group(3) else set()) if m.group(2) or m.group(3) else readings(m.group(1)), m.group(1))
        for m in SOURCE_NUMBER.finditer(src)]
    target = [(m.group(0).strip(), _scaled(m.group(1), ZH_SCALES[m.group(2)]) | readings(m.group(1))
               if m.group(2) else readings(m.group(1)), m.group(1)) for m in ZH_NUMBER.finditer(zh)]
    in_zh = {v for _, values, _ in target for v in values}
    in_zh |= {v for m in ZH_SPELLED.finditer(zh) if (v := spelled(m.group())) is not None}
    in_zh |= {2.0} if re.search("[双两倍]", zh) else set()
    in_zh |= {1.0} if re.search("[首单每]|上一|下一", zh) else set()
    in_src = {v for _, values, _ in source for v in values}
    pairs = re.compile(r"\d{1,2},\d{1,2}")  # 「步骤 1,2」：可能是小数，也可能是两个编号
    in_zh |= {float(p) for *_, token in target if pairs.fullmatch(token) for p in token.split(",")}
    in_src |= {values_ for *_, token in target if pairs.fullmatch(token) and all(_in({float(p)}, in_src) for p in token.split(","))
               for values_ in readings(token)}
    covid = re.search(r"covid-?\s?19", src, re.I) is not None  # 译成「新冠」就没有 19 了
    words = {w.lower() for w in re.findall(r"[^\W\d_]+", src)}
    in_src |= {float(v) for w, v in WORDS.items() if w in words}
    in_src |= {WORDS[a] * SCALES[b] for a, b in SPELLED_SCALE.findall(src.lower()) if a in WORDS}
    in_src |= {float(WORDS[a] + WORDS[b]) for a, b in COMPOUND.findall(src.lower())}
    in_src |= {float(i) for i, pattern in enumerate(MONTH_WORDS, 1) if pattern.search(src)}
    decades = {float(d) for d in DECADE.findall(src)}
    if decades:  # 1980s = 20 世纪 80 年代
        in_src |= decades | {float(int(m.group()[:2]) + 1) for m in DECADE.finditer(src)}
        in_zh |= {float(m.group()[:4]) for m in DECADE.finditer(src) if _in({float(m.group(1))}, in_zh)}
    if covid:
        in_src |= {2019.0}  # 2019 冠状病毒病
    if re.search(r"\bcentury|\bhalf\b|\bhalb", src, re.I):
        in_src |= {0.5, 50.0}

    def parts_found(token, pool):  # 日期「28.06.2023」写成「2023 年 6 月 28 日」
        parts = re.split(r"[.,]", token)
        if len(parts) == 3 and any(sorted(parts) == sorted(re.split(r"[.,]", other)) for _, _, other in target):
            return True  # 只是年月日换了顺序：2023.06.28
        return len(parts) > 1 and all(p.isdigit() and _in({float(p)}, pool) for p in parts) and "月" in zh

    lost = [shown for shown, values, token in source if not (covid and token == "19") and not _in(values, in_zh) and not parts_found(token, in_zh)]
    dates = {float(p) for _, _, token in source for p in re.split(r"[.,]", token) if p.isdigit()} if "月" in zh else set()
    reordered = [sorted(re.split(r"[.,]", token)) for _, _, token in source if len(re.split(r"[.,]", token)) == 3]
    extra = [shown for shown, values, token in target if not _in(values, in_src | dates)
             and sorted(re.split(r"[.,]", token)) not in reordered]
    return list(dict.fromkeys(lost)), list(dict.fromkeys(extra))


# ---- 单位 ----

UNITS = {  # 原文写法 → 译文里算对的写法
    r"mm|millimet(?:er|re)s?": "mm|毫米", r"cm|centimet(?:er|re)s?": "cm|厘米|公分", r"km|kilomet(?:er|re)s?": "km|公里|千米",
    r"kg|kilograms?": "kg|公斤|千克", r"mg|milligrams?": "mg|毫克", r"°\s?C|degrees Celsius": "°\\s?C|℃|摄氏", r"°\s?F": "°\\s?F|℉|华氏",
    r"%|percent|per cent|Prozent": "%|％|百分", r"mV": "mV|毫伏", r"kV": "kV|千伏", r"V|volts?": "V|伏", r"mA": "mA|毫安",
    r"kW": "kW|千瓦", r"MW": "MW|兆瓦", r"kHz": "kHz|千赫", r"MHz": "MHz|兆赫", r"GHz": "GHz|吉赫", r"Hz": "Hz|赫",
    r"kPa": "kPa|千帕", r"MPa": "MPa|兆帕", r"psi": "psi|磅", r"rpm": "rpm|转|r/min", r"KB": "KB|千字节", r"MB": "MB|兆",
    r"GB": "GB|千兆", r"TB": "TB|太字节", r"miles?": "英里|哩|mile", r"feet|ft": "英尺|ft|feet", r"inch(?:es)?": "英寸|吋|inch|″|\"",
    r"pounds?|lbs?": "磅|英镑|lb", r"hours?|Stunden?": "时|钟头|\\bh\\b", r"minutes?|Minuten?": "分|min", r"seconds?|Sekunden?": "秒|\\bs\\b",
    r"days?|Tagen?": "天|日", r"weeks?|Wochen?": "周|星期", r"months?|Monaten?": "月", r"years?|Jahren?": "年|岁|周年",
}
UNIT_PATTERNS = [(re.compile(rf"\d[ -]?({unit})(?![\w°])"), re.compile(zh)) for unit, zh in UNITS.items()]


def unit_errors(src, zh):
    out = []
    for pattern, accepted in UNIT_PATTERNS:
        m = pattern.search(src)
        if m and not accepted.search(zh):
            out.append(m.group(0))
    return out


# ---- 编号、代码 ----

TOKEN = re.compile(r"(?<![\w/.-])[A-Za-z][\w/-]*\w(?![\w/])")


def code_errors(src, zh):
    """带下划线，或大写字母加数字的词（CONN_4、BD9S）要原样出现；连着普通词的（Line-1、Germany/07）可以译，不查。"""
    squeeze = lambda t: re.sub(r"[\s_/-]", "", t).lower()
    flat = squeeze(zh)
    out = []
    for token in dict.fromkeys(TOKEN.findall(src)):
        if re.fullmatch(r"(?:Q[1-4]|H[12])(?:[/-]?\d+)?", token) and re.search("季度|半年", zh):
            continue
        if token.upper().startswith("COVID") or re.fullmatch(r"[A-ZÄÖÜ]?[a-zäöüß]{2,}\d+|WS\d+/\d+", token):
            continue  # Teil1、Fall1：普通词和数字粘在一起
        coded = "_" in token.strip("_") or (re.search(r"\d", token) and re.search(r"[A-Z]", token))
        if coded and not re.search(r"(?:^|[-/])[A-Za-z]?[a-z]{3,}(?:$|[-/])", token) and squeeze(token) not in flat:
            out.append(token)
    return out


# ---- 否定 ----

NEGATIVE = re.compile(r"\b(?:not|never|cannot|without|neither|nor|no longer|nicht|kein\w*|ohne|niemals|weder)\b|n[’']t\b", re.I)
NOT_NEGATIVE = re.compile(r"last,? but not (?:the )?least|not only|with or without|(?:whether|if|or) (?:or )?not|not null|then not\b|why not"
                          r"|(?:don[’']t|do not) (?:worry|forget)|not to mention|nicht nur|nicht zuletzt|ob oder nicht|(?:doesn|don|isn|won|can)[’']t only", re.I)
ZH_NEGATIVE = re.compile(r"[不无没未非勿别莫否免]|禁止|避免|防止|缺|除|仅|只|才|而是|拒绝|失败|有限|之外|很少|难以|以外|空")


LABEL = re.compile(r"<[^<>]{1,40}>|[„“\"»«][^„“”\"»«]{1,40}[“”\"«»]")  # <Not Assigned>、“No Priority”：界面名称，不是句子里的否定


def negation_lost(src, zh):
    m = NEGATIVE.search(NOT_NEGATIVE.sub(" ", LABEL.sub(" ", src)))
    return m.group(0) if m and not ZH_NEGATIVE.search(zh) else None


# ---- 漏句 ----

SOURCE_STOP = re.compile(r"(?<!\d)[.!?](?=[\"”’»)]*\s+[A-ZÀ-Ü(“„\"«]|[\"”’»)]*\s*$)")
ABBREVIATION = re.compile(r"\b(?:e\.g|i\.e|incl|[Cc]hg|[Dd]et|[Ii]mpl|[Dd]esc|[Rr]eq|[Mm]at|[Oo]rg|[Qq]ty|w|z|bzgl|inkl|sog|etc|vs|Fig|Figs|Eq|Sect|No|Dr|Mr|Mrs|al|Inc|Ltd|z\.\s?B|d\.\s?h|bzw|ca|Nr|vgl|Abb|Tab|usw)\.|\b[A-Z]\.")
ZH_STOP = re.compile(r"[。！？]+")
CITATION = re.compile(r"\bdoi\b|\bpp\. |et al|\bVol\.|ISBN|[A-Z][\w-]+, [A-Z]\.")
SHORT_WITH_FEWER = 0.85   # 句子数变少，且长度低于全书中位数的这个比例
SHORT_ALONE = 0.6         # 句子数没变，但短得多
DEFAULT_RATIO = 1.75      # 段落太少、算不出全书中位数时用


def sentences(text, chinese=False):
    text = re.sub(r"^(?:[A-Za-z]|\d+)[.)]\s", "", text.strip())  # 「b. 」是编号，不是一句
    if chinese:
        return len(ZH_STOP.findall(text)) or 1
    return len(SOURCE_STOP.findall(ABBREVIATION.sub("", text))) or 1


def fewer_sentences(src, zh):
    src = plain(src).strip()
    return not CITATION.search(src) and len(src.split()) >= 15 and sentences(plain(zh), chinese=True) < sentences(src)


def length(zh):
    return len(CJK.findall(zh)) + 1.7 * len(re.findall(r"[A-Za-z0-9][\w./:-]*", zh))


def usual_ratio(pairs):
    ratios = sorted(length(zh) / words for src, zh in pairs if (words := len(src.split())) >= 25)
    return ratios[len(ratios) // 2] if len(ratios) >= 30 else DEFAULT_RATIO


def omission(src, zh, usual):
    words = len(src.split())
    if CITATION.search(src):
        return None
    before, after = sentences(src), sentences(zh, chinese=True)
    share = length(zh) / words / usual if words else 1
    if before >= 2 and after < before and words >= 15:
        if share < SHORT_WITH_FEWER or (re.match(r"[a-zà-ÿ]{2,}", src) and share < 1.2):  # 从半句开始的段落，那半句最容易被跳过
            return f"原文 {before} 句，译文 {after} 句，长度约为正常的 {share:.0%}"
    if words >= 25 and share < SHORT_ALONE:
        return f"译文长度只有正常的 {share:.0%}"
    return None


# ---- 汇总 ----

def comparable(src, zh):
    """这段值不值得查：代码、图片、公式、保留原文的和书目不查。"""
    return not (src.startswith(("```", "![", "$$")) or src.strip() == zh.strip() or reference_matter(src)
                or not CJK.search(zh) or len(src) > 20000)


def is_table(src):
    return src.startswith("|") or "<table" in src


def check_pair(index, src, zh, usual):
    """一段的全部规则。"""
    table = is_table(src)
    raw_src, raw_zh = src, html.unescape(zh)  # 断尾和代码看原文字：去掉网址后结尾会变，<X_TRACE> 会被当成标签去掉
    src, zh = plain(src).strip(), plain(zh).strip()
    found = []
    lost, extra = number_errors(src, zh)
    if lost:
        found.append(Finding(index, NUMBER, f"原文的 {'、'.join(lost[:6])} 在译文里没有" + (f"，译文多出 {'、'.join(extra[:6])}" if extra else "")))
    elif extra:
        found.append(Finding(index, NUMBER, f"译文多出 {'、'.join(extra[:6])}"))
    if table:
        return found
    if units := unit_errors(src, zh):
        found.append(Finding(index, UNIT, f"原文的 {'、'.join(units[:6])}，译文里没有对应的单位"))
    if codes := code_errors(src, zh + " " + raw_zh):
        found.append(Finding(index, CODE, f"原文的 {'、'.join(codes[:6])} 没有原样出现在译文里"))
    if word := negation_lost(src, zh):
        found.append(Finding(index, NEGATION, f"原文有否定（{word}），译文没有否定的意思"))
    if cut_short(raw_src, raw_zh):
        found.append(Finding(index, OMISSION, f"译文没写完就断了，停在「…{zh[-12:]}」"))
    elif reason := omission(src, zh, usual):
        found.append(Finding(index, OMISSION, reason))
    return found


def usual_of(blocks, zh):
    """全书译文长度和原文词数之比的中位数。"""
    return usual_ratio([(plain(s), plain(z)) for s, z in zip(blocks, zh) if comparable(s, z) and not is_table(s)])


def check(blocks, zh):
    """全书的规则检查，返回 (Finding 列表, 查了多少段)。"""
    pairs = [(i, s, z) for i, (s, z) in enumerate(zip(blocks, zh)) if comparable(s, z)]
    usual = usual_of(blocks, zh)
    return [f for i, s, z in pairs for f in check_pair(i, s, z, usual)], len(pairs)


def summary(findings):
    counts = collections.Counter(f.kind for f in findings)
    return "，".join(f"{kind} {n}" for kind, n in counts.most_common()) or "没有发现"


def section_names(zh):
    """每段所在的小节（前面最近的标题），报告里帮人定位。"""
    out, current = [], ""
    for block in zh:
        if block.startswith("#"):
            current = plain(block.split("\n", 1)[0]).lstrip("# ").strip()
        out.append(current)
    return out


def excerpt(text, limit=220):
    text = " ".join(plain(text).split())
    return text if len(text) <= limit else text[:limit] + "…"


def write_report(cfg, blocks, zh, findings, checked, review=None, fixes=()):
    """qa/accuracy.md。review 是 review.Review（没做模型复核时为 None），fixes 是已替换的 review.Fix。返回一行汇总。"""
    qa_dir = cfg.output / "qa"
    qa_dir.mkdir(exist_ok=True)
    sections = section_names(zh)
    by_block = collections.defaultdict(list)
    for f in findings:
        by_block[f.index].append(f)
    head = f"要核对 {len(by_block)} 段（{summary(findings)}）"
    lines = [f"# 译文准确性：{cfg.name}", "", f"- {head}",
             f"- 规则查了 {checked} 段：数字、单位、编号代码、否定词、漏句"]
    if review is None:
        lines.append("- 没有做模型复核：意思译反、主语弄错、只丢一个「不」字这类错误，规则大多查不出")
    else:
        lines.append(f"- 模型（{review.model}）复核了 {review.checked} 段：上面标出的，和带否定、限制、警告的；"
                     f"没查成 {len(review.failed)} 段；其余段落没有复核")
    if fixes:
        lines.append(f"- 已自动改正 {len(fixes)} 段，见文末，请核对")
    lines += ["- 查不出全部错误，重要的内容仍要对照原文", ""]
    if by_block:
        lines += ["## 要核对的段落", ""]
    for index, items in sorted(by_block.items()):
        lines.append(f"### 第 {index + 1} 段" + (f"（{sections[index]}）" if sections[index] else ""))
        lines.append("")
        for f in items:
            quote = "".join(f"；{name}「{excerpt(q, 120)}」" for name, q in (("原文", f.source), ("译文", f.translation)) if q)
            lines.append(f"- **{f.kind}**：{f.detail}{quote}")
        lines += ["", f"> 原文：{excerpt(blocks[index])}", ">", f"> 译文：{excerpt(zh[index])}", ""]
    if review is not None and review.failed:
        lines += ["## 模型没查成的段落", "", "、".join(f"第 {i + 1} 段" for i in review.failed[:100]), ""]
    if fixes:
        lines += ["## 已自动改正的段落", ""]
        for fix in fixes:
            lines += [f"### 第 {fix.index + 1} 段" + (f"（{sections[fix.index]}）" if sections[fix.index] else ""), "",
                      *(f"- **{f.kind}**：{f.detail}" for f in fix.findings), "", f"> 原文：{excerpt(blocks[fix.index], 600)}", ">",
                      f"> 旧译文：{excerpt(fix.before, 600)}", ">", f"> 新译文：{excerpt(fix.after, 600)}", ""]
    (qa_dir / "accuracy.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return head + (f"，已自动改正 {len(fixes)} 段" if fixes else "")
