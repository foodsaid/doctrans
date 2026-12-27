"""按段落批量翻译：带术语表、逐批写缓存（断点续跑）、格式错误自动重试，批量失败退回逐段。"""
import csv
import functools
import hashlib
import json
import os
import re
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

from . import keyterms, llm, names
from .llm import Truncated, ask_json
from .terms import source_pattern

SYSTEM = """You translate a {source_lang} book{domain} into Simplified Chinese.
Rules:
- Translate every entry completely, fluently and accurately; add nothing, omit nothing.
- Dialogue and quotations become “…” (nested ‘…’); keep each name's Chinese rendering identical throughout the book.
- Do not include reasoning, notes, self-corrections, translation plans, or discussion of these rules in any "zh" value.
- Keep Markdown syntax (#, **, -, numbering, tables, HTML tags) unchanged.
- Do not translate product names, release numbers, abbreviations or code.
- {ui_rule}
- Figure and table captions "{figure_word} N.N: …" become "图 N.N：…"; table captions become "表 N.N：…".
- Copy every number and numbering exactly as printed: "{figure_word} 5" becomes "图 5", never "图 5.1".
- Glossary terms and names are mandatory.
Reply ONLY with a JSON array: [{{"i": <index>, "zh": "..."}}]"""


UI_RULES = {
    "auto": 'UI labels, menu paths and field names in quotes (»…«, „…“, "…") are rendered as 「…」 '
            '(dialogue and quotations are not UI labels).',
    "translate": 'UI labels, menu paths, tab, button and field names (in quotes or bold) are translated into the wording '
                 'of the Chinese product UI and rendered as 「…」.',
    "both": 'UI labels, menu paths, tab, button and field names (in quotes or bold) are translated into the wording of '
            'the Chinese product UI, followed by the original in parentheses, and rendered as 「中文 (Original)」, '
            'e.g. 「常规设置 (General Settings)」. Product names stay untranslated.',
}
# 只对不看系统提示词的模型（llm.user_prompt_only）：放在正文后面再提醒一次最容易漏的规则
REMINDERS = {
    "auto": 'Remember: copy item labels such as "a)" or "3." exactly.',
    "translate": 'Remember: every UI label (button, tab, field, screen, menu entry) is written in Chinese inside 「…」, never “…”: '
                 '"choose New" → 选择「新建」; bold stays bold: **New** → **新建**. Copy item labels such as "a)" or "3." exactly.',
    "both": 'Remember: every UI label (button, tab, field, screen, menu entry) is written as 「中文 (Original)」, never “中文”: '
            '"choose New" → 选择「新建 (New)」; "in the Order Currency field" → 在「订单货币 (Order Currency)」字段中; '
            'bold stays bold: **New** → **新建 (New)**. Copy item labels such as "a)" or "3." exactly.',
}
LATIN_LABEL = re.compile(r"「[^」一-鿿]*[A-Za-z]{3,}[^」一-鿿]*」")  # 还留着纯外文的界面名称
MODEL_META = (
    re.compile(r"\b(?:let me (?:re)?check|let's (?:double )?check|the (?:rule|instruction|glossary) says|corrected version)\b", re.I),
    re.compile(r"\bui labels,\s*menu paths\b", re.I),
    re.compile(r"\b(?:i|we) (?:should|need to|will now) (?:translate|check|keep)\b", re.I),
    re.compile(r"让我(?:重新)?检查(?:一下)?(?:规则|指令)|根据规则[，,:：]|修正后的\s*i\s*=\s*\d+", re.I),
    # JSON 收尾、思考通道之类的控制标记、对提示词的议论被写进了译文（「…”}]`]`} <|thought|>```json」）
    re.compile(r"<\|[a-z_]+\|>|<\|?channel\|?>|```json|\}\]\s*`|\(Note: The prompt\b", re.I),
)


