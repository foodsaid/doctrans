"""用本地 MinerU 把 PDF / EPUB / Word 解析为 Markdown，并导出图片。只走本地模式，解析前检查隐私设置。"""
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pymupdf as fitz

from . import epub, metafile, office, sysinfo

PARSE_WAIT = 14400  # 秒：单个页范围的解析最多等这么久
IMAGE = re.compile(r"^!\[[^\]]*\]\((doc:[^)]+)\)$")


REPAIRED = "source_repaired.pdf"  # MinerU 读不了原 PDF 时解析的副本（输出目录里，导出图片后删掉）
NO_SOURCE = "No active source file"  # MinerU 导出图片时找不到解析过的文件


class ParseFailed(RuntimeError):
    """MinerU 跑完了但没解析成（不含超时）。"""


QUICK = 120  # 秒：查状态、读配置、启动本地服务这类命令。MinerU 卡死时不至于让任务永远挂着


def mineru_env():
    """调用 MinerU 用的环境变量：强制英文输出。MinerU 按系统语言选中文或英文（Windows、macOS 看系统界面语言），
    中文输出是「状态(state): disabled」「本地 mineru 服务未运行」，doctrans 按英文键名和关键字解析会读不出来。"""
    return {**os.environ, "MINERU_LANG": "en"}


def _run(cmd, timeout, **kw):
    kw.setdefault("env", mineru_env())
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"MinerU 命令 {' '.join(map(str, cmd[1:4]))} 超过 {timeout} 秒没有结束，"
                           "可能卡住了：执行 mineru server stop 后重试") from e


def setting(text, key):
    """从 MinerU 的输出里精确取出某一项的值（「key = value [来源]」「key: value」，或中文输出的「状态(state): value」）。
    取不到返回 None。"""
    m = re.search(rf"^\s*(?:[^\s(]*\()?{re.escape(key)}\)?\s*[=:]\s*(\S+)", text, re.M)
    return m.group(1).lower() if m else None


def check_local_only(mineru):
    """MinerU 支持远程解析和遥测。书稿不能外传：本地模式未设成 managed、遥测未关、或本地服务监听在非本机地址时拒绝运行。
    设置按键名精确比较；输出格式变了、读不出来时同样拒绝（宁可停下，不能误放行）。
    本地 server 空闲会自动退出，它不在时连配置都读不出来，所以先确保它在运行。
    server 会把解析过的文件存一份副本到「启动它时的当前目录/blobs」：固定从 ~/.mineru 启动，
    免得文档副本散落到工作目录甚至代码仓库里。"""
    try:
        status = _run([mineru, "server", "status"], QUICK)
        if "not running" in status.stdout + status.stderr:
            home = Path.home() / ".mineru"
            home.mkdir(exist_ok=True)
            _run([mineru, "server", "start"], QUICK, check=True, cwd=home)
        mode = setting(_run([mineru, "config", "get", "parse_server.local.mode"], QUICK).stdout,
                       "parse_server.local.mode")
        tele = setting(_run([mineru, "telemetry", "status"], QUICK).stdout, "state")
    except (RuntimeError, subprocess.CalledProcessError) as e:
        raise SystemExit(f"MinerU 隐私设置检查没能完成：{e}") from e
    problems = []
    if mode != "managed":
        problems.append("mineru config set parse_server.local.mode managed")
    if tele != "disabled":
        problems.append("mineru telemetry disable")
    if problems:
        raise SystemExit("MinerU 未锁定为本地模式（或读不出设置），请先执行:\n  " + "\n  ".join(problems))
    return check_listen()


def check_listen():
    """MinerU 的本地服务只能监听本机地址：监听在 0.0.0.0 或局域网地址时，同一网络里的机器能提交解析、取回文档。
    发现时拒绝运行。返回是否做了检查（Windows 上查不了，返回 False，由 doctor 说明）。"""
    exposed = sysinfo.exposed_listeners("mineru")
    if exposed:
        where = "、".join(f"{addr}:{port}（pid {pid}）" for addr, port, pid in exposed)
        raise SystemExit(f"MinerU 本地服务监听在非本机地址上：{where}。局域网里的其他机器可以访问它。"
                         "请让它只监听 127.0.0.1（执行 mineru server stop 后，检查 mineru config 里的 host 类设置"
                         "和 MINERU_* 环境变量），或用防火墙挡住这些端口")
    return exposed is not None


def _parse(cfg, md_path, what, options, source=None):
    """解析一次并缓存到 md_path（已有就直接读）。source 默认是 cfg.input。"""
    if not md_path.exists():
        check_local_only(cfg.mineru)
        cmd = [cfg.mineru, "parse", source or cfg.input, *options, "--wait", str(PARSE_WAIT), "-o", md_path]
        for _ in range(30):  # 本地服务刚启动的头几秒解析端还没就绪，等一等再试
            result = _run(cmd, PARSE_WAIT + 600)
            if "not ready" not in result.stdout + result.stderr:
                break
            time.sleep(6)
        if result.returncode or not md_path.exists():
            raise ParseFailed(f"MinerU 解析 {what} 失败: {(result.stderr or result.stdout).strip()[-500:]}")
    return md_path.read_text(encoding="utf-8")


