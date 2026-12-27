"""单份文档：解析 → 切段 → 翻译 → 图片换原图 → 排版（纯中文 + 对照）→ 质检报告。
输入是 PDF、EPUB 或 Word。EPUB / Word 没有固定版面：不去页眉、不换原图、不对照原书，
开本用配置、Word 文档的页面或默认值。"""
import contextlib
import re
import time

import pymupdf as fitz

from . import (epub, epub_out, figures, fonts, keyterms, labels, layout, llm, office, preflight, progress, qa, review,
               terms, trial)
from .parse import export_images, export_pdf_images, parse_docx, parse_epub, parse_pdf
from .lock import Lock
from .render import render
from .structure import (chapter_pattern, chapter_test, front_matter, listify, missing_chapters, numbered_chapters,
                        printed_contents, to_blocks)
from .translate import balance_tags, drop_frame_underline, load_glossary, translate


PARSE_LOG_EVERY = 60  # 秒


@contextlib.contextmanager
def make_logger(cfg):
    with open(cfg.output / "run.log", "a", encoding="utf-8") as log_file:
        def log(msg):
            line = f"{time.strftime('%H:%M:%S')} {msg}"
            print(line, flush=True)
            log_file.write(line + "\n")
            log_file.flush()
        yield log


def run(cfg, offline=False, collect_terms=False):
    """collect_terms：只找一词多译、写 terms.csv 和预览（doctrans terms），不排版。
    同一个输出目录同时只能有一个进程在跑（锁在 输出目录/.lock），另一个进程会得到 lock.Busy。"""
    cfg.output.mkdir(parents=True, exist_ok=True)
    with Lock(cfg.output / ".lock", f"输出目录 {cfg.output}"), make_logger(cfg) as log, \
            progress.Status(cfg.output) as status:
        _run(cfg, log, offline, status, collect_terms)


def numbers_instead(cfg, outline, blocks, pages, page_count, split):
    """书签里的章一多半在正文里找不到（书签是别的版本的、文字是乱的），而正文的章自己连续编号：
    返回按编号定级的切段结果。否则返回 None，照书签来。"""
    missing, expected = missing_chapters(outline, blocks, preflight.page_indices(pages, page_count))
    if expected < 3 or len(missing) * 2 <= expected:
        return None
    candidates = [split(words) for words in ([cfg.chapter_words, []] if cfg.chapter_words else [[]])]
    best = max(candidates, key=numbered_chapters)
    return best if numbered_chapters(best) >= 3 else None


