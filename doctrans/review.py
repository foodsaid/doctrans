"""译文准确性检查第 2、3 层：模型复核和重译（设计见 docs/accuracy-check.md；第 1 层规则在 verify.py）。

第 2 层只查可疑段（规则标出的）和关键段（带否定、限制、警告的）。模型只挑错、不改译文；每条错误都要引用原文和译文的原句，
引文在文中找不到的一律丢弃，免得模型凭空报错。
第 3 层只动模型也确认有错的段（和明显断掉的），把错误原因写进请求，重译一次；新译文要重新通过规则和模型两道检查才替换，否则保留旧译文、留在报告里。"""
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import keyterms, llm, verify
from .translate import (base_prompt, block_key, cache_record, corner_quotes, cut_short, finish, has_model_meta, load_glossary, open_cache_for_append,
                        shape, table_header, terms_prompt)

BATCH = 5
MAX_CHARS = 6000  # 一次请求的原文加译文，留在 8192 的上下文之内
CACHE = "review_cache.jsonl"

SYSTEM = """You check the Simplified Chinese translation of a {source_lang} book{domain}. Report only errors of meaning; never rewrite.
For every entry compare "src" with "zh" clause by clause and report:
- "number": a number, unit, date or numbering differs.
- "negation": a negation, condition or limit (not, only, unless, at least, at most, must, may) is lost, added or reversed.
- "omission": a clause or fact of the source is missing in the translation.
- "addition": the translation states a fact that the source does not contain.
- "wrong": who does what to whom, cause and effect, or direction is wrong.
Not errors: style, word order, fluency, terminology choice, names or UI labels kept in the original or shown in both languages, \
a source fragment that starts or ends in mid-sentence, merged or split sentences, 10 million = 1000 万, a less precise synonym.
For each error quote the exact words from "src" (field "src") and from "zh" (field "zh"; empty only for "omission"), explain in one short Chinese sentence without quotation marks ("why"), \
then decide "misleads": true only if a reader of the translation would believe or do something different from what the source says; \
false for shades of meaning, terminology, and anything you are unsure about.
At most 2 errors per entry, the most serious first.
Most entries are correct: answer "errors": [] for them.
Reply ONLY with a JSON array with one object per entry: [{{"i": <index>, "errors": [{{"type": "...", "src": "...", "zh": "...", "why": "...", "misleads": true}}]}}]"""
KINDS = {"number": verify.NUMBER, "negation": verify.NEGATION, "omission": verify.OMISSION, "addition": "增译", "wrong": "意思不对"}

RETRY = """
A previous translation of this entry was wrong. "previous" is that translation and "errors" says what is wrong with it. \
Translate "src" again, completely, with these errors corrected; keep everything that was right. Do not mention the errors."""

# 关键段：译错了后果大的。否定词用 verify.NEGATIVE
CRITICAL = re.compile(r"\b(?:warning|caution|danger|must|only if|only when|unless|except|at least|at most|no more than|maximum|minimum|"
                      r"Warnung|Vorsicht|Achtung|Gefahr|muss|müssen|darf|dürfen|nur wenn|mindestens|höchstens|maximal|minimal|außer)\b", re.I)


@dataclass
class Review:
    model: str
    findings: list = field(default_factory=list)
    checked: int = 0
    failed: list = field(default_factory=list)  # 没查成的段号：不能当作通过


@dataclass(frozen=True)
class Fix:
    index: int
    before: str
    after: str
    findings: tuple


def critical(src):
    text = verify.plain(src)
    return bool(CRITICAL.search(text) or verify.NEGATIVE.search(verify.NOT_NEGATIVE.sub(" ", text)))


def candidates(blocks, zh, findings):
    """要复核的段号：规则标出的、句子变少的（可能只是合并，规则拿不准），加上关键段。表格不送（太长，规则已核对数字）。"""
    flagged = {f.index for f in findings}
    return [i for i, (s, z) in enumerate(zip(blocks, zh)) if verify.comparable(s, z) and not verify.is_table(s)
            and len(s) + len(z) <= MAX_CHARS and (i in flagged or critical(s) or verify.fewer_sentences(s, z))]


def schema(count):
    text = {"type": "string"}
    error = {"type": "object", "properties": {"type": {"type": "string", "enum": list(KINDS)}, "src": text, "zh": text, "why": text,
                                               "misleads": {"type": "boolean"}},
             "required": ["type", "src", "zh", "why", "misleads"], "additionalProperties": False}
    return {"type": "json_schema", "json_schema": {"name": "review", "strict": True, "schema": {
        "type": "array", "minItems": count, "maxItems": count,
        "items": {"type": "object", "properties": {"i": {"type": "integer"}, "errors": {"type": "array", "maxItems": 2, "items": error}},
                  "required": ["i", "errors"], "additionalProperties": False}}}}