def repaired_pdf(src, dst):
    """用 PyMuPDF 整份重存一份：它能容忍的结构错误（如字典里重复的键、坏掉的交叉引用表）写出来就规整了。
    页数和页序不变。PyMuPDF 也打不开时返回 None。"""
    try:
        with fitz.open(src) as doc:
            doc.save(dst, garbage=1)
    except (RuntimeError, ValueError):
        Path(dst).unlink(missing_ok=True)
        return None
    return dst


def parse_pdf(cfg, pages, log=None):
    """pages 可写多个范围（如 2-4,6,19-1034），每个范围单独解析并缓存，追加范围时不必重解析已有部分。
    MinerU 读不了原 PDF（多半是文件结构不规范）时，用 PyMuPDF 重存的副本再试一次，原文件不动。
    副本要留到图片导出完（MinerU 导出图片时还要读它），由 export_pdf_images 删掉。"""
    copy, source, parts = cfg.output / REPAIRED, None, []
    for rng in pages.split(","):
        md_path, options = cfg.output / f"source_{rng}.md", ["--pages", rng, "--tier", "standard"]
        try:
            parts.append(_parse(cfg, md_path, rng, options, source))
        except ParseFailed as e:
            if source is not None or not repaired_pdf(cfg.input, copy):
                copy.unlink(missing_ok=True)
                raise
            source = copy
            if log:
                log(f"[{cfg.name}] MinerU 读不了原 PDF（{str(e).splitlines()[-1][-120:]}），"
                    "改用 PyMuPDF 重存的副本解析")
            try:
                parts.append(_parse(cfg, md_path, rng, options, source))
            except ParseFailed:
                copy.unlink(missing_ok=True)
                raise
    return "\n\n".join(parts)


def export_pdf_images(cfg, md, on_progress=None, skipped=None):
    """PDF 的 export_images。解析用的是重存的副本时，导出完删掉副本；续跑时副本已经不在了
    （MinerU 报 No active source file），在原位置重新生成一份（内容相同）再导出。"""
    copy = cfg.output / REPAIRED
    try:
        md = formula_images(cfg, md)
        try:
            return export_images(cfg, md, on_progress, skipped)
        except RuntimeError as e:
            if NO_SOURCE not in str(e) or not repaired_pdf(cfg.input, copy):
                raise
            return export_images(cfg, md, on_progress, skipped)
    finally:
        copy.unlink(missing_ok=True)


PAGE = re.compile(r"^(<!-- page (\d+) of \d+ -->)$", re.M)
FORMULA = re.compile(r"^\$\$\s*(.+?)\s*\$\$$", re.S)
PLAIN_FORMULA = re.compile(r"^[\d\s.,:;()\-–—]+$")  # 只有数字和标点的「公式」：多是页码标签（「1 - 4」）
FORMULA_CACHE = "formulas.json"


def _squash(text):
    return re.sub(r"\s+", "", text)


def _doc_prefix(cfg, md):
    """MinerU 文档库里这份 PDF 的定位前缀（doc:短号/tier:档位）。先从图片引用里取；没有图片时按解析过的文件
    （原文件，或 MinerU 读不了原文件时重存的副本）的 SHA-256 推算，读一页试试对不对。找不到返回 None。"""
    m = re.search(r"\(doc:([0-9a-f]+)/tier:(\w+)/", md)
    if m:
        return f"doc:{m.group(1)}/tier:{m.group(2)}"
    page = PAGE.search(md)
    if not page:
        return None
    page = page.group(2)
    for path in (cfg.input, cfg.output / REPAIRED):
        if not Path(path).exists() and not (Path(path).name == REPAIRED and repaired_pdf(cfg.input, path)):
            continue
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:7]
        prefix = f"doc:{digest}/tier:standard"
        if not _run([cfg.mineru, "read", f"{prefix}/page:{page}", "--no-marker"], QUICK).returncode:
            return prefix
    return None


def _formula_block(cfg, prefix, page, position, formula):
    """在页上找这个公式对应的 MinerU 块：先看它在页里的位置，再看前后两块（页尾的零碎文字有时并进上一块）。"""
    want = _squash(formula)
    for n in (position, position + 1, position - 1, position + 2, position - 2):
        if n < 1:
            continue
        loc = f"{prefix}/page:{page}/block:{n}"
        result = _run([cfg.mineru, "read", loc, "--no-marker"], QUICK)
        if not result.returncode and _squash(result.stdout) == want:
            return loc
    return None


