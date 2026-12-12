"""人名、地名的统一译法：翻译前从原文里找出反复出现的专名，一次性请模型译好，存成这本书的 names.csv
（列 source,target，和术语表同格式，可以手改），之后每批翻译都带上这一批里出现的专名。
分批翻译时模型各批各译，同一个人会出现几种译名；一次性译好再强制使用，全书就一致了。"""
import collections
import csv
import json
import re

TITLES = r"(?:Mr|Mrs|Ms|Dr|St|Mme|Mlle|M)\.|Miss|Lady|Lord|Sir|Madame|Monsieur|Colonel|Captain|Professor"
ABBREVIATED = r"(?:Mr|Mrs|Ms|Dr|St|Mme|Mlle|M)\."
UPPER, LOWER = "A-ZÀ-ÖØ-Þ", "a-zß-öø-ÿĀ-ɏ"  # 拉丁扩展字母（威妥玛拼音的 ŭ、ü 等）算小写一侧
WORD = rf"(?!{ABBREVIATED})[{UPPER}][{LOWER}]*(?:[’'][{LOWER}]+)?[{LOWER}]+(?:-[{UPPER}]?[{LOWER}]+(?:[’'][{LOWER}]+)?)*\b"
# 打头的全大写缩写是产品名的一部分（「SAP Gateway」「SAP Business Suite」）：不带上它，只剩「Gateway」「Suite」，模型会当普通词译掉
ACRONYM = rf"[{UPPER}]{{2,}}\d*"
NAME = re.compile(rf"(?:\b(?:{TITLES})\s+)?(?:\b{ACRONYM}\s+)*\b{WORD}(?:\s+{WORD})*")
FUNCTION_WORDS = {"the", "a", "an", "and", "but", "or", "when", "then", "if", "so", "yet", "as", "at", "in", "on",
                  "of", "to", "for", "with", "by", "from", "after", "before", "while", "well", "oh", "yes", "no",
                  "this", "that", "these", "those", "there", "here", "my", "his", "her", "our", "your", "their"}
# 换行后也算句首：段落之间、被去掉的标题行和页码标记后面；列表项和表格单元格的开头也是
SENTENCE_START = re.compile(r"(?:(?:^|\n)\s*(?:(?:[-*+]|\d{1,3}[.)])\s+)?|\|\s*|[.!?:;]\s*|[\"“‘«„(]\s*|[.!?,][\"”’»]\s+)$")
BOLD = re.compile(r"\*\*[^*\n]{1,80}\*\*")  # 技术书里加粗的多是界面名称（「click **Finish**」），不算句中出现的证据
NOISE = re.compile(r"!\[[^\]]*\]\([^)]*\)|\]\([^)]*\)|<[^>]+>|`[^`]*`|https?://\S+|^#+\s.*$", re.M)  # 图片、链接地址、标签、代码、标题行
NUMBERED_OR_ABBREVIATED = re.compile(r"^(?:\s+(?:\d|[IVXL]+\b)|\.\s*[a-z\d])")  # 「Figure 3」「Section IV」「Cf. infra」「Fig. 2」
# 语言、国籍词：「Greek」在不同上下文里是希腊语、希腊人、希腊的，不统一成一个译法
LANGUAGES = {"English", "French", "Greek", "Latin", "German", "Spanish", "Italian", "Portuguese", "Dutch", "Irish",
             "Scotch", "Scottish", "Welsh", "Hebrew", "Arabic", "Persian", "Chinese", "Japanese", "Russian", "Swedish",
             "Danish", "Norwegian", "Polish", "Turkish", "Sanskrit", "Egyptian", "Roman", "American", "British", "European",
             "Christian", "Jewish", "Catholic", "Protestant"}
TRADEMARK = re.compile(r"\s*[™®]")
# 名词都大写的语言没法靠大小写认专名
NOUNS_CAPITALISED = ("german", "deutsch", "luxembourg")

SYSTEM = """You translate proper names (people, places, titles, institutions) from a {source_lang} book into Simplified Chinese.
Use the standard, established Chinese rendering (well-known translations; otherwise Xinhua transliteration).
Translate titles of address too (e.g. "Mr. Smith" → "史密斯先生"), and keep the surname rendering identical across entries.
Keep product names, brand names and abbreviations unchanged.
Reply ONLY with a JSON array: [{{"i": <index>, "zh": "..."}}]"""


def title_like(block):
    """书名、封面、没标成标题的标题行：短、不以句子标点结尾、实词大多首字母大写（「Rivers, Bridges and Records」）。
    这种行里每个词都大写，会把普通词伪装成专名：计入次数，但不算「在句中出现过」。"""
    line = block.strip()
    words = [w for w in re.findall(rf"[{UPPER}{LOWER}][{LOWER}’']*", line) if len(w) > 3]
    return (len(line) <= 80 and "\n" not in line and not re.search(r"[.!?:;\"”’»]$", line) and len(words) >= 2
            and sum(w[0].isupper() for w in words) >= len(words) * 0.75)


