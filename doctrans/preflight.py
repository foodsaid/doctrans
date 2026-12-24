"""翻译前的结构体检：切段完成、调用模型之前，只看原文 PDF 和切段结果，几秒钟就能完成（EPUB 只看切段结果）。
结构问题（图注格式没认出、标题缺失、页眉截断段落、正文被当成代码、重复的版式文字）在这一步暴露，
不必等几个小时翻完再从成品里找。结果写到 qa/preflight.md；严重问题按配置 preflight 决定是否停下。"""
import collections
import re
import shutil
from pathlib import Path

from . import figures
from .structure import SECTION, is_prose, missing_chapters, usable_bookmarks
from .translate import table_header

CHAPTERLESS_PAGES = 60  # 选中这么多页还没有章，多半是没认出来


class PreflightFailed(Exception):
    """结构体检发现严重问题，且配置 preflight = "stop"；或磁盘空间不够。"""


GIB = 1024 ** 3


def disk_need(pdf_size):
    """一本书大约要的空间：图片导出、MinerU 的文档副本、译文缓存、两份成品 PDF，按原文 5 倍算，另留 1GB 余量。"""
    return GIB + 5 * pdf_size


def check_disk(cfg):
    """开始前确认输出目录和 MinerU 目录（~/.mineru）所在的盘空间够。不够时不开始：写到一半磁盘满，
    缓存和成品都可能写坏，比一开始就停下麻烦得多。"""
    need = disk_need(Path(cfg.input).stat().st_size)
    for folder in (cfg.output, Path.home() / ".mineru"):
        if not folder.exists():
            continue
        free = shutil.disk_usage(folder).free
        if free < need:
            raise PreflightFailed(f"{folder} 所在磁盘只剩 {free / GIB:.1f} GB，这本书大约需要 {need / GIB:.1f} GB。"
                                  "先清理空间（dt purge 可以删掉已完成书的中间文件和 MinerU 的文档副本）")


CODE_BODY = re.compile(r"^```\w*\n(.*)\n```$", re.S)


def page_indices(pages, page_count):
    """「1,3-4,14-462」→ 0 起的页索引集合；"all" 为全部。"""
    if pages == "all":
        return set(range(page_count))
    out = set()
    for part in filter(None, (p.strip() for p in pages.split(","))):
        first, _, last = part.partition("-")
        out.update(range(int(first) - 1, int(last or first)))
    return out


def bookmark_sections(doc, selected):
    """所选页范围内带「3.1」式编号的书签编号，按书签顺序。"""
    out = []
    for _, title, page in doc.get_toc():
        m = SECTION.match(title.strip())
        if m and page - 1 in selected:
            out.append(m.group(1))
    return out


def heading_numbers(blocks):
    return [m.group(1) for b in blocks if b.startswith("#") and (m := SECTION.match(b.lstrip("# ").strip()))]


CODE_SIGNS = re.compile(r"[;{}()\[\]=<>@#\"'`]")


def _prose_line(line):
    """像英文句子、又没多少代码符号。EPUB 里的代码块有时被解析成一整行，整行里总有 the、is 这类词，
    光看单词会把真代码（「class Vehicle { private brand: string; …」）当成正文。"""
    return is_prose(line) and len(CODE_SIGNS.findall(line)) * 40 <= len(line)


def prose_in_code(blocks):
    """大半行是英文句子的代码块（不会送去翻译）：返回其开头文字。"""
    out = []
    for b in blocks:
        body = CODE_BODY.match(b)
        lines = body.group(1).splitlines() if body else []
        if lines and sum(_prose_line(line) for line in lines) > len(lines) / 2:
            out.append(body.group(1)[:80])
    return out


def has_text(blocks):
    """切段结果里有没有图片以外的内容。"""
    return any(not b.startswith("![") for b in blocks)


def check(cfg, doc, blocks):
    """返回 [(级别, 项目, 说明, 示例列表)]，级别为 "stop" 或 "warn"。doc 为 None（EPUB）时跳过要对照原 PDF 的 1–4 项。"""
    issues = []
    if not has_text(blocks):
        issues.append(("stop", "没有可翻译的内容", "切段结果里一段文字都没有。核对配置里的 pages；"
                       "页码没错的话，看 MinerU 的解析结果 source_*.md 是不是空的", []))
    if doc is not None:
        selected = page_indices(cfg.pages, doc.page_count)
        if len(selected) < doc.page_count * cfg.min_pages:
            issues.append(("stop", "选中的页太少",
                           f"配置里 pages = \"{cfg.pages}\"，只有 {len(selected)} 页，全书 {doc.page_count} 页，"
                           f"不到 {cfg.min_pages:.0%}：多半是页码范围不对。确实只翻这几页时，"
                           "在这本书的配置 [qa] 里设 min_pages = 0（只关这一项）或 preflight = \"warn\" 后重跑", []))
        issues += pdf_checks(cfg, doc, blocks, selected)
        rare = len(selected) / 20
    else:
        rare = 0
    issues += block_checks(blocks, rare)
    return issues


