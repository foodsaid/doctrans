"""译后统一术语：同一个原文词组在全书有几种译法时（「更改请求 / 变更请求」），换成用得最多的那种，不重译。

- mixed() 从已有译文里统计出混用的词组，质检报告每次都列出来。
- doctrans terms 请模型逐条核对（只判断是不是同一个意思，不翻译），把结果写成输出目录的 terms.csv（列 source,target,variants，可以手改），并在 qa/terms.md 里预览每处改动。
- 有 terms.csv 时，每次输出都按它替换。只改原文里确实有这个词组的段落，翻译缓存不变，删掉 terms.csv 就恢复。

只报拿得准的：几种译法都几乎只跟着这个词组出现，而且长度相近、有相同的字。「dimension」译成「维度」和「尺寸」是两个意思，不算混用。"""
import collections
import csv
import difflib
import functools
import json
import re
from dataclasses import dataclass

FILE = "terms.csv"
HAN = re.compile(r"[一-鿿]+")
HTML_TAG = re.compile(r"<[^>\n]+>")
WORD = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
STOP = set("""a an the and or but nor so if then than that this these those there here it its they them their he she his her you your we our i my
is are was were be been being am do does did done has have had having can could will would shall should may might must not no
of to in on at by for from with without into onto over under between through during before after about as per via up out off
which who whom whose what when where why how all any each every both either neither some such same other another more most less few many much
only also just very too even still yet already again once new following using used use based see shown figure table chapter section page
der die das den dem des ein eine einen einem einer eines und oder aber nicht kein keine ist sind war waren sein wird werden wurde wurden
hat haben hatte kann können muss müssen soll sollen darf im in am an auf aus bei mit nach von vom zu zum zur über unter für durch gegen ohne um
als wie wenn dass ob auch nur noch schon sich es er sie wir ihr man diese dieser dieses diesen diesem jede jeder jedes alle abb abbildung kapitel
one two three four five six seven eight nine ten first second third eins zwei drei vier erste zweite""".split())
SKIP = re.compile(r"```.*?```|`[^`\n]*`|\$[^$\n]*\$|\]\([^)]*\)|https?://[^\s一-鿿]+", re.S)

MAX_WORDS = 3            # 词组最多几个词
MIN_PARAGRAPHS = 20      # 出现在这么多段里才统计：太少看不出哪种译法是主流
MIN_MAIN, MIN_VARIANT = 0.4, 0.05  # 主要译法、混用译法各要占到的段落比例
MIN_VARIANT_PARAGRAPHS = 3
SPECIFIC = 0.85          # 这种译法出现的段落里，原文有这个词组的比例：低了说明它是别的词的译法
MAX_VARIANTS = 3
MAX_NEIGHBOUR = 0.7      # 左边（或右边）总是同一个字：切断了词（「程类型」左边总是「流」）
# 虚词开头或结尾的是半截短语（「的可用产能」「订单中」），不是术语。「更、要、需、对、可」不能列：更改、要素、需求、对象、可用
NOT_FIRST = set("的了着与或及为是把被您你我他她它们这那该此")
NOT_LAST = set("的了着和与或及并在为是将把被从由到对以您你我他她它们这那该此其各每中里")


@dataclass(frozen=True)
class Mixed:
    source: str
    target: str
    variants: tuple    # ((译法, 段落数), …)
    paragraphs: int    # 原文有这个词组的段落数
    main: int          # 用主要译法的段落数

SYSTEM = """You check terminology consistency in the Simplified Chinese translation of a {source_lang} book{domain}.
Each item has a source term and two translated passages, A and B, each with its source.
For each item return:
- "a": the exact Chinese words in translation A that render the term, copied character by character: the term only, no neighbouring words
- "b": the same for translation B
- "same": true only if the term means the same thing in both passages, and a and b are two names for one concept, so that using a in passage B would be correct. false if the meanings differ, if one of them is more specific, or if the term is an ordinary word rather than a technical term, UI name or business term.
Reply ONLY with a JSON array: [{{"i": <index>, "a": "...", "b": "...", "same": true}}]"""
BATCH = 8
WINDOW = 160             # 给模型看的上下文，每边多少个字符


def _words(text):
    return [w.lower() for w in WORD.findall(HTML_TAG.sub(" ", SKIP.sub(" ", text)))]


def _singular(phrase):
    """「change requests」和「change request」算一个词组。"""
    if phrase.endswith(("sses", "xes", "ches", "shes")):
        return phrase[:-2]
    if phrase.endswith("ies") and not phrase.endswith(("series", "species")):
        return phrase[:-3] + "y"
    return phrase if phrase.endswith("series") else re.sub(r"(?<=[a-z]{3})(?<![sui])s$", "", phrase)