def bracketed(text):
    """整段被一对方括号包住（批注、编者注：[Literally, "…"]）时返回里面的文字，否则返回 None。
    只认第一个「[」正好在最后一个字符处闭合的情况：[链接](…)、[脚注][1]、[a] 和 [b] 都不算。"""
    if not (text.startswith("[") and text.endswith("]")) or len(text) < 3:
        return None
    depth = 0
    for pos, ch in enumerate(text):
        depth += (ch == "[") - (ch == "]")
        if depth == 0:
            return text[1:-1] if pos == len(text) - 1 else None
    return None


def has_model_meta(source, translation):
    if len(translation) > max(1500, len(source) * 12):
        return True
    return any(pattern.search(translation) and not pattern.search(source) for pattern in MODEL_META)


def load_glossary(paths):
    """读取术语表 CSV（列 source,target；UTF-8，可带 BOM）。先加载的文件优先；长词在前，避免短词抢先匹配。"""
    entries = {}
    for path in paths:
        with open(path, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                entries.setdefault(r["source"], r["target"])
    return sorted(entries.items(), key=lambda kv: -len(kv[0]))


TABLE_LIMIT = 4000  # 超过这个长度的表格多是截图里的数据网格：只译表头，表体原样保留（整张送模型会超出上下文）
FIRST_TR = re.compile(r"<tr\b.*?</tr>", re.S)


def table_header(block):
    """超长表格的表头部分（送模型翻译的内容）；不是超长表格时返回 None。"""
    if len(block) <= TABLE_LIMIT:
        return None
    if block.startswith("|"):
        return block.split("\n", 1)[0]
    if block.startswith("<table") and (m := FIRST_TR.search(block)):
        return f"<table>{m.group(0)}</table>"
    return None


def with_header(block, zh_header):
    """把译好的表头放回原表格。"""
    if block.startswith("|"):
        return zh_header.split("\n", 1)[0] + "\n" + block.split("\n", 1)[1]
    m = FIRST_TR.search(zh_header)
    return FIRST_TR.sub(lambda _: m.group(0), block, count=1) if m else block


@functools.cache
def term_pattern(source):
    """术语在原文里的匹配式：首字母不分大小写（索引词条首字母大写，正文里多为小写），其余部分精确匹配。"""
    head, rest = source[:1], re.escape(source[1:])
    head = f"[{re.escape(head.upper())}{re.escape(head.lower())}]" if head.upper() != head.lower() else re.escape(head)
    return re.compile(rf"\b{head}{rest}\b")


def shape(text):
    """段落的结构特征：标题层级、表格行数和单元格数、开头的列表/编号符号。译文必须和原文一致。"""
    marker = re.match(r"\s*(?:[-–◾▪•■●] |\d+\. |[a-z]\. )?", text).group()
    marker = re.sub(r"\d+", "1", marker)
    return (len(re.match(r"#*", text).group()), text.count("<tr"), text.count("<td") + text.count("<th"), marker)


def cut_short(source, translation):
    """译文写到一半断了：原文以句末标点收尾，译文没有。多半是译文里的直引号提前结束了 JSON 字符串（「…称为」就没了）。"""
    source, translation = source.rstrip(" *_"), translation.rstrip(" *_")
    if re.search(r"https?://\S+$", translation):
        return False  # 以网址结尾，不加句号是对的
    return (len(source.split()) >= 8 and bool(re.search(r"[.!?][)\"”“’»\]]*$", source))
            and bool(re.search(r"[\w「“‘（(，、,$]$", translation)) and bool(re.search(r"[一-鿿]", translation)))


PAIRED_QUOTES = re.compile(r"„([^„“”\"]{1,200})[“”\"]|“([^“”\"]{1,200})”|»([^»«]{1,200})«|«([^»«]{1,200})»|(?<![\w=])\"([^\"<>=]{1,200})\"(?![\w>])")


def corner_quotes(text):
    """把成对的引号换成「…」再送模型：JSON 字符串里没有直引号，译文就不会在引号处断掉。HTML 不动（属性要用引号）。"""
    return text if "<" in text else PAIRED_QUOTES.sub(lambda m: f"「{next(g for g in m.groups() if g is not None)}」", text)


def block_key(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def terms_key(text, glossary):
    """这段命中的术语（原文=译文）的摘要。术语表里这些词的译法改了、或新增了命中的词，摘要就变。"""
    hits = [f"{s}={t}" for s, t in glossary if s != t and term_pattern(s).search(text)]
    return hashlib.sha1("\n".join(sorted(hits)).encode("utf-8")).hexdigest()[:12]


def load_cache(path, log=print):
    """返回 {段落哈希: 译文}、{段落哈希: 翻译时的 ui_labels}、{段落哈希: 翻译时的术语摘要（旧缓存行没有）}。
    同一段有多行时后写的生效。写坏的行（断电、被强行停止、磁盘满时写到一半）跳过：那几段下次重译。"""
    cache, modes, terms = {}, {}, {}
    bad = 0
    if path.exists():
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    k, zh = rec["k"], rec["zh"]
                except (ValueError, KeyError, TypeError):
                    bad += bool(line.strip())
                    continue
                cache[k] = zh
                modes[k] = rec.get("ui", "auto")
                terms[k] = rec.get("g")
    if bad:
        log(f"警告: 翻译缓存里有 {bad} 行写坏了（多半是上次运行被中断），已跳过，这些段落会重新翻译")
    return cache, modes, terms


def open_cache_for_append(path):
    """追加打开缓存。上次写到一半的行没有换行符：先补一个，免得新记录接在坏行后面一起作废。"""
    if path.exists() and path.stat().st_size:
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            needs_newline = f.read(1) != b"\n"
        if needs_newline:
            with open(path, "ab") as f:
                f.write(b"\n")
    return open(path, "a", encoding="utf-8")


BARE_LINK = re.compile(r"\[(https?://[^\]\s]+)\]\(\1\)")
LINK_TARGET = re.compile(r"\]\(([^()\n]*(?:\([^()\n]*\)[^()\n]*)*)\)")


INLINE_ICON = re.compile(r"!\[[^\]]*\]\(images/[^)\s]+\)")


def restore_icons(source, zh):
    """句子里的小图标（![](images/…)）模型漏写了的，补在段末，免得图丢了。只在输出时补，缓存不变。"""
    lost = [icon for icon in INLINE_ICON.findall(source) if icon[icon.index("("):] not in zh]
    return f"{zh} {' '.join(lost)}" if lost else zh


def restore_links(source, zh):
    """模型有时在链接地址里插空格（「csrc.example. gov」），链接就坏了。去掉空白后和原文某个链接地址一样的，
    换回原文的地址；原文的裸网址被写成链接的，还原成裸网址。原文没有的地址不动（交给质检报告）。
    只在输出时修，缓存不变。"""
    targets = {re.sub(r"\s+", "", t): t for t in LINK_TARGET.findall(source)}
    # 原文的裸网址被模型写成了「[网址](网址)」：表格里的 Markdown 不解析，会露出「](」
    zh = BARE_LINK.sub(lambda m: m.group(1) if m.group(1) in source and m.group(0) not in source else m.group(0), zh)
    if not targets:
        return zh

    def fix(m):
        key = re.sub(r"\s+", "", m.group(1))
        return f"]({targets[key]})" if key in targets and m.group(1) != targets[key] else m.group(0)
    return LINK_TARGET.sub(fix, zh)


SOURCE_QUOTES = re.compile(r"[\"“”‘’«»„]")
SENTENCE_IN_CORNER = re.compile(r"「([^「」]*[，。！？；：…,.!?;][^「」]*)」")  # 整句话被写成「…」：对话，不是界面名称
PROTECTED = re.compile(r"`[^`]*`|<[^>]*>|\]\([^)]*\)")                      # 代码、标签属性、链接地址里的引号不动
STRAIGHT = re.compile(r"\"([^\"\n]*[一-鿿][^\"\n]*)\"")


def normalize_quotes(source, zh):
    """对话、引文统一用 “…”（嵌套 ‘…’）：原文是引号、译文却写成整句的「…」的，改回来；中文里的直引号 "…" 改成弯引号。
    不带句读的「…」是界面名称，原文本来就有「」的也不动。只在输出时修，缓存不变。"""
    if SOURCE_QUOTES.search(source) and "「" not in source:
        zh = SENTENCE_IN_CORNER.sub(lambda m: "“" + re.sub(r"『([^『』]*)』", r"‘\1’", m.group(1)) + "”", zh)
    parts = PROTECTED.split(zh)
    kept = PROTECTED.findall(zh)
    parts = [STRAIGHT.sub(r"“\1”", part) for part in parts]
    return "".join(p + (kept[i] if i < len(kept) else "") for i, p in enumerate(parts))


ROMAN = r"(?=[MDCLXVI])M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
CHAPTER_NUMBER = re.compile(rf"#{{1,6}}\s+(\*\*)?(?:{ROMAN}|\d{{1,3}})\.?(\*\*)?\s*")


# 截图上边框被 MinerU 认成上一行字的下划线：段末整行连句末标点一起划上。真的下划线（交叉引用）只划「Figure 1.8」几个字，不含句号
FRAME_UNDERLINE = re.compile(r"<u>(?:(?!</?u>).)*[.:;!?]</u>\s*$", re.S)
INLINE_TAGS = ("u", "b", "i", "strong", "em", "s", "del", "ins", "small", "sub", "sup")


def drop_frame_underline(source, text):
    """source 段末是误认的下划线时，去掉 text（原文或译文）里最后一对 <u>。"""
    if source.startswith("```") or not FRAME_UNDERLINE.search(source):
        return text
    for tag in ("<u>", "</u>"):
        head, found, tail = text.rpartition(tag)
        text = head + tail if found else text
    return text


def balance_tags(text):
    """模型丢了半个标签（只有 <u> 没有 </u>）时，这种标签在本段里整个去掉：浏览器和排版引擎会把它一直延续到全书末尾。"""
    if "<" not in text or text.startswith("```"):
        return text
    parts = re.split(r"(`[^`\n]+`)", text)  # 行内代码里的标签是正文
    plain = "".join(parts[::2])
    for tag in INLINE_TAGS:
        if len(re.findall(rf"<{tag}(?:\s[^>]*)?>", plain)) != plain.count(f"</{tag}>"):
            parts[::2] = [re.sub(rf"</?{tag}(?:\s[^>]*)?>", "", p) for p in parts[::2]]
    return "".join(parts)


# 段首的编号：「a) 」「12. 」「(b) 」。后面要有空白，免得碰到小数和缩写
ITEM = re.compile(r"(\s*\(?)([a-z]|\d{1,3})([.)])(?=\s)")


def restore_item(source, zh):
    """段首编号抄错的改回来（「a)」写成了「b)」：模型在批量回复里把下一段的编号提前了）。写法一样、只是字母或数字不同才改。"""
    a, b = ITEM.match(source), ITEM.match(zh)
    if a and b and a.group(2) != b.group(2) and a.group(3) == b.group(3) and a.group(2).isdigit() == b.group(2).isdigit():
        return zh[:b.start(2)] + a.group(2) + zh[b.end(2):]
    return zh


def finish(source, zh):
    """输出时的修正：段首编号、链接地址、漏掉的图标、误认的下划线、不成对的标签、引号。缓存里存的是模型的原话。"""
    zh = restore_icons(source, restore_links(source, restore_item(source, zh)))
    return normalize_quotes(source, balance_tags(drop_frame_underline(source, zh)))


def base_prompt(cfg):
    return SYSTEM.format(source_lang=cfg.source_lang, figure_word=cfg.figure_word, ui_rule=UI_RULES[cfg.ui_labels],
                         domain=f" about {cfg.domain}" if cfg.domain else "")


def terms_prompt(text, glossary, proper, key=()):
    """这段文字命中的术语、专名和自动提取的术语，接在提示词后面。"""
    terms = [f"{s} = {t}" for s, t in glossary if s != t and term_pattern(s).search(text)]
    terms += [f"{s} = {t}" for s, t in proper if s != t and re.search(rf"\b{re.escape(s)}\b", text)]
    terms += [f"{s} = {t}" for s, t in key if s != t and source_pattern(s).search(text)]
    return "\nGlossary:\n" + "\n".join(terms) if terms else ""


def cache_record(cfg, block, zh, glossary):
    return json.dumps({"k": block_key(block), "zh": zh, "ui": cfg.ui_labels, "g": terms_key(block, glossary)}, ensure_ascii=False) + "\n"


def translate(cfg, blocks, glossary, log, offline=False, progress=None):
    """返回与 blocks 一一对应的译文。offline=True 时不调模型，缺译文的段保留原文（只重排版用）。
    progress(已完成批数, 总批数) 在每批写进缓存后调用（写 status.json 用）。"""
    cache_path = cfg.output / "translate_cache.jsonl"
    cache, modes, terms = load_cache(cache_path, log)
    # 代码原样保留，不送模型；只有章号的标题（「# III.」）也是：模型时而保留、时而译成「第三章」，前后不一
    is_code = lambda b: b.startswith("```") or bool(CHAPTER_NUMBER.fullmatch(b))

    def missing(b):
        k = block_key(b)
        if k not in cache:
            return True
        if offline:
            return False
        if has_model_meta(b, cache[k]):
            cache.pop(k, None)
            modes.pop(k, None)
            terms.pop(k, None)
            return True
        # 术语表改了：只重译命中术语有变化的段（旧缓存行没记术语摘要，不动它们）
        if terms[k] is not None and terms[k] != terms_key(b, glossary):
            return True
        # 改了 ui_labels：只重译还留着纯外文界面名称、且没按新模式翻过的段，其余继续用缓存
        return cfg.ui_labels != "auto" and modes[k] != cfg.ui_labels and bool(LATIN_LABEL.search(cache[k]))

    todo = [i for i, b in enumerate(blocks) if not b.startswith("![") and not is_code(b) and missing(b)]
    log(f"共 {len(blocks)} 段，缓存命中 {len(blocks) - len(todo)}，待翻译 {len(todo)}")
    if offline:
        if todo:
            log(f"警告: {len(todo)} 段没有译文，保留原文")
        return [b if is_code(b) else finish(b, cache.get(block_key(b), b)) for b in blocks]

    key = llm.api_key(cfg.api_key_env)
    if todo:
        log(f"预热模型 {cfg.model}（首次载入可能要几分钟）")
        seconds = llm.warmup(cfg.llm_url, cfg.model, allow_remote=cfg.allow_remote, key=key, log=log)
        log(f"模型已就绪（{seconds:.0f} 秒）")
    proper = []  # 这本书的人名、地名译法（输出目录的 names.csv），每批带上命中的；不计入术语摘要，已有缓存不重译
    if todo:
        ask = lambda system, user, count: ask_json(cfg.llm_url, cfg.model, system, user, allow_remote=cfg.allow_remote,
                                                   key=key, log=log, count=count)
        try:
            proper = sorted(names.load_or_build(cfg, blocks, glossary, ask, log), key=lambda kv: -len(kv[0]))
        except (ValueError, KeyError, TypeError) as e:
            log(f"  专名表没生成（{e}），这次不带专名表翻译")
    # 自动提取的术语（keyterms.csv）。已经译了大半的书不再生成：新定的译法和已有译文对不上，反而混用（可用 doctrans terms 统一）
    key_terms = keyterms.read(cfg.output / keyterms.FILE)
    if todo and not key_terms and len(todo) * 2 > len(blocks):
        ask_terms = lambda system, user, count, schema: ask_json(cfg.llm_url, cfg.model, system, user, allow_remote=cfg.allow_remote,
                                                                 key=key, log=log, count=count, schema=schema)
        try:
            key_terms = keyterms.load_or_build(cfg, blocks, [*glossary, *proper], ask_terms, log)
        except (ValueError, KeyError, TypeError) as e:
            log(f"  术语没提取成（{e}），这次不带自动术语翻译")

    system_base = base_prompt(cfg)

    def run(ids):
        # 整段方括号批注：小模型会把正文的「]」和 JSON 的括号弄混。拆掉外层方括号再送，译完包回去
        wrapped = [bracketed(blocks[i]) for i in ids]
        texts = [w if w is not None else table_header(blocks[i]) or blocks[i] for w, i in zip(wrapped, ids)]
        rewrap = lambda k, v: f"[{v}]" if wrapped[k] is not None else v
        system = system_base + terms_prompt("\n".join(texts), glossary, proper, key_terms)
        sent = texts
        for attempt in range(3):
            user = json.dumps([{"i": k, "src": t} for k, t in enumerate(sent)], ensure_ascii=False)
            if llm.user_prompt_only(cfg.model):
                user += "\n\n" + REMINDERS[cfg.ui_labels]
            try:
                out = {int(x["i"]): x["zh"] for x in ask_json(cfg.llm_url, cfg.model, system, user,
                                                                 allow_remote=cfg.allow_remote, key=key, log=log,
                                                                 count=len(texts))}
                if set(out) != set(range(len(texts))):
                    log(f"  条数不符 {len(out)}/{len(texts)}，重试")
                    continue
                suspicious = [k for k in out if has_model_meta(texts[k], out[k])]
                if suspicious:
                    log(f"  {len(suspicious)} 段疑似混入模型推理或异常扩写，重试")
                    if attempt < 2:
                        continue
                    break
                cut = [k for k in out if cut_short(texts[k], out[k])]
                if cut and attempt < 2:  # 原样重发结果一样，把引号换掉再试；到头仍断就接受，由准确性检查提示
                    log(f"  {len(cut)} 段译文没写完，换掉引号重试")
                    sent = [corner_quotes(t) for t in texts]
                    continue
                broken = [k for k in out if shape(out[k]) != shape(texts[k])]
                if not broken or (attempt == 2 and len(ids) == 1):  # 单段重试到头仍不符就接受，由质检报告提示
                    return {ids[k]: rewrap(k, v) for k, v in out.items()}
                log(f"  格式不符 {len(broken)} 段（标题/表格/列表符号与原文不一致），重试")
            except Truncated as e:  # 原样重发也一样：直接逐段，单段就保留原文
                log(f"  {e}，不再重试")
                break
            except (ValueError, KeyError, TypeError) as e:
                log(f"  解析失败 {e}，重试")
        if len(ids) > 1:
            log(f"  逐段回退 {len(ids)} 段")
            return {i: run([i])[i] for i in ids}
        return {ids[0]: None}  # 彻底失败：不进缓存，保留原文，下次运行再试

    chunks = [todo[k:k + cfg.batch] for k in range(0, len(todo), cfg.batch)]
    error = None
    if progress:
        progress(0, len(chunks))
    with ThreadPoolExecutor(cfg.parallel) as pool, open_cache_for_append(cache_path) as cf:
        futures = [pool.submit(run, c) for c in chunks]
        for n, fut in enumerate(as_completed(futures), 1):
            try:
                result = fut.result()
            except CancelledError:
                continue
            except Exception as e:  # 第一个错误：不再开始新批次，已在跑的批次照常写进缓存，最后再抛出
                if error is None:
                    error = e
                    for f in futures:
                        f.cancel()
                    log(f"出错，停止派发新批次，等待进行中的批次完成：{e}")
                continue
            for i, zh in result.items():
                if zh is None:
                    log(f"  第 {i} 段翻译失败，保留原文")
                    continue
                if table_header(blocks[i]):
                    zh = with_header(blocks[i], zh)
                cache[block_key(blocks[i])] = zh
                cf.write(cache_record(cfg, blocks[i], zh, glossary))
            cf.flush()
            os.fsync(cf.fileno())
            log(f"翻译 {n}/{len(chunks)} 批")
            if progress:
                progress(n, len(chunks))
    if error is not None:
        raise error
    return [b if is_code(b) else finish(b, cache.get(block_key(b), b)) for b in blocks]
