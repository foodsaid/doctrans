"""翻译前自动提取术语：从原文里找出反复出现的专业词组，请模型一次性筛选、定好译法，存成这本书的 keyterms.csv
（列 source,target，和术语表同格式，可以手改），之后每批翻译都带上这一批里出现的词。
分批翻译时模型各批各译，「change request」会一会儿是「更改请求」一会儿是「变更请求」；先定好再译，全书就一致了。
人名、地名由 names.py 管；术语表里已有的词以术语表为准。"""
import collections
import csv
import json
import re

from . import terms

FILE = "keyterms.csv"
MIN_PARAGRAPHS = 8   # 出现在这么多段里才提：少了统一不统一看不出来
LIMIT = 160          # 最多提多少个候选
BATCH = 20
NESTED = 0.8         # 短词组有这么大比例是出现在某个更长的词组里：只留长的

SYSTEM = """You are a terminologist preparing a glossary for translating a {source_lang} book{domain} into Simplified Chinese.
Each item is a phrase that recurs in the book, with one sentence it occurs in. For each item return:
- "term": true only if the phrase as given is a complete technical, scientific, product-function or business term that should be translated the same way everywhere in this book. false for ordinary wording, sentence fragments, parts of a longer term, headings, publisher text, and names of people, companies, products or brands.
- "zh": the established Simplified Chinese term used in this field{ui}: the term only, no explanation, no original in parentheses. Use the same Chinese word for the same source word across items.
Reply ONLY with a JSON array: [{{"i": <index>, "term": true, "zh": "..."}}]"""


def supported(source_lang):
    """只做英语。德语术语多是一个复合词，和普通长词分不开，模型筛不干净（实测还把 Kapitalwert 定成「资本预算法」）；
    定错的译法会强制用到全书，比不统一更糟。别的语言没有虚词表，切不出词组。"""
    return source_lang.lower() == "english"


def candidates(blocks, source_lang, limit=LIMIT):
    """反复出现的词组 [(词组, 段落数)]，多的在前。"""
    if not supported(source_lang):
        return []
    seen = collections.Counter()
    for block in dict.fromkeys(blocks):  # 逐字重复的段落（每章的套话）只算一次
        if not block.startswith(("```", "![")):
            seen.update(p for p in terms._phrases(block) if " " in p)
    seen = {p: n for p, n in seen.items() if n >= MIN_PARAGRAPHS and not re.search(r"['’]|\bs\b", p)}
    inside = collections.Counter()
    for long, n in seen.items():
        words = long.split()
        for size in range(1, len(words)):
            for at in range(len(words) - size + 1):
                short = " ".join(words[at:at + size])
                inside[short] = max(inside[short], n)
    kept = [(p, n) for p, n in seen.items() if inside[p] < NESTED * n]
    return sorted(kept, key=lambda kv: (-kv[1], kv[0]))[:limit]


def schema(count):
    return {"type": "json_schema", "json_schema": {"name": "keyterms", "strict": True, "schema": {
        "type": "array", "minItems": count, "maxItems": count,
        "items": {"type": "object", "properties": {"i": {"type": "integer"}, "term": {"type": "boolean"}, "zh": {"type": "string"}},
                  "required": ["i", "term", "zh"], "additionalProperties": False}}}}


def usable(target):
    return bool(re.fullmatch(r"[A-Za-z0-9/+\- ]*[一-鿿][一-鿿A-Za-z0-9/+\- ]*", target)) and 2 <= len(target) <= 16 and not target.endswith("的")


def read(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [(r["source"].strip(), r["target"].strip()) for r in csv.DictReader(f) if r.get("source") and r.get("target")]


def _sentences(blocks, phrase):
    """含这个词组的两句话，给模型看用法：取前后文够长的，两句来自不同段落（只有一段时是同一句）。"""
    pattern, found = terms.source_pattern(phrase), []
    for block in blocks:
        m = pattern.search(block)
        if m and not block.startswith(("```", "|", "<", "#", "![")):
            found.append(" ".join(block[max(0, m.start() - 120):m.end() + 80].split()))
            if len(found) >= 12:
                break
    found = sorted(dict.fromkeys(found), key=len, reverse=True) or [""]
    return found[0], found[1 % len(found)]


def _ask(phrases, sentences, system, ask, glossary=()):
    """分批问，返回 {词组: 译法}：模型认为是术语、译法也像样的。glossary 之外，前面定下的译法也带给后面的批次。"""
    out = {}
    for k in range(0, len(phrases), BATCH):
        part = phrases[k:k + BATCH]
        words = {w for p in part for w in p.split()}
        fixed = [f"{s} = {t}" for s, t in [*glossary, *out.items()] if s != t and words & set(s.lower().split())][:60]
        user = json.dumps([{"i": i, "phrase": p, "sentence": sentences[p]} for i, p in enumerate(part)], ensure_ascii=False)
        for x in ask(system + ("\nAlready fixed:\n" + "\n".join(fixed) if fixed else ""), user, len(part), schema(len(part))):
            i, zh = int(x["i"]), str(x["zh"]).strip()
            if 0 <= i < len(part) and x.get("term") is True and usable(zh):
                out[part[i]] = zh
    return out


def agree(first, second):
    """两遍的译法一样，或只是同一个意思的两种说法（「更改请求 / 变更请求」）。"""
    return first == second or first in second or second in first or terms.alike(first, second)


def consistent(entries):
    """短词组定了译法、长词组却没用上（「阿贝尔群」和「有限交换群」）的，长的不要：翻译时照短的来。"""
    return {p: zh for p, zh in entries.items()
            if all(t in zh for s, t in entries.items() if s != p and f" {s} " in f" {p} ")}


def load_or_build(cfg, blocks, glossary, ask, log):
    """返回 [(词组, 译法)]。已有 keyterms.csv 就照用（可能手改过），不再问模型。ask(system, user, count, schema) 返回模型的 JSON。
    每个词组换一个例句问两遍，两遍都认为是术语、译法对得上的才采用：译错的词多半两遍说法不同。"""
    path = cfg.output / FILE
    if path.exists():
        return read(path)
    known = {terms._singular(s.lower()) for s, _ in glossary}
    found = [p for p, _ in candidates(blocks, cfg.source_lang) if p not in known]
    if not found:
        return []
    log(f"统一术语：{len(found)} 个反复出现的词组请模型筛选、定译法，存到 {FILE}（可以手改，下次照用）")
    system = SYSTEM.format(source_lang=cfg.source_lang, domain=f" about {cfg.domain}" if cfg.domain else "",
                           ui=" (the wording of the Chinese product UI where one exists)" if cfg.ui_labels != "auto" else "")
    sentences = {p: _sentences(blocks, p) for p in found}
    first = _ask(found, {p: s[0] for p, s in sentences.items()}, system, ask, glossary)
    second = _ask(sorted(first), {p: s[1] for p, s in sentences.items()}, system, ask)  # 不带第一遍的答案，次序也换掉
    entries = consistent({p: zh for p, zh in first.items() if p in second and agree(zh, second[p])})
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target"])
        w.writerows(entries.items())
    return list(entries.items())