def candidates(blocks, source_lang, min_count=5, limit=300):
    """原文里反复出现的专名：大写开头的词或词组（可带称谓），出现至少 min_count 次，
    而且不只出现在句首（句首的「Well」「The」不算），小写形式也几乎不出现。按出现次数从多到少。"""
    if source_lang.lower().startswith(NOUNS_CAPITALISED):
        return []
    cleaned, titles, pos = [], [], 0
    for block in blocks:
        part = NOISE.sub(" ", block)
        if title_like(block):
            titles.append((pos, pos + len(part)))
        else:
            titles += [(pos + m.start(), pos + m.end()) for m in BOLD.finditer(part)]
        cleaned.append(part)
        pos += len(part) + 1
    text = "\n".join(cleaned)
    in_title = lambda at: any(a <= at < b for a, b in titles)
    lower = collections.Counter(re.findall(rf"\b[{LOWER}]+\b", text))
    upper = collections.Counter(re.findall(rf"\b[{UPPER}][{LOWER}]+\b", text))
    common = lambda w: w.lower() in FUNCTION_WORDS or lower[w.lower()] > upper[w]  # 小写形式比大写还多：普通词
    total, inside, numbered = collections.Counter(), collections.Counter(), collections.Counter()
    for m in NAME.finditer(text):
        name = m.group()
        words = name.split()
        at_start = bool(SENTENCE_START.search(text[max(0, m.start() - 4):m.start()]))
        # 句首把普通词也连进来了（「When Mr. Darcy」「The Bennets」）：去掉打头的普通词。
        # 句中的大写词是专名的一部分（「New York」「Great Britain」），不去
        if at_start and len(words) > 1 and common(words[0]):
            words, at_start = words[1:], False
        name = " ".join(words)
        if name.endswith(".") or not re.search(f"[{LOWER}]", name):
            continue  # 「In ABAP」去掉句首的普通词后只剩缩写：缩写本来就不译
        total[name] += 1
        inside[name] += not at_start and not in_title(m.start())  # 标题式的行里大写不算句中出现的证据
        after = text[m.end():m.end() + 6]
        numbered[name] += bool(NUMBERED_OR_ABBREVIATED.match(after) or (len(name) <= 4 and after.startswith(".")))
    found = []
    for name, n in total.most_common():
        if n < min_count or inside[name] == 0 or numbered[name] * 2 >= n or name in LANGUAGES:
            continue  # 次数不够、只在句首出现、多半跟着编号或是缩写
        if " " not in name and (lower[name.lower()] * 10 > n or name.lower() in FUNCTION_WORDS):
            continue  # 小写形式常见：普通词（「Well」「Spring」）
        found.append(name)
    titled = {w for name in found if re.match(rf"(?:{TITLES})\s", name) for w in name.split()[1:]}
    # 只跟着称谓出现的部分（「Mr. Darcy」里的「Darcy」）单独出现不够多时不单列
    return [n for n in found if n not in titled or total[n] >= min_count * 2][:limit]


def trademarks(blocks, names):
    """后面跟着 ™/® 的名称（「Project Gutenberg™」）：商标照原文写。"""
    text = "\n".join(blocks)
    return [n for n in names if re.search(re.escape(n) + TRADEMARK.pattern, text)]


def load_or_build(cfg, blocks, glossary, ask, log, batch=50):
    """返回这本书的专名表 [(原文, 译文)]。输出目录里已有 names.csv 就照用（可能手改过），不再问模型；
    没有就找专名、请模型译好写进去。术语表里已有的词不重复。ask(system, user, count) 返回模型的 JSON。"""
    path = cfg.output / "names.csv"
    if path.exists():
        with open(path, encoding="utf-8-sig") as f:
            return [(r["source"], r["target"]) for r in csv.DictReader(f) if r.get("source") and r.get("target")]
    known = {s for s, _ in glossary}
    names = [n for n in candidates(blocks, cfg.source_lang) if n not in known]
    marks = trademarks(blocks, names)
    # 商标照原文写，不请模型译；包含商标的长词组（「Project Gutenberg License」）交给正文翻译，不单列
    names = [n for n in names if not any(m in n for m in marks)]
    if not names and not marks:
        return []
    log(f"统一专名译法：{len(names) + len(marks)} 个人名、地名先译一遍，存到 {path.name}（可以手改，下次照用）")
    system = SYSTEM.format(source_lang=cfg.source_lang)
    entries = [(m, m) for m in marks]
    for k in range(0, len(names), batch):
        part = names[k:k + batch]
        user = json.dumps([{"i": i, "src": n} for i, n in enumerate(part)], ensure_ascii=False)
        out = {int(x["i"]): str(x["zh"]).strip() for x in ask(system, user, len(part))}
        # 译成「…的」「…语」的是形容词或语言名，不是专名
        entries += [(n, out[i]) for i, n in enumerate(part) if out.get(i) and not out[i].endswith(("的", "语"))]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target"])
        w.writerows(entries)
    return entries