def _squeeze(text):
    return re.sub(r"[\W_]+", "", verify.plain(text)).lower()


def accepted(index, error, src, zh):
    """模型报的一条错误：引文确实在文中才算数，返回 Finding，否则 None。"""
    kind, quote, target = KINDS.get(error.get("type")), str(error.get("src", "")), str(error.get("zh", ""))
    q, t = _squeeze(quote), _squeeze(target)
    if error.get("misleads") is False and error.get("type") in ("wrong", "addition"):
        return None  # 模型自己也说不影响理解：措辞、术语的细微差别。漏译、数字、否定不看这一项：模型常说漏一句不碍事
    if not kind or (t and t not in _squeeze(zh)) or (q and q not in _squeeze(src)):
        return None
    if not q and error["type"] != "addition" or not t and error["type"] != "omission":
        return None
    if q and q == t:
        return None  # 原文照抄：产品名、代码
    return verify.Finding(index, kind, " ".join(str(error.get("why", "")).split())[:200] or "模型认为有误", quote, target)


class Reviewer:
    """调模型复核，结果按「提示词 + 模型 + 原文 + 译文」缓存，重跑不重复查。"""

    def __init__(self, cfg, log):
        self.cfg, self.log = cfg, log
        self.model = cfg.review_model or cfg.model
        self.key = llm.api_key(cfg.api_key_env)
        self.system = SYSTEM.format(source_lang=cfg.source_lang, domain=f" about {cfg.domain}" if cfg.domain else "")
        self.path = cfg.output / CACHE
        self.cache = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    rec = json.loads(line)
                    self.cache[rec["k"]] = rec["errors"]
                except (ValueError, KeyError, TypeError):
                    continue  # 写了一半的行：那段重查

    def _key(self, src, zh):
        return hashlib.sha1("\0".join((self.system, self.model, src, zh)).encode("utf-8")).hexdigest()

    def _ask(self, pairs):
        """返回每段的错误列表；整批都没查成时逐段再试，仍不行的是 None。"""
        user = json.dumps([{"i": k, "src": s, "zh": z} for k, (s, z) in enumerate(pairs)], ensure_ascii=False)
        try:
            reply = llm.ask_json(self.cfg.llm_url, self.model, self.system, user, allow_remote=self.cfg.allow_remote, key=self.key,
                                 log=self.log, count=len(pairs), schema=schema(len(pairs)))
            out = {int(r["i"]): r["errors"] for r in reply}
            if set(out) == set(range(len(pairs))) and all(isinstance(e, list) and all(isinstance(x, dict) for x in e) for e in out.values()):
                return [out[k] for k in range(len(pairs))]
        except (ValueError, KeyError, TypeError) as e:
            self.log(f"  复核的回复格式不对（{e}）" + ("，逐段再查" if len(pairs) > 1 else ""))
        return [self._ask([p])[0] for p in pairs] if len(pairs) > 1 else [None]

    def run(self, items, progress=None):
        """items: [(段号, 原文, 译文)]。返回 Review。"""
        result = Review(self.model)
        todo = [it for it in items if self._key(it[1], it[2]) not in self.cache]
        batches, size = [], 0
        for it in todo:
            n = len(it[1]) + len(it[2])
            if not batches or len(batches[-1]) >= BATCH or size + n > MAX_CHARS:
                batches.append([])
                size = 0
            batches[-1].append(it)
            size += n
        if batches:
            with ThreadPoolExecutor(self.cfg.parallel) as pool, open_cache_for_append(self.path) as f:
                futures = [pool.submit(self._ask, [(s, z) for _, s, z in batch]) for batch in batches]
                try:
                    for done, (batch, future) in enumerate(zip(batches, futures), 1):
                        for (_, s, z), errors in zip(batch, future.result()):
                            if errors is not None:
                                self.cache[self._key(s, z)] = errors
                                f.write(json.dumps({"k": self._key(s, z), "errors": errors}, ensure_ascii=False) + "\n")
                        f.flush()
                        if progress:
                            progress(done, len(batches))
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise
        for index, s, z in items:
            errors = self.cache.get(self._key(s, z))
            if errors is None:
                result.failed.append(index)
                continue
            result.checked += 1
            result.findings += [found for e in errors if (found := accepted(index, e, s, z))]
        return result


