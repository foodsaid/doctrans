"""试译：dt trial <书>。只译第一章开头的一小段（PDF 约 20 页），几分钟看到成品的样子，满意了再译整本。
用这本书正式的配置和术语表，成品放在输出目录的 trial/ 下，不碰整本的译文缓存和成品。"""
import dataclasses
import re
import time

import pymupdf as fitz

from .preflight import page_indices
from .structure import split_blocks

PAGES = 20  # 不足 20 页时不做重复页眉的判断（见 structure.to_blocks），试译的样子就和整本不一样了
CHARS = 30000  # EPUB、Word 没有页：大约相当于 15–20 页
MIN_CHARS = 3000  # 比这短的「章」多半是版权页、献词
NUMBERED = re.compile(r"^(?:[^\W\d_]+\.?\s+)?\d{1,2}\b(?!\.\d)")  # 「1 Introduction」「Chapter 1: …」，不含「1.1」


def pdf_pages(toc, pages, page_count):
    """试译的页范围：书签里第一个带编号的章起 PAGES 页；没有这样的书签时跳过开头一成（前言、目录）。"""
    selected = sorted(page_indices(pages, page_count))
    if len(selected) <= PAGES:
        return pages
    starts = [page for _, title, page in toc if NUMBERED.match(title.strip()) and page - 1 in selected]
    first = selected.index(starts[0] - 1) if len(starts) >= 2 else len(selected) // 10
    chosen = selected[min(first, len(selected) - PAGES):][:PAGES]
    ranges = []
    for p in chosen:
        if ranges and ranges[-1][1] == p:  # p 是 0 起的页索引，等于上一页的页码
            ranges[-1][1] = p + 1
        else:
            ranges.append([p + 1, p + 1])
    return ",".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges)


def _has_prose(text):
    """标题后面很快就有成段的正文（中间最多隔两个小标题）。书里的目录页也列着「1 章名」，后面是一长串标题和链接。"""
    heads = 0
    for block in split_blocks(text)[1:]:
        if block.startswith("#"):
            heads += 1
            if heads > 2:
                return False
        elif len(block) >= 80 and not block.startswith(("[", "- [", "![", "<", "|")):
            return True
    return False


def first_chapter(md, level):
    """EPUB、Word：从第一个带编号的章（没有就从第一个够长的章）起，取 CHARS 个字符，在段落之间截断。level 是章标题的层级。
    不在下一个标题处停：有的书每个小节一个文件，章标题下面只有几段。"""
    heads = [m.start() for m in re.finditer(rf"(?m)^#{{1,{level}}} \S", md)]  # 有的书「1 章名」比别的标题高一级
    ends = [*heads[1:], len(md)]
    numbered = [(int(re.search(r"\d+", m.group()).group()), a) for a in heads
                if (m := NUMBERED.match(md[a:a + 100].lstrip("#*_ "))) and _has_prose(md[a:a + 3000])]
    long = [a for a, b in zip(heads, ends) if b - a >= MIN_CHARS]
    text = md[min(numbered)[1] if numbered else next(iter(long), 0):]
    out, size = [], 0
    for block in split_blocks(text):
        if out and size + len(block) > CHARS:
            break
        out.append(block)
        size += len(block)
    return "\n\n".join(out) + "\n"


def trial_config(cfg):
    """这本书的配置 → 试译用的配置。"""
    changes = {"output": cfg.output / "trial", "trial": True, "min_pages": 0}
    if not (cfg.is_epub or cfg.is_docx):
        with fitz.open(cfg.input) as doc:
            changes["pages"] = pdf_pages(doc.get_toc(), cfg.pages, doc.page_count)
    return dataclasses.replace(cfg, **changes)


def start(arg):
    """dt trial <书> 的入口：在前台跑完，告诉用户成品在哪、怎么译整本。"""
    from . import auto, config, lock
    from .cli import env_check
    from .llm import ModelUnavailable
    from .pipeline import run
    from .preflight import PreflightFailed
    books = auto.resolve(arg)
    if len(books) != 1:
        raise SystemExit("试译一次只译一本，请给出书名，不要给目录")
    busy = auto.running()
    if busy:
        raise SystemExit(f"已有任务在后台运行（正在处理：{busy['current']}）。用 dt status 查看，等它结束，或 dt stop 停止。")
    path = auto.find_config(books[0])
    ok, lines = env_check(config.load(path) if path else config.machine())
    if not ok:
        raise SystemExit("运行环境有问题，未开始：\n" + "\n".join(lines))
    began = time.time()
    full = config.load(auto.ensure_config(books[0]))
    cfg = trial_config(full)
    print(f"试译 {books[0].name}：" + ("第一章" if cfg.is_epub or cfg.is_docx else f"第 {cfg.pages} 页") + "，通常几分钟")
    try:
        with lock.Lock(auto.home() / auto.LOCK_NAME, "后台任务"):
            run(cfg)
    except (ModelUnavailable, PreflightFailed, lock.Busy) as e:
        raise SystemExit(f"试译没有完成：{e}") from None
    print(f"\n试译完成，用时 {(time.time() - began) / 60:.0f} 分钟：\n  中文版  {cfg.output / 'zh.pdf'}")
    if cfg.bilingual:
        print(f"  对照版  {cfg.output / 'bi.pdf'}")
    print(f"满意的话译整本：dt \"{books[0].name}\"")