def _run(cfg, log, offline, status, collect_terms=False):
    if not offline:
        preflight.check_disk(cfg)

    skipped = []

    def export_with_progress(raw, export=export_images):
        status.stage("导出图片")
        md = export(cfg, raw, lambda done, total: status.update(done=done, total=total), skipped)
        if skipped:
            log(f"[{cfg.name}] {len(skipped)} 张图片 MinerU 无法导出，已略过（见 qa/preflight.md）")
        return md

    logged = time.monotonic()

    def parse_progress(done, total, note):
        """状态文件随时更新；日志最多一分钟写一行，几分钟就解析完的书不刷屏。"""
        nonlocal logged
        status.update(done=done, total=total)
        if time.monotonic() - logged >= PARSE_LOG_EVERY:
            logged = time.monotonic()
            log(f"解析 {done}/{total} 页" + (f"（{note}）" if note else ""))

    def free_vram():
        if llm.release(cfg.llm_url, cfg.model, cfg.allow_remote, llm.api_key(cfg.api_key_env)):
            log(f"解析前先让 Ollama 释放 {cfg.model}，把显存留给 MinerU")

    book = document = outline = None
    native = cfg.is_epub or cfg.is_docx  # 按原标题层级排版的格式（没有版面）
    if cfg.is_epub:
        doc, cover = None, ""
        book = epub.Book(cfg.input)
        status.stage("解析")
        log(f"[{cfg.name}] 解析 EPUB")
        raw = epub.filter_linear_pages(parse_epub(cfg, log), book)
        raw = epub.join_inline_images(epub.clean_markdown(raw))
        level = epub.chapter_level(raw)
        md = export_with_progress(trial.first_chapter(raw, level) if cfg.trial else raw)
        blocks = to_blocks(md, cfg.chapter_words, chapter_level=level)
    elif cfg.is_docx:
        doc, cover = None, ""
        document = office.Document(cfg.input)
        status.stage("解析")
        log(f"[{cfg.name}] 解析 Word")
        raw = office.clean_markdown(parse_docx(cfg, log), document)
        level = office.chapter_level(raw)
        md = export_with_progress(trial.first_chapter(raw, level) if cfg.trial else raw)
        blocks = to_blocks(md, cfg.chapter_words, chapter_level=level)
    else:
        doc = fitz.open(cfg.input)
        pages = cfg.pages if cfg.pages != "all" else f"1-{doc.page_count}"
        cover, pages = figures.cover(doc, pages, cfg.output)
        status.stage("解析")
        log(f"[{cfg.name}] 解析 {pages}")
        md = export_with_progress(parse_pdf(cfg, pages, log, parse_progress, free_vram), export_pdf_images) if pages else ""
        outline = doc.get_toc() if cfg.headings == "bookmarks" else None
        if cfg.headings == "contents":  # 没有书签：用印刷目录定标题层级
            outline, md = printed_contents(md)
            if not outline:
                log(f"[{cfg.name}] 没找到印刷目录（编号、标题、页码一行一条），改按编号定标题层级")
        if cfg.headings == "fonts" and pages:  # 书签、编号、印刷目录都没有：按字号定标题层级
            outline = fonts.outline(doc, preflight.page_indices(pages, doc.page_count))
            if not outline:
                log(f"[{cfg.name}] 认不出比正文大的标题字号，改按编号定标题层级")
        furniture = layout.furniture(doc, preflight.page_indices(pages, doc.page_count)) if pages else None
        blocks = to_blocks(md, cfg.chapter_words, outline or None, furniture=furniture,
                           outline_pages=cfg.headings == "bookmarks")
        if cfg.headings == "bookmarks" and outline:
            by_number = numbers_instead(cfg, outline, blocks, pages, doc.page_count,
                                        lambda words: to_blocks(md, words, furniture=furniture))
            if by_number:
                log(f"[{cfg.name}] 多数章在书签和正文里对不上，改按编号定标题层级")
                blocks, outline = by_number, None
    status.stage("体检")
    issues = preflight.check(cfg, doc, blocks)
    if skipped:
        issues.append(("warn", "图片无法导出",
                       "这些图片 MinerU 解不开（多为 Word 里转不了的 WMF/EMF 矢量图），成品里没有它们。"
                       "需要时请在原文档里把它们换成 PNG/JPEG，删掉输出目录里的 source_all.md 和 images 后重跑"
                       "（翻译缓存保留）。", skipped[:20]))
    preflight.write(cfg, issues)
    log(f"[{cfg.name}] 结构体检: {preflight.summary(issues)}" + ("（见 qa/preflight.md）" if issues else ""))
    if not preflight.has_text(blocks):  # 离线重排、preflight = "warn" 时也停：否则排出一份空白成品，还记成「完成」
        raise preflight.PreflightFailed(f"没有可翻译的内容（共 {len(blocks)} 段，没有文字），核对配置里的 pages。"
                                        f"见 {cfg.output / 'qa' / 'preflight.md'}")
    if not offline and cfg.preflight == "stop" and any(level == "stop" for level, *_ in issues):
        raise preflight.PreflightFailed(f"结构体检发现严重问题，未调用模型。见 {cfg.output / 'qa' / 'preflight.md'}；"
                                        "确认无妨时在配置 [qa] 里设 preflight = \"warn\" 后重跑")
    status.stage("翻译")
    zh = translate(cfg, blocks, load_glossary(cfg.glossaries), log, offline=offline,
                   progress=lambda done, total: status.update(done=done, total=total))
    status.stage("核对")
    zh, accuracy = review.run(cfg, blocks, zh, load_glossary(cfg.glossaries), log, offline=offline,
                              progress=lambda done, total: status.update(done=done, total=total))
    if cfg.ui_labels != "auto":
        zh = unify_labels(cfg, blocks, labels.tidy(blocks, zh, cfg.ui_labels), log, offline)
    if collect_terms:
        # 自动提取的术语（可能手改过）也算定好的译法，排在术语表后面
        glossary, key = [*keyterms.read(cfg.output / keyterms.FILE), *load_glossary(cfg.glossaries)], llm.api_key(cfg.api_key_env)
        system = terms.SYSTEM.format(source_lang=cfg.source_lang, domain=f" about {cfg.domain}" if cfg.domain else "")
        ask = lambda user, count: llm.ask_json(cfg.llm_url, cfg.model, system, user, allow_remote=cfg.allow_remote,
                                               key=key, log=log, count=count, schema=terms.schema(count))
        log(f"[{cfg.name}] 术语统一: {terms.build(cfg, blocks, zh, glossary, ask, log)}，见 {cfg.output / 'qa' / 'terms.md'}")
        return
    zh = terms.apply(blocks, zh, terms.read(cfg.output / terms.FILE))

    # 被识别成表格的截图换回原图（只有 PDF 会这样）；页边小图标（[+]、[!] 等）不是标题，丢掉
    captions = figures.caption_pages(doc, cfg.figure_word) if doc is not None else {}
    pairs = []
    for i, (src, cn) in enumerate(zip(blocks, zh)):
        if re.match(r"^#+ \[.{1,3}\]$", src):
            continue
        nxt = re.match(rf"图 ({figures.NUMBER})", zh[i + 1]) if i + 1 < len(zh) else None
        if doc is not None and src.lstrip().startswith("<table") and nxt:
            fig = figures.screenshot_for_caption(doc, captions, cfg.figure_word, nxt.group(1), cfg.output)
            if fig:
                src = cn = fig
        pairs.append((src, cn))
    blocks, zh = listify([balance_tags(drop_frame_underline(p[0], p[0])) for p in pairs]), listify([p[1] for p in pairs])
    (cfg.output / "zh.md").write_text("\n\n".join(zh) + "\n", encoding="utf-8")

    status.stage("排版", total=(2 if cfg.bilingual else 1) + (book is not None))
    log(f"[{cfg.name}] 排版")
    if cfg.page_size:
        page_size = tuple(cfg.page_size)
    elif doc is not None:
        page_size = (doc[doc.page_count // 2].rect.width, doc[doc.page_count // 2].rect.height)
    elif document is not None and document.page_size:
        page_size = document.page_size
    else:
        page_size = epub.PAGE_SIZE
    if doc is not None:
        fig_map = figures.figure_html(doc, md, cfg.output)
    else:
        fig_map = figures.scaled_html(md, cfg.output, page_size[0] - 68)  # 版心：左右页边各 34pt
        if book is not None:
            cover = figures.epub_cover(book, cfg.output, page_size, log)
    swap = lambda text: re.sub(r"^!\[\]\(images/[^)]+\)$", lambda m: fig_map.get(m.group(0), m.group(0)), text, flags=re.M)
    # 第一章之前是前置内容：标题降为 h2（不当章、不进页眉），每个标题另起一页
    is_chapter = chapter_test(cfg.chapter_words) if native else chapter_pattern(cfg.chapter_words).match
    n_front = front_matter(blocks) if outline else next((i for i, b in enumerate(blocks) if is_chapter(b)), 0)
    as_front = lambda items: "\n\n".join([cover] * bool(cover) + [
        f'<div class="front"></div>\n\n#{b}' if b.startswith("# ") else b for b in items[:n_front]])
    outputs = {"zh": zh}
    if cfg.bilingual:
        # 标题和图片只放中文，正文段落前放原文
        outputs["bi"] = [cn if src.startswith(("![", "#", '<div class="fig"'))
                         else f'<div class="de" markdown="1">\n\n{src}\n\n</div>\n\n{cn}'
                         for src, cn in zip(blocks, zh)]
    toc_headings = None
    if native:
        toc_headings = [cn for src, cn in zip(blocks, zh) if is_chapter(src)]
        if not toc_headings:
            toc_headings = [cn for src, cn in zip(blocks, zh) if src.startswith("# ")]
    for name, items in outputs.items():
        body = []
        for i, item in enumerate(items[n_front:], start=n_front):
            if native and is_chapter(blocks[i]):
                body.append('<div class="front"></div>')
            body.append(item)
        render(swap(as_front(items)), swap("\n\n".join(body)), cfg.output / name,
               cfg.name, page_size, (cfg.font_regular, cfg.font_bold),
               toc_headings=toc_headings, is_epub=native)
        status.advance()
    if book is not None:  # EPUB 输入：另出一份中文 EPUB，在手机和阅读器上读
        cover_file = next(cfg.output.glob("images/epub_cover.*"), None) if cover else None
        epub_out.write(cfg.output / "zh.epub", epub_chapters(blocks, zh, n_front, is_chapter),
                       epub_out.translated_title(book.title or cfg.name, blocks, zh),
                       cfg.output / "images", authors=book.authors, cover=cover_file,
                       source_id=epub_out.source_id(cfg.input))
        status.advance()

    status.stage("质检")
    report = qa.report(cfg, blocks, zh, load_glossary(cfg.glossaries), accuracy)
    log(f"[{cfg.name}] 完成: {cfg.output}（质检: {report}；准确性: {accuracy}，见 qa/accuracy.md）")


def unify_labels(cfg, blocks, zh, log, offline):
    """译文里还留着外文的界面名称，全书统一补上译法（见 labels.py）。模型服务连不上时只用现成的译法，不中断排版。"""
    ask = None
    if not offline:
        key = llm.api_key(cfg.api_key_env)
        ask = lambda system, user, count: llm.ask_json(cfg.llm_url, cfg.model, system, user,
                                                       allow_remote=cfg.allow_remote, key=key, log=log, count=count)
    glossary = load_glossary(cfg.glossaries)
    try:
        table = labels.load_or_build(cfg, zh, glossary, ask, log)
    except llm.ModelUnavailable as e:
        log(f"模型服务不可用，界面名称只用书里已有的译法：{e}")
        table = labels.load_or_build(cfg, zh, glossary, None, log)
    return labels.apply(blocks, zh, table, cfg.ui_labels)


def epub_chapters(blocks, zh, n_front, is_chapter):
    """译文按章切开 [(章名, Markdown)]：第一章之前的前置内容一份，之后每遇到章标题另起一份。
    原文没有认出章标题时按一级标题切。"""
    starts = [i for i in range(n_front, len(blocks)) if is_chapter(blocks[i])] \
        or [i for i in range(n_front, len(blocks)) if blocks[i].startswith("# ")]
    if not starts or starts[0] != n_front:
        starts = [n_front, *starts]
    parts = [("前言", zh[:n_front])] if n_front else []
    parts += [("", zh[a:b]) for a, b in zip(starts, [*starts[1:], len(zh)])]
    return [(name, "\n\n".join(items)) for name, items in parts if items]

