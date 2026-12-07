"""单份文档：解析 → 切段 → 翻译 → 图片换原图 → 排版（纯中文 + 对照）→ 质检报告。"""
import contextlib
import re
import time

import pymupdf as fitz

from . import figures, preflight, progress, qa
from .parse import export_images, parse_pdf
from .lock import Lock
from .render import render
from .structure import chapter_pattern, listify, to_blocks
from .translate import load_glossary, translate


@contextlib.contextmanager
def make_logger(cfg):
    with open(cfg.output / "run.log", "a", encoding="utf-8") as log_file:
        def log(msg):
            line = f"{time.strftime('%H:%M:%S')} {msg}"
            print(line, flush=True)
            log_file.write(line + "\n")
            log_file.flush()
        yield log


def run(cfg, offline=False):
    """同一个输出目录同时只能有一个进程在跑（锁在 输出目录/.lock），另一个进程会得到 lock.Busy。"""
    cfg.output.mkdir(parents=True, exist_ok=True)
    with Lock(cfg.output / ".lock", f"输出目录 {cfg.output}"), make_logger(cfg) as log, \
            progress.Status(cfg.output) as status:
        _run(cfg, log, offline, status)


def _run(cfg, log, offline, status):
    if not offline:
        preflight.check_disk(cfg)
    doc = fitz.open(cfg.input)
    pages = cfg.pages if cfg.pages != "all" else f"1-{doc.page_count}"
    cover, pages = figures.cover(doc, pages, cfg.output)

    status.stage("解析")
    log(f"[{cfg.name}] 解析 {pages}")
    md = export_images(cfg, parse_pdf(cfg, pages)) if pages else ""
    blocks = to_blocks(md, cfg.chapter_words, doc.get_toc() if cfg.headings == "bookmarks" else None)
    status.stage("体检")
    issues = preflight.check(cfg, doc, blocks)
    preflight.write(cfg, issues)
    log(f"[{cfg.name}] 结构体检: {preflight.summary(issues)}" + ("（见 qa/preflight.md）" if issues else ""))
    if not offline and cfg.preflight == "stop" and any(level == "stop" for level, *_ in issues):
        raise preflight.PreflightFailed(f"结构体检发现严重问题，未调用模型。见 {cfg.output / 'qa' / 'preflight.md'}；"
                                        "确认无妨时在配置 [qa] 里设 preflight = \"warn\" 后重跑")
    status.stage("翻译")
    zh = translate(cfg, blocks, load_glossary(cfg.glossaries), log, offline=offline,
                   progress=lambda done, total: status.update(done=done, total=total))

    # 被识别成表格的截图换回原图；页边小图标（[+]、[!] 等）不是标题，丢掉
    captions = figures.caption_pages(doc, cfg.figure_word)
    pairs = []
    for i, (src, cn) in enumerate(zip(blocks, zh)):
        if re.match(r"^#+ \[.{1,3}\]$", src):
            continue
        nxt = re.match(r"图 (\d+\.\d+)", zh[i + 1]) if i + 1 < len(zh) else None
        if src.lstrip().startswith("<table") and nxt:
            fig = figures.screenshot_for_caption(doc, captions, cfg.figure_word, nxt.group(1), cfg.output)
            if fig:
                src = cn = fig
        pairs.append((src, cn))
    blocks, zh = listify([p[0] for p in pairs]), listify([p[1] for p in pairs])
    (cfg.output / "zh.md").write_text("\n\n".join(zh) + "\n", encoding="utf-8")

    status.stage("排版", total=2 if cfg.bilingual else 1)
    log(f"[{cfg.name}] 排版")
    fig_map = figures.figure_html(doc, md, cfg.output)
    swap = lambda text: re.sub(r"^!\[\]\(images/[^)]+\)$", lambda m: fig_map.get(m.group(0), m.group(0)), text, flags=re.M)
    # 第一章之前是前置内容：标题降为 h2（不当章、不进页眉），每个标题另起一页
    chapter = chapter_pattern(cfg.chapter_words)
    n_front = next((i for i, b in enumerate(blocks) if chapter.match(b)), 0)
    as_front = lambda items: "\n\n".join([cover] * bool(cover) + [
        f'<div class="front"></div>\n\n#{b}' if b.startswith("# ") else b for b in items[:n_front]])
    outputs = {"zh": zh}
    if cfg.bilingual:
        # 标题和图片只放中文，正文段落前放原文
        outputs["bi"] = [cn if src.startswith(("![", "#", '<div class="fig"'))
                         else f'<div class="de" markdown="1">\n\n{src}\n\n</div>\n\n{cn}'
                         for src, cn in zip(blocks, zh)]
    page_size = (doc[doc.page_count // 2].rect.width, doc[doc.page_count // 2].rect.height)
    for name, items in outputs.items():
        render(swap(as_front(items)), swap("\n\n".join(items[n_front:])), cfg.output / name,
               cfg.name, page_size, (cfg.font_regular, cfg.font_bold))
        status.advance()

    status.stage("质检")
    report = qa.report(cfg, blocks, zh, load_glossary(cfg.glossaries))
    log(f"[{cfg.name}] 完成: {cfg.output}（质检: {report}）")