def _phrases(text):
    words = _words(text)
    return {_singular(" ".join(words[i:i + n])) for n in range(1, MAX_WORDS + 1) for i in range(len(words) - n + 1)
            if not STOP & set(words[i:i + n]) and len(words[i]) > 2}


def _grams(text):
    runs = HAN.findall(SKIP.sub(" ", text))
    return {run[i:i + n] for run in runs for n in range(2, 9) for i in range(len(run) - n + 1)}


def _whole_word(text):
    """返回判断函数：g 在译文里是不是一个完整的词，两边接的字不总是同一个。"""
    @functools.cache
    def check(g):
        if g[0] in NOT_FIRST or g[-1] in NOT_LAST:
            return False
        left, right, n = collections.Counter(), collections.Counter(), 0
        at = text.find(g)
        while at >= 0 and n < 400:
            n += 1
            left[text[at - 1]] += 1
            right[text[at + len(g)]] += 1
            at = text.find(g, at + 1)
        return all(count <= MAX_NEIGHBOUR * n for side in (left, right) for ch, count in side.items() if HAN.match(ch))
    return check


def _best(paragraphs, grams, totals, inside, accept, at_least):
    """paragraphs 里最能代表这个词组的译法：既常见，又几乎只跟着它出现；分数一样取长的。返回 (译法, 段落数) 或 None。"""
    counts = collections.Counter(g for i in paragraphs for g in grams[i])
    scored = []
    for g, n in counts.items():
        if n < at_least:
            continue
        specific = inside(g) / totals[g]
        if specific >= SPECIFIC:
            cover = n / len(paragraphs)
            scored.append((round(2 * cover * specific / (cover + specific), 3), len(g), g, n))
    return next(((g, n) for _, _, g, n in sorted(scored, reverse=True) if accept(g)), None)


def alike(a, b):
    """像是同一个词的两种译法：长度差不超过一个字，有一半以上的字相同（取短的），互相不包含，也不只是语序不同。"""
    shared = sum((collections.Counter(a) & collections.Counter(b)).values())
    return a not in b and b not in a and sorted(a) != sorted(b) and abs(len(a) - len(b)) <= 1 and shared * 2 >= min(len(a), len(b))


def fits(phrase, a, b):
    """单个词多义，要求更严：两种译法都是两三个字、一样长（「上传 / 上载」），否则多半是不同的东西（「处理人员 / 处理器」）。"""
    return alike(a, b) and (" " in phrase or len(a) == len(b) <= 3)


def mixed(blocks, zh, glossary=()):
    """全书混用的译法，按涉及段落从多到少排。术语表里有的词以术语表的译法为主。"""
    pairs = [(s, z) for s, z in zip(blocks, zh) if s != z and HAN.search(z) and not s.startswith(("```", "!["))]
    where = collections.defaultdict(set)
    for i, (s, _) in enumerate(pairs):
        for phrase in _phrases(s):
            where[phrase].add(i)
    where = {p: ids for p, ids in where.items() if len(ids) >= MIN_PARAGRAPHS and len(ids) <= len(pairs) / 2}
    grams = [_grams(z) for _, z in pairs]
    postings = collections.defaultdict(set)
    for i, gs in enumerate(grams):
        for g in gs:
            postings[g].add(i)
    postings = {g: ids for g, ids in postings.items() if len(ids) >= MIN_VARIANT_PARAGRAPHS}
    grams = [[g for g in gs if g in postings] for gs in grams]
    totals = {g: len(ids) for g, ids in postings.items()}
    whole = _whole_word("\n" + "\n".join(SKIP.sub(" ", z) for _, z in pairs) + "\n")
    fixed = {_singular(s.lower()): t for s, t in glossary if s != t}
    found = []
    for phrase, ids in sorted(where.items(), key=lambda kv: (kv[0].count(" "), -len(kv[1]))):
        inside = functools.cache(lambda g, ids=ids: len(postings[g] & ids))
        target = fixed.get(phrase)
        if target in postings:
            main = inside(target)
        elif target:
            continue
        else:
            best = _best(ids, grams, totals, inside, whole, MIN_MAIN * len(ids))
            if not best:
                continue
            target, main = best
        rest, variants = ids - postings[target], []
        while len(variants) < MAX_VARIANTS:
            least = max(MIN_VARIANT_PARAGRAPHS, MIN_VARIANT * len(ids))
            best = len(rest) >= least and _best(rest, grams, totals, inside, lambda g, phrase=phrase, target=target: fits(phrase, g, target) and whole(g), least)
            if not best:
                break
            variants.append(best)
            rest = rest - postings[best[0]]
        if variants:
            found.append(Mixed(phrase, target, tuple(variants), len(ids), main))
    return sorted(_without_longer(found), key=lambda m: -sum(n for _, n in m.variants))


