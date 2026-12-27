"""界面名称的统一译法（ui_labels = both / translate）：翻译后仍留着纯外文的加粗界面名称、菜单路径，整本书用同一个译法补上。

逐段翻译时模型时而译、时而不译：同一个菜单，这段是「与其他 SAP 组件集成 (Integration with Other SAP Components)」，
下一段还是英文。这里先用本书译文里已经出现过的译法，没有的一次性请模型译好，存成输出目录的 labels.csv
（列 source,target，可以手改；target 和 source 相同表示保留原文）。只在输出时替换，翻译缓存不变，不用重译段落。"""
import collections
import csv
import json
import re

from .qa import BOLD, CJK, LATIN, latin_labels

FILE = "labels.csv"
# 字段名、类名、路径、没有元音的缩写（「ProductDetails」「CTyp」「IF_HTTP」「Ctr」）：不译
CODE_LIKE = re.compile(r"[_/\\=<>{}]|^\S*(?:[a-z][A-Z]|[A-Z]{2}[a-z]{2})|^[a-z]\S*$|^[^\W\d_aeiouyAEIOUY]+\.?$")
RENDERED = re.compile(r"(?:\*\*|「)([^*「」()（）“”\n]+?) ?[(（]([^*「」()（）\n]+)[)）](?:\*\*|」)")  # 「中文 (Original)」

SYSTEM = """You translate UI labels, menu entries, tab, button and field names from a {source_lang} book{domain} into the wording of the Simplified Chinese product UI.
- Translate each label on its own: short, no explanation, no parentheses, do not repeat the original.
- Return the label unchanged if it is a product or brand name, a person's name, an abbreviation, or a technical identifier.
Reply ONLY with a JSON array: [{{"i": <index>, "zh": "..."}}]"""


def wanted(zh, glossary):
    """译文里还留着纯外文的界面名称（去掉像代码的）。"""
    return [label for label, _ in latin_labels(zh, glossary) if not CODE_LIKE.search(label) and "「" not in label]


SOURCE_QUOTE = re.compile(r"[\"“”„«»]")
# 模型写成 “新建”(New)、“新建 (New)”、“新建” 的界面名称；带句读的是引文，不算
QUOTED = re.compile(r"“([^“”，。！？；：、()（）]{1,40}?)(?: ?[(（]([^()（）“”\n]{1,60})[)）])?”(?: ?[(（]([^()（）“”\n]{1,60})[)）])?")


def tidy(blocks, zh, mode):
    """界面名称统一写成「中文 (Original)」（both）或「中文」（translate）：有的模型用 “…”，或把原文写在引号外面。
    有依据才动，免得碰到普通引号（项目名、强调、引文）：
    - 带着原文的：原文在这段里找得到，而且首字母大写（「“机器学习”(machine learning)」是术语注释，不是界面名称）；
    - 只有中文的：本书别处有这个译法，它的原文名称也在这段里出现，而且原文段落里没有引号。其余原样保留。
    只在输出时改，缓存不变。"""
    def fix(src, cn, known):
        if cn == src or cn.startswith(("```", "![", "<")):
            return cn

        def swap(m):
            name, original = m.group(1).strip(), (m.group(2) or m.group(3) or "").strip()
            if not original and not SOURCE_QUOTE.search(src):
                original = next((s for s in known.get(name, ()) if re.search(rf"(?<!\w){re.escape(s)}(?!\w)", src)), "")
            if not CJK.search(name) or not original[:1].isupper() or original not in src:
                return m.group()
            return f"「{name} ({original})」" if mode == "both" else f"「{name}」"
        return QUOTED.sub(swap, cn)

    out = [fix(s, z, {}) for s, z in zip(blocks, zh)]
    known = collections.defaultdict(list)
    for source, target in in_book(out).items():
        known[target].append(source)
    return [fix(s, z, known) for s, z in zip(blocks, zh)]


def in_book(zh):
    """本书译文里已有的译法 {原文: 最常用的译法}。"""
    seen = collections.defaultdict(collections.Counter)
    for cn in zh:
        for target, source in RENDERED.findall(cn):
            if usable(target.strip()) and not CJK.search(source):
                seen[source.strip()][target.strip()] += 1
    return {source: targets.most_common(1)[0][0] for source, targets in seen.items()}


def usable(target):
    return bool(CJK.search(target)) and len(target) <= 40 and not re.search(r"^\d+\.\d|[*「」()（）\[\]<>|\n]", target)


def read(path):
    if not path.exists():
        return {}
    with open(path, encoding="utf-8-sig") as f:
        return {r["source"]: r["target"] for r in csv.DictReader(f) if r.get("source") and r.get("target")}


def load_or_build(cfg, zh, glossary, ask, log, batch=40):
    """返回 {原文: 译法}。labels.csv 里有的照用（可能手改过）；没有的先取术语表、本书已有的译法，再问模型，补进文件。
    ask(system, user, count) 返回模型的 JSON；为 None（离线）时不问模型、不写文件。"""
    path = cfg.output / FILE
    known = read(path)
    missing = [label for label in wanted(zh, glossary) if label not in known]
    if not missing:
        return known
    terms, used, found = dict(glossary), in_book(zh), {}
    for label in missing:
        target = terms.get(label) or used.get(label)
        if target and usable(target):
            found[label] = target
    left = [label for label in missing if label not in found]
    if ask is None:
        return {**known, **found}
    if left:
        log(f"统一界面名称译法：{len(found)} 个沿用书里已有的，{len(left)} 个请模型译，存到 {FILE}（可以手改，下次照用）")
    system = SYSTEM.format(source_lang=cfg.source_lang, domain=f" about {cfg.domain}" if cfg.domain else "")
    for k in range(0, len(left), batch):
        part = left[k:k + batch]
        joined = "\n".join(part)
        # 前面定下的界面名称也带上：「Service Sheet」译成什么，「Maintain Parameters for Service Sheet」里就是什么
        pairs = {**{s: t for s, t in {**known, **found}.items() if " " in s}, **terms}
        hits = [f"{s} = {t}" for s, t in pairs.items() if s != t and s in joined]
        user = json.dumps([{"i": i, "src": label} for i, label in enumerate(part)], ensure_ascii=False)
        try:
            out = {int(x["i"]): str(x["zh"]).strip() for x in
                   ask(system + ("\nGlossary:\n" + "\n".join(hits) if hits else ""), user, len(part))}
        except (ValueError, KeyError, TypeError) as e:
            log(f"  {len(part)} 个界面名称没译成（{e}），这次保留原文，下次再试")
            continue
        found.update({label: out[i] if usable(out[i]) else label for i, label in enumerate(part) if i in out})
    known.update(found)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["source", "target"])
        w.writerows(known.items())
    return known


def apply(blocks, zh, table, mode):
    """把译文里纯外文的加粗界面名称换成统一译法：both 写成「**中文 (Original)**」，translate 只写中文。
    代码、图片、表格不动；整段没译成的（加粗以外还是外文正文）不动，留给质检报告。"""
    def swap(m):
        target = table.get(m.group(1))
        if not target or target == m.group(1):
            return m.group(0)
        return f"**{target} ({m.group(1)})**" if mode == "both" else f"**{target}**"

    out = []
    for src, cn in zip(blocks, zh):
        failed = cn == src and len(LATIN.findall(BOLD.sub("", cn))) >= 20
        out.append(cn if failed or cn.startswith(("```", "<", "![")) else BOLD.sub(swap, cn))
    return out