def formula_images(cfg, md, log=None):
    """PDF 里的行间公式（$$…$$）：WeasyPrint 不会排 LaTeX，改成从原书页面截的图（MinerU 按块导出），
    原书怎么印就怎么显示，也不经过模型。只有数字和标点的「公式」还原成文字。对不上块的公式保留原样。
    块号查过一次记在 formulas.json 里，续跑不再查。"""
    from .structure import LATEX_TEXT, split_blocks
    cache_path = cfg.output / FORMULA_CACHE
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    prefix, missing = False, 0
    parts = PAGE.split(md)  # [页前内容, 页标记, 页号, 页内容, 页标记, 页号, 页内容, …]
    for i in range(3, len(parts), 3):
        page, blocks = int(parts[i - 1]), split_blocks(parts[i])
        for position, block in enumerate(blocks, start=1):
            m = FORMULA.match(block)
            if not m or LATEX_TEXT.match(block):
                continue
            if PLAIN_FORMULA.match(m.group(1)):
                parts[i] = parts[i].replace(block, m.group(1), 1)
                continue
            key = f"{page}:{hashlib.sha1(block.encode()).hexdigest()[:16]}"
            if key not in cache:
                if prefix is False:
                    prefix = _doc_prefix(cfg, md)
                cache[key] = _formula_block(cfg, prefix, page, position, m.group(0)) if prefix else None
            if cache[key]:
                parts[i] = parts[i].replace(block, f"![formula]({cache[key]})", 1)
            else:
                missing += 1
    if cache:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    if missing and log:
        log(f"[{cfg.name}] {missing} 个公式没对上 MinerU 的块，保留 LaTeX 原文")
    del parts[2::3]  # 去掉页号分组，剩下 页前内容、页标记、页内容……
    return "".join(parts)


def parse_epub(cfg, log=None):
    """EPUB 整本解析一次（MinerU 对 EPUB 不接受 --pages，只有 flash 档：直接读 XHTML，不用模型）。
    用 <br/>、每行一个元素排的代码清单 MinerU 会挤成一行，先改成带换行的 <pre>：解析的是改过的副本（解析完删掉），原文件不动。"""
    md_path = cfg.output / "source_all.md"
    if md_path.exists():
        return md_path.read_text(encoding="utf-8")
    copy = cfg.output / "source_code.epub"
    try:
        changed = epub.normalized_copy(cfg.input, copy)
        if log and changed:
            log(f"[{cfg.name}] 代码清单改成按行排（{changed} 个正文文件），解析改过的副本")
        return _parse(cfg, md_path, "EPUB", ["--tier", "flash"], copy if changed else None)
    finally:
        copy.unlink(missing_ok=True)


def parse_docx(cfg, log=None):
    """Word 整份解析一次（和 EPUB 一样：不接受 --pages，只有 flash 档，直接读 OOXML，不用模型）。
    文档里的 WMF/EMF 图 MinerU 转不好，先换成 PNG：解析的是换过图的副本（解析完删掉），原文件不动。"""
    md_path = cfg.output / "source_all.md"
    if md_path.exists():
        return md_path.read_text(encoding="utf-8")
    copy = cfg.output / "source_images.docx"
    try:
        converted, failed = office.rasterize_metafiles(cfg.input, copy)
        if log and (converted or failed):
            log(f"[{cfg.name}] Word 里的矢量图（WMF/EMF）转成 PNG：{converted} 张"
                + (f"，{failed} 张转不了（解析后略过）" if failed else "")
                + ("" if metafile.available() else "；没装 metafile-render，见 docs/dependencies.md"))
        return _parse(cfg, md_path, "Word", ["--tier", "flash"], copy if converted else None)
    finally:
        copy.unlink(missing_ok=True)


UNREADABLE_IMAGE = "cannot identify image file"  # MinerU 解不开文档里内嵌的图（如 Word 里转不了的 WMF/EMF 矢量图）


def export_images(cfg, md, on_progress=None, skipped=None):
    """把 MinerU 的 doc: 图片引用导出成 images/page_N_block_M.png。小于 1KB 的碎图（分隔线等）丢弃，
    文件保留以便续跑时知道已处理过。on_progress(done, total) 可报告导出进度。
    MinerU 解不开的内嵌图片略过（留一个空文件作记号，续跑不再重试），引用记进 skipped 列表；其它错误照常报错。"""
    img_dir = cfg.output / "images"
    img_dir.mkdir(exist_ok=True)
    source_lines = md.splitlines()
    total = sum(bool(IMAGE.match(line.strip())) for line in source_lines)
    if on_progress:
        on_progress(0, total)
    done, lines = 0, []
    for line in source_lines:
        m = IMAGE.match(line.strip())
        if m:
            name = re.sub(r"[^\w]+", "_", m.group(1).split("/", 2)[-1]) + ".png"
            if not (img_dir / name).exists():
                result = _run([cfg.mineru, "read", m.group(1), "-f", "image", "-o", img_dir / name], 600)
                if result.returncode and UNREADABLE_IMAGE in (result.stderr or "") + (result.stdout or ""):
                    (img_dir / name).write_bytes(b"")
                elif result.returncode:
                    raise RuntimeError(f"MinerU 导出图片 {m.group(1)} 失败: {(result.stderr or result.stdout).strip()[-300:]}")
            size = (img_dir / name).stat().st_size
            if size == 0 and skipped is not None:
                skipped.append(m.group(1))
            if size < 1024:
                done += 1
                if on_progress:
                    on_progress(done, total)
                continue
            line = f"![](images/{name})"
            done += 1
            if on_progress:
                on_progress(done, total)
        lines.append(line)
    return "\n".join(lines)