def _without_longer(found):
    """「change request type」的混用已经由「change request」解决：只留短的那条。"""
    kept = []
    for m in found:
        for short in kept:
            if f" {short.source} " in f" {m.source} ":
                left = [v for v, _ in m.variants if functools.reduce(lambda t, s: t.replace(s, short.target), [v for v, _ in short.variants], v) != m.target]
                if not left:
                    break
        else:
            kept.append(m)
    return kept


def schema(count):
    text = {"type": "string"}
    return {"type": "json_schema", "json_schema": {"name": "terms", "strict": True, "schema": {
        "type": "array", "minItems": count, "maxItems": count,
        "items": {"type": "object", "properties": {"i": {"type": "integer"}, "a": text, "b": text, "same": {"type": "boolean"}},
                  "required": ["i", "a", "b", "same"], "additionalProperties": False}}}}


@functools.cache
def source_pattern(phrase):
    """原文里的词组：不分大小写，单复数都算，中间可以换行。"""
    words = r"[\s*_]+".join(map(re.escape, phrase.split()))
    words = f"{words[:-1]}(?:y|ies)" if words.endswith("y") else f"{words}(?:e?s)?"
    return re.compile(rf"(?<![^\W_]){words}(?![^\W_])", re.I)


def _around(text, start, end):
    return ("…" if start > WINDOW else "") + text[max(0, start - WINDOW):end + WINDOW] + ("…" if end + WINDOW < len(text) else "")


def _example(pairs, phrase, word, avoid):
    """原文有 phrase、译文有 word 而没有 avoid 的最短一段，截出前后文。"""
    fit = [(s, z) for s, z in pairs if word in z and not any(a in z for a in avoid) and source_pattern(phrase).search(s)]
    if not fit:
        return None
    s, z = min(fit, key=lambda p: (len(p[0]) < 60, len(p[0])))
    m, at = source_pattern(phrase).search(s), z.find(word)
    return _around(s, *m.span()), _around(z, at, at + len(word))


def confirm(found, blocks, zh, ask, log=lambda m: None, glossary=()):
    """请模型逐条核对：从例句里原样抄出两种译法，并判断是不是同一个意思。抄出来的词由代码核对、重新计数。
    ask(user, count) 返回模型的 JSON。答不上来的那几条不采用。"""
    pairs = [(s, z) for s, z in zip(blocks, zh) if s != z]
    items = []
    for m in found:
        for variant, _ in m.variants:
            a = _example(pairs, m.source, m.target, [v for v, _ in m.variants])
            b = _example(pairs, m.source, variant, [m.target])
            if a and b:
                items.append((m.source, a, b))
    names = collections.defaultdict(collections.Counter)
    for k in range(0, len(items), BATCH):
        part = items[k:k + BATCH]
        user = json.dumps([{"i": i, "term": t, "source_a": a[0], "translation_a": a[1], "source_b": b[0], "translation_b": b[1]}
                           for i, (t, a, b) in enumerate(part)], ensure_ascii=False)
        try:
            answers = {int(x["i"]): x for x in ask(user, len(part))}
        except (ValueError, KeyError, TypeError) as e:
            log(f"  {len(part)} 个词没核对成（{e}），这次不列")
            continue
        for i, (t, a, b) in enumerate(part):
            x = answers.get(i) or {}
            one, two = str(x.get("a", "")).strip(), str(x.get("b", "")).strip()
            if x.get("same") is True and one in a[1] and two in b[1] and HAN.fullmatch(one) and HAN.fullmatch(two) and fits(t, one, two):
                names[t].update((one, two))
    fixed = {_singular(s.lower()): t for s, t in glossary}
    out = []
    for phrase, words in names.items():
        inside = [z for s, z in pairs if source_pattern(phrase).search(s)]
        count = {w: sum(w in z for z in inside) for w in words}
        target = fixed.get(phrase) or max(count, key=lambda w: (count[w], w))
        variants = tuple(sorted(((w, n) for w, n in count.items() if w != target and fits(phrase, w, target)), key=lambda v: -v[1]))
        if variants:
            out.append(Mixed(phrase, target, variants, len(inside), count.get(target, 0)))
    return sorted(_without_longer(sorted(out, key=lambda m: len(m.source.split()))), key=lambda m: -sum(n for _, n in m.variants))