def retranslate(cfg, block, zh, findings, glossary, proper, key, log, key_terms=()):
    """带着错误原因重译一段，返回模型的原话；没得到合格的回复返回 None。"""
    system = base_prompt(cfg) + RETRY + terms_prompt(block, glossary, proper, key_terms)
    errors = [f.detail + (f"（原文：{f.source}）" if f.source else "") + (f"（译文：{f.translation}）" if f.translation else "") for f in findings]
    user = json.dumps([{"i": 0, "src": corner_quotes(block), "previous": zh, "errors": errors}], ensure_ascii=False)
    try:
        reply = llm.ask_json(cfg.llm_url, cfg.model, system, user, allow_remote=cfg.allow_remote, key=key, log=log, count=1)
        new = reply[0]["zh"]
    except (ValueError, KeyError, TypeError, IndexError):
        return None
    if not isinstance(new, str) or not new.strip() or has_model_meta(block, new) or shape(new) != shape(block) or cut_short(block, new):
        return None
    return new


def confirmed(blocks, zh, findings, review):
    """可以动手改的段号：模型也说有错的，和译文明显断掉的。只有规则标出的不改：那多半是误报
    （「100 T €」译成 10 万欧元本来就对），带着错误的理由重译反而会改坏。"""
    agreed = {f.index for f in review.findings}
    return {f.index for f in findings if f.index in agreed or cut_short(blocks[f.index], zh[f.index])}


def fix(cfg, blocks, zh, findings, allowed, glossary, reviewer, usual, log):
    """第 3 层。只重译 allowed 里的段。返回 (新的译文列表, [Fix], 剩下没改掉的 findings)。"""
    names_csv = cfg.output / "names.csv"
    proper = sorted(load_glossary([names_csv]) if names_csv.exists() else [], key=lambda kv: -len(kv[0]))
    key_terms = keyterms.read(cfg.output / keyterms.FILE)
    grouped = {}
    for f in findings:
        if f.index in allowed and not verify.is_table(blocks[f.index]) and not table_header(blocks[f.index]):
            grouped.setdefault(f.index, []).append(f)
    with ThreadPoolExecutor(cfg.parallel) as pool:
        raw = dict(zip(grouped, pool.map(lambda i: retranslate(cfg, blocks[i], zh[i], grouped[i], glossary, proper, reviewer.key, log, key_terms), grouped)))
    drafts = {i: (new, finish(blocks[i], new)) for i, new in raw.items() if new is not None}
    drafts = {i: d for i, d in drafts.items() if d[1] != zh[i] and not verify.check_pair(i, blocks[i], d[1], usual)}
    again = reviewer.run([(i, blocks[i], d[1]) for i, d in drafts.items()])
    rejected = {f.index for f in again.findings} | set(again.failed)
    zh, fixes = list(zh), []
    with open_cache_for_append(cfg.output / "translate_cache.jsonl") as f:
        for i, (new, shown) in drafts.items():
            if i in rejected:
                continue
            fixes.append(Fix(i, zh[i], shown, tuple(grouped[i])))
            f.write(cache_record(cfg, blocks[i], new, glossary))
            same = block_key(blocks[i])
            zh = [shown if block_key(b) == same else z for b, z in zip(blocks, zh)]  # 一样的段落共用一条缓存
    changed = {block_key(blocks[x.index]) for x in fixes}
    return zh, fixes, [f for f in findings if block_key(blocks[f.index]) not in changed]


def run(cfg, blocks, zh, glossary, log, offline=False, progress=None):
    """三层检查，写 qa/accuracy.md。返回 (译文, 一行汇总)。模型服务中途连不上时保留已有结果，不影响出成品。"""
    findings, checked = verify.check(blocks, zh)
    review, fixes = None, []
    if cfg.accuracy != "rules" and not offline:
        try:
            reviewer = Reviewer(cfg, log)
            chosen = candidates(blocks, zh, findings)
            log(f"模型复核 {len(chosen)} 段（{reviewer.model}）")
            review = reviewer.run([(i, blocks[i], zh[i]) for i in chosen], progress)
            findings = findings + review.findings
            allowed = confirmed(blocks, zh, findings, review) if cfg.accuracy == "fix" else set()
            if allowed:
                log(f"重译确认有错的 {len(allowed)} 段")
                usual = verify.usual_of(blocks, zh)
                zh, fixes, findings = fix(cfg, blocks, zh, findings, allowed, glossary, reviewer, usual, log)
        except llm.ModelUnavailable as e:
            log(f"模型服务不可用，准确性只按规则检查：{e}")
    line = verify.write_report(cfg, blocks, zh, findings, checked, review, fixes)
    log(f"准确性检查：{line}")
    return zh, line