def pdf_checks(cfg, doc, blocks, selected):
    issues = []
    # 1. 图注：切段结果里的图注数和 PDF 里能定位到的图注行数（换回原图、排版都依赖后者）
    caption = re.compile(rf"^{re.escape(cfg.figure_word)} ({figures.NUMBER})\b")
    in_blocks = {m.group(1) for b in blocks if (m := caption.match(b))}
    in_pdf = {n for n, i in figures.caption_pages(doc, cfg.figure_word).items() if i in selected}
    if len(in_blocks) >= 10 and len(in_blocks & in_pdf) < len(in_blocks) / 2:
        issues.append(("stop", "图注格式没认出来",
                       f"正文里有 {len(in_blocks)} 个图注，PDF 里只定位到 {len(in_blocks & in_pdf)} 个；"
                       f"被识别成表格的截图将无法换回原图。核对 figure_word，或图注格式需要新规则",
                       sorted(in_blocks - in_pdf, key=lambda n: [int(x) for x in n.split(".")])[:10]))

    # 2. 被识别成表格的截图：表格后紧跟图注，但 PDF 里找不到这个图注
    stuck = [m.group(1) for b, nxt in zip(blocks, blocks[1:])
             if b.lstrip().startswith("<table") and (m := caption.match(nxt)) and m.group(1) not in in_pdf]
    if stuck:
        issues.append(("warn", "截图可能保留为表格", f"{len(stuck)} 处表格后紧跟图注，但 PDF 里定位不到该图注", stuck[:10]))

    # 3. 标题和书签对照：书签里有、切段结果里没有的小节编号
    marks = bookmark_sections(doc, selected)
    heads = set(heading_numbers(blocks))
    lost = [n for n in marks if n not in heads]
    if len(marks) >= 10 and lost:
        level = "stop" if len(lost) > len(marks) * 0.1 else "warn"
        issues.append((level, "标题缺失", f"书签里 {len(marks)} 个编号小节，切段结果缺 {len(lost)} 个", lost[:10]))

    # 4. 章：书签里的章在切段结果里应是一级标题；没有书签时，长文档至少该有两个一级标题
    toc = doc.get_toc()
    if usable_bookmarks(toc):
        missing, expected = missing_chapters(toc, blocks, selected)
        if expected >= 3 and missing:
            issues.append(("warn", "章标题对不上", f"书签里 {expected} 章，有 {len(missing)} 章没有成为一级标题：成品目录会缺这些章。"
                           f"现在 headings = \"{cfg.headings}\"，可以换一种方式，译完后用 doctrans render 重排", missing[:10]))
    elif len(selected) >= CHAPTERLESS_PAGES and sum(b.startswith("# ") for b in blocks) < 2:
        issues.append(("warn", "没认出章", f"选中 {len(selected)} 页，一级标题不到 2 个：成品目录里没有章。"
                       f"现在 headings = \"{cfg.headings}\"，可以换成 numbers、contents 或 fonts 试试", []))
    return issues


def block_checks(blocks, rare):
    """只看切段结果的检查。rare：原样重复多少次以上才算版式文字（至少 5 次）。"""
    issues = []
    # 5. 标题后紧跟小写开头的段落：多半是页眉被当成标题，截断了跨页的段落
    cut = [f"{h[:50]} ⟶ {b[:50]}" for h, b in zip(blocks, blocks[1:])
           if h.startswith("#") and re.match(r"[a-zäöüß]", b)]
    if cut:
        issues.append(("warn", "标题截断段落", f"{len(cut)} 处标题后接着小写开头的段落", cut[:10]))

    # 6. 像正文的代码块：不会送去翻译
    prose = prose_in_code(blocks)
    if prose:
        issues.append(("warn", "代码块里像是正文", f"{len(prose)} 个代码块大半是英文句子，它们不会被翻译", prose[:10]))

    # 7. 超长表格：多是截图里的数据网格，只译表头
    big = [f"{len(b)} 字符：{b[:60]}" for b in blocks if table_header(b)]
    if big:
        issues.append(("warn", "超长表格只译表头", f"{len(big)} 张表格太长，整张送模型会超出上下文：只译表头，表体保留原文", big[:10]))

    # 8. 原样重复多次的单行：页眉页脚、水印之类没被去掉的版式文字
    counts = collections.Counter(b for b in blocks if "\n" not in b and len(b) > 40 and not b.startswith(("#", "![", "```")))
    repeated = [f"{b[:70]}（{n} 次）" for b, n in counts.most_common() if n >= max(5, rare)]
    if repeated:
        issues.append(("warn", "重复的单行", "这些行原样出现多次，可能是没去掉的页眉页脚", repeated[:10]))
    return issues


def write(cfg, issues):
    qa_dir = cfg.output / "qa"
    qa_dir.mkdir(exist_ok=True)
    lines = [f"# 结构体检：{cfg.name}", "", "翻译前对切段结果的检查。stop 级问题在 preflight = \"stop\" 时会停止运行。", ""]
    if not issues:
        lines.append("未发现问题。")
    for level, name, detail, examples in issues:
        lines += [f"## [{level}] {name}", "", detail, ""] + [f"- {e}" for e in examples] + [""]
    (qa_dir / "preflight.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def summary(issues):
    if not issues:
        return "通过"
    return "；".join(f"{'✗' if level == 'stop' else '!'} {name}" for level, name, *_ in issues)