def read(path):
    """terms.csv → [(词组, 译法, [混用译法])]；手改坏的行（缺列、译法为空）跳过。"""
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        rows = [(*((r.get(k) or "").strip() for k in ("source", "target")), (r.get("variants") or "").split("|")) for r in csv.DictReader(f)]
    return [(s, t, vs) for s, t, vs in ((s, t, [v.strip() for v in vs if v.strip() and v.strip() != t]) for s, t, vs in rows) if s and t and vs]


def write(path, found):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target", "variants"])
        w.writerows((m.source, m.target, "|".join(v for v, _ in m.variants)) for m in found)


def build(cfg, blocks, zh, glossary, ask, log):
    """doctrans terms：生成 terms.csv（已有就照用，可能手改过），写出预览 qa/terms.md。返回一句话结果。"""
    path, single = cfg.output / FILE, []
    if path.exists():
        log(f"用现有的 {path.name}（想重新找，先删掉它）")
    else:
        found = mixed(blocks, zh, glossary)
        single = [m for m in found if " " not in m.source]
        found = [m for m in found if " " in m.source]
        log(f"疑似混用的词组 {len(found)} 个，请模型逐条核对")
        write(path, confirm(found, blocks, zh, ask, log, glossary))
    table = read(path)
    changed = []
    for a, b in zip(zh, apply(blocks, zh, table)):
        if a != b:
            changed.append((a, b))
    lines = [f"# 术语统一预览：{cfg.name}", "",
             f"{len(table)} 个词组，涉及 {len(changed)} 段。还没有改成品：核对 {FILE}，不想改的行删掉、译法不对的改 target，再运行 doctrans render。", ""]
    lines += [f"- {s}：{'、'.join(vs)} → **{t}**" for s, t, vs in table] + [""]
    if single:
        lines += ["## 单个词（多半一词多义，没放进表里；确实该统一的自己加一行）", ""]
        lines += [f"- {m.source}：{m.target} {m.main} 段，{'，'.join(f'{v} {n} 段' for v, n in m.variants)}" for m in single] + [""]
    lines += ["## 改动", ""]
    for a, b in changed:
        lines += [f"- {before} → {after}" for before, after in _excerpts(a, b)]
    (cfg.output / "qa").mkdir(parents=True, exist_ok=True)
    (cfg.output / "qa" / "terms.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"{len(table)} 个词组，涉及 {len(changed)} 段"


def _excerpts(a, b):
    """一段里各处改动的前后文，每处一行。"""
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal" and not (out and i1 <= out[-1][1] + 6):
            out.append((i1, i2, j1, j2))
        elif tag != "equal":
            out[-1] = (out[-1][0], i2, out[-1][2], j2)
    clip = lambda t, x, y: " ".join(t[max(0, x - 12):y + 12].split())
    return [(clip(a, i1, i2), clip(b, j1, j2)) for i1, i2, j1, j2 in out]


def _swap(text, words, target):
    """把 text 里的混用译法换成 target。「外向交货单订单」换成「外向交货订单」，不叠成「…订单订单」；
    斜杠并列的（「入库/出库交货单」）是合写，只换一半不通，不动。"""
    out, pos = [], 0
    for m in words.finditer(text):
        if m.start() < pos or m.group() == target or re.search(r"[一-鿿]\s*[/／]\s*$", text[:m.start()]):
            continue
        out += [text[pos:m.start()], target]
        pos = m.end()
        tail = next((target[k:] for k in range(1, len(target) - 1) if text.startswith(target[k:], pos) and not m.group().endswith(target[k:])), "")
        pos += len(tail)
    return "".join(out) + text[pos:]


def apply(blocks, zh, table):
    """把译文里混用的译法换成统一的那种，只改原文里有这个词组的段落；代码、公式、网址不动。table 是 [(词组, 译法, [混用译法])]。"""
    rules = [(source_pattern(s), t, re.compile("|".join(map(re.escape, sorted([t, *vs], key=len, reverse=True))))) for s, t, vs in table if vs]
    out = []
    for src, cn in zip(blocks, zh):
        if src != cn and not cn.startswith(("```", "![")):
            for pattern, target, words in rules:
                used = words.findall(cn)
                times = len(pattern.findall(src))
                # 两种译法都在、又比原文的次数多：多出来的可能是别的词，这段不动
                if times and set(used) - {target} and not (target in used and len(used) > times):
                    pos, parts = 0, []
                    for m in SKIP.finditer(cn):
                        parts += [_swap(cn[pos:m.start()], words, target), m.group()]
                        pos = m.end()
                    cn = "".join(parts) + _swap(cn[pos:], words, target)
        out.append(cn)
    return out
