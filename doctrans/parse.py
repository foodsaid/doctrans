"""用本地 MinerU 把 PDF / EPUB / Word 解析为 Markdown，并导出图片。只走本地模式，解析前检查隐私设置。"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pymupdf as fitz

from . import epub, metafile, office, parse_progress, sysinfo

PARSE_WAIT = 14400  # 秒：单个页范围的解析最多等这么久
PART_PAGES = 64     # 长书分段解析，每段最多这么多页（MinerU 自己也按 64 页一批处理）
TIMED_OUT = "timed out"  # MinerU 单个任务最多跑 1 小时，超过就中止，这次解析的全部作废
IMAGE = re.compile(r"^!\[[^\]]*\]\((doc:[^)]+)\)$")
INLINE_IMAGE = re.compile(r"!\[[^\]]*\]\((doc:[^)]+)\)")
ICON_HEIGHT = 64  # 像素：句子里的图不超过这个高度才算图标、按钮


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


def start_server(mineru, home, **kw):
    """启动 MinerU 的本地服务。服务会一直留在后台：Windows 上它跟着启动它的命令用同一个控制台，用户在那个终端里
    执行 exit 后窗口关不掉（终端要等里面的程序全部退出）。给启动命令一个看不见的控制台，服务就不占用户的终端。
    标准输入也要断开：Linux、macOS 上服务会继承它，等于一直开着用户的终端设备。"""
    return _run([mineru, "server", "start"], QUICK, cwd=home, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kw)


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
            start_server(mineru, home, check=True)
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


def split_range(rng, chapters):
    """长的页码范围切成几段，每段单独解析、单独缓存：MinerU 单个任务最多跑 1 小时，公式多的书、慢的机器会超时；
    中途断了也只重做那一段。尽量在章的第一页（chapters）切，段落不会被切断；没有合适的章才在满 PART_PAGES 页处切。"""
    first, last = (int(n) for n in (rng.split("-") * 2)[:2])
    parts = []
    while last - first + 1 > PART_PAGES:
        cut = max((p for p in chapters if first + PART_PAGES // 2 <= p <= first + PART_PAGES), default=first + PART_PAGES)
        parts.append(f"{first}-{cut - 1}")
        first = cut
    return [*parts, f"{first}-{last}" if last > first else str(first)]


def chapter_pages(pdf):
    """书签里各章的起始页。读不了时返回空：照页数切。"""
    try:
        with fitz.open(pdf) as doc:
            return {page for level, _, page in doc.get_toc() if level == 1}
    except (RuntimeError, ValueError):
        return set()


def repaired_pdf(src, dst):
    """用 PyMuPDF 整份重存一份：它能容忍的结构错误（如字典里重复的键、坏掉的交叉引用表）写出来就规整了。
    页数和页序不变。PyMuPDF 也打不开时返回 None。
    不写新的随机文件编号（no_new_id）：每次重存的内容要完全相同，续跑时才能按副本的 SHA-256 在 MinerU 文档库里找到它。"""
    try:
        with fitz.open(src) as doc:
            doc.save(dst, garbage=1, no_new_id=1)
    except (RuntimeError, ValueError):
        Path(dst).unlink(missing_ok=True)
        return None
    return dst


def parse_pdf(cfg, pages, log=None, on_progress=None, prepare=None):
    """pages 可写多个范围（如 2-4,6,19-1034），每个范围单独解析并缓存，追加范围时不必重解析已有部分。
    长的范围再切成几段（见 split_range）；以前整段解析过的，照旧用它的缓存。
    MinerU 读不了原 PDF（多半是文件结构不规范）时，用 PyMuPDF 重存的副本再试一次，原文件不动。
    副本要留到图片导出完（MinerU 导出图片时还要读它），由 export_pdf_images 删掉。
    on_progress(已完成页数, 总页数, 说明) 可报告解析进度；prepare() 在真的要解析时先调用一次（都有缓存就不调用）。"""
    copy, source, parts = cfg.output / REPAIRED, None, []
    total, before = parse_progress.page_count(pages), 0

    def parse(rng, md_path, options):
        if md_path.exists() or not on_progress:
            return _parse(cfg, md_path, rng, options, source)
        with parse_progress.Watch(parse_progress.page_count(rng), lambda done, note: on_progress(before + done, total, note)):
            return _parse(cfg, md_path, rng, options, source)

    ranges, chapters = [], None
    for rng in pages.split(","):
        if (cfg.output / f"source_{rng}.md").exists() or parse_progress.page_count(rng) <= PART_PAGES:
            ranges.append(rng)
        else:
            chapters = chapter_pages(cfg.input) if chapters is None else chapters
            ranges += split_range(rng, chapters)

    if prepare and any(not (cfg.output / f"source_{rng}.md").exists() for rng in ranges):
        prepare()
    for rng in ranges:
        md_path, options = cfg.output / f"source_{rng}.md", ["--pages", rng, "--tier", "standard"]
        try:
            parts.append(parse(rng, md_path, options))
        except ParseFailed as e:
            if TIMED_OUT in str(e):  # 不是文件的问题。MinerU 中止后会重启解析服务，常常就恢复正常速度了：再试一次
                if log:
                    log(f"[{cfg.name}] 第 {rng} 页解析超过 MinerU 的 1 小时上限，被它中止，再试一次")
                try:
                    parts.append(parse(rng, md_path, options))
                except ParseFailed as again:
                    copy.unlink(missing_ok=True)
                    raise ParseFailed(f"{again}\n第 {rng} 页两次都没解析完。前面解析好的页已保存，重跑会接着做；"
                                      "先看显存是不是被别的程序占着，再执行 mineru server stop 后重跑") from again
                before += parse_progress.page_count(rng)
                continue
            if source is not None or not repaired_pdf(cfg.input, copy):
                copy.unlink(missing_ok=True)
                raise
            source = copy
            if log:
                log(f"[{cfg.name}] MinerU 读不了原 PDF（{str(e).splitlines()[-1][-120:]}），"
                    "改用 PyMuPDF 重存的副本解析")
            try:
                parts.append(parse(rng, md_path, options))
            except ParseFailed:
                copy.unlink(missing_ok=True)
                raise
        before += parse_progress.page_count(rng)
    return drop_image_text(drop_image_numbers("\n\n".join(parts)))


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


READ_TIMEOUT = 600  # 秒：读一个块最多等这么久


def mineru_python(mineru):
    """MinerU 自己的 Python（它装在独立环境里）。启动脚本和 Windows 的 .exe 启动器里都写着它的路径；
    路径太长时脚本改用 /bin/sh 转一道，这时取脚本旁边的 python。找不到返回 None。"""
    exe = shutil.which(str(mineru))
    if not exe:
        return None
    exe = Path(exe).resolve()
    found = re.findall(rb"#!([^\x00-\x1f#]*python[^\x00-\x1f#/\\]*)[\r\n]", exe.read_bytes() + b"\n")
    candidates = [Path(os.fsdecode(p).strip().strip('"')) for p in reversed(found)]
    candidates += [exe.parent / "python.exe", exe.parent / "python"]
    return next((p for p in candidates if p.is_file()), None)


def _start_reader(cfg):
    """启动 mineru_reader.py。先确认本地服务在运行、是本地模式（解析有缓存的续跑不经过 _parse，服务可能已空闲退出）。
    启动不了（找不到 MinerU 的 Python、内部接口变了）返回 None。"""
    check_local_only(cfg.mineru)
    python = mineru_python(cfg.mineru)
    if python is None:
        return None
    try:
        return subprocess.Popen([python, "-I", "-X", "utf8", Path(__file__).with_name("mineru_reader.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding="utf-8", env=mineru_env())
    except OSError:
        return None


class Reader:
    """读 MinerU 文档库里的块（Markdown 或图片）。第一次读时才启动一个常驻进程，之后每块几十毫秒。
    常驻进程起不来、中途退出，或某一块没读成时，这一块改用 `mineru read` 重做，错误信息以它为准。"""

    def __init__(self, cfg):
        self.cfg, self.proc, self.started = cfg, None, False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._stop()

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.kill()
            proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                try:
                    pipe.close()
                except OSError:
                    pass

    def _reply(self, request=None, timeout=READ_TIMEOUT):
        """发一条请求，等一行回复。超时、进程退出、回复读不懂时停掉常驻进程，返回 None。"""
        timer = threading.Timer(timeout, self.proc.kill)
        timer.start()
        try:
            if request is not None:
                self.proc.stdin.write(json.dumps(request) + "\n")
                self.proc.stdin.flush()
            return json.loads(self.proc.stdout.readline())
        except (OSError, ValueError):
            self._stop()
            return None
        finally:
            timer.cancel()

    def read(self, locator, output=None):
        """同 `mineru read`：返回带 returncode、stdout、stderr 的结果。给出 output 时把块的图片写成这个 PNG。"""
        if not self.started:
            self.started = True
            self.proc = _start_reader(self.cfg)
            if self.proc is not None:
                self._reply(timeout=QUICK)  # 载入完成的回复
        if self.proc is not None:
            reply = self._reply({"locator": locator, "output": str(output) if output else None})
            if reply and reply["ok"]:
                return subprocess.CompletedProcess(locator, 0, stdout=reply["text"], stderr="")
        if output:
            return _run([self.cfg.mineru, "read", locator, "-f", "image", "-o", output], READ_TIMEOUT)
        return _run([self.cfg.mineru, "read", locator, "--no-marker"], QUICK)


# MinerU 4.5 给 PDF 段落里的小图编号：正文里插一个指向图注的链接 [\\[IMG-1\\]](#mineru-inline-p5-img-1)，图上方多一段 [IMG-1]
IMAGE_LINK = re.compile(r"\[\\?\[IMG-\d+\\?\]\]\(#mineru-inline-p\d+-img-\d+\)")
IMAGE_LABEL = re.compile(r"^\\?\[IMG-\d+\\?\]\n+(?=!\[[^\]\n]*\]\(doc:)", re.M)


def drop_image_numbers(md):
    """去掉 MinerU 加的小图编号：原书里没有，会被当成正文翻译，多出来的那一段还会让公式按块号对不上。
    没有编号链接时一个字不动（正文里自己写的 [IMG-1] 不算）。"""
    md, found = IMAGE_LINK.subn("", md)
    return IMAGE_LABEL.sub("", md) if found else md


# 印章等图片后面附的一段折叠文字（<details><summary>seal</summary>章上的字</details>），总是紧跟在图片引用后面
IMAGE_TEXT = re.compile(r"^(!\[[^\]\n]*\]\(doc:[^)\s]+\))\n\n<details>\n<summary>[^\n]*</summary>\n.*?\n</details>[ \t]*$", re.S | re.M)


def drop_image_text(md):
    """去掉 MinerU 附在图片后面的识别文字：图已经原样排进成品，留着会露出 HTML 标签，章上的字还会被拿去翻译。"""
    return IMAGE_TEXT.sub(r"\1", md)


PAGE = re.compile(r"^(<!-- page (\d+) of \d+ -->)$", re.M)
FORMULA = re.compile(r"^\$\$\s*(.+?)\s*\$\$$", re.S)
PLAIN_FORMULA = re.compile(r"^[\d\s.,:;()\-–—]+$")  # 只有数字和标点的「公式」：多是页码标签（「1 - 4」）
FORMULA_CACHE = "formulas.json"


def _squash(text):
    return re.sub(r"\s+", "", text)


def _doc_prefix(cfg, md, reader):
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
        if not reader.read(f"{prefix}/page:{page}").returncode:
            return prefix
    return None


def _formula_block(reader, prefix, page, position, formula):
    """在页上找这个公式对应的 MinerU 块：先看它在页里的位置，再看前后两块（页尾的零碎文字有时并进上一块）。"""
    want = _squash(formula)
    for n in (position, position + 1, position - 1, position + 2, position - 2):
        if n < 1:
            continue
        loc = f"{prefix}/page:{page}/block:{n}"
        result = reader.read(loc)
        if not result.returncode and _squash(result.stdout) == want:
            return loc
    return None


def formula_images(cfg, md, log=None):
    with Reader(cfg) as reader:
        return _formula_images(cfg, md, log, reader)


def _formula_images(cfg, md, log, reader):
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
                    prefix = _doc_prefix(cfg, md, reader)
                cache[key] = _formula_block(reader, prefix, page, position, m.group(0)) if prefix else None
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
    用 <br/>、每行一个元素排的代码清单 MinerU 会挤成一行，先改成带换行的 <pre>；
    正文里的缩略图换成它链接的高清图。解析的是改过的副本（解析完删掉），原文件不动。"""
    md_path = cfg.output / "source_all.md"
    if md_path.exists():
        return md_path.read_text(encoding="utf-8")
    copy = cfg.output / "source_code.epub"
    try:
        code, images = epub.normalized_copy(cfg.input, copy)
        if log and code:
            log(f"[{cfg.name}] 代码清单改成按行排（{code} 个正文文件），解析改过的副本")
        if log and images:
            log(f"[{cfg.name}] {images} 张缩略图换成书里链接的高清图，解析改过的副本")
        return _parse(cfg, md_path, "EPUB", ["--tier", "flash"], copy if code or images else None)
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
    with Reader(cfg) as reader:
        return _export_images(cfg, md, on_progress, skipped, reader)


def _export_images(cfg, md, on_progress, skipped, reader):
    """把 MinerU 的 doc: 图片引用导出成 images/page_N_block_M.png。小于 1KB 的碎图（分隔线等）丢弃，
    文件保留以便续跑时知道已处理过。on_progress(done, total) 可报告导出进度。
    MinerU 解不开的内嵌图片略过（留一个空文件作记号，续跑不再重试），引用记进 skipped 列表；其它错误照常报错。"""
    img_dir = cfg.output / "images"
    img_dir.mkdir(exist_ok=True)
    source_lines = md.splitlines()
    total, done, lines = sum(len(INLINE_IMAGE.findall(line)) for line in source_lines), 0, []

    def export(ref):
        """导出一张图，返回 (文件名, 字节数)。"""
        nonlocal done
        name = re.sub(r"[^\w]+", "_", ref.split("/", 2)[-1]) + ".png"
        if not (img_dir / name).exists():
            part = img_dir / ".part.png"  # 写完再改名：中断时不会留下写了一半、续跑当成已完成的图
            result = reader.read(ref, part)
            if result.returncode and UNREADABLE_IMAGE in (result.stderr or "") + (result.stdout or ""):
                (img_dir / name).write_bytes(b"")
            elif result.returncode:
                raise RuntimeError(f"MinerU 导出图片 {ref} 失败: {(result.stderr or result.stdout).strip()[-300:]}")
            else:
                os.replace(part, img_dir / name)
        size = (img_dir / name).stat().st_size
        if size == 0 and skipped is not None:
            skipped.append(ref)
        done += 1
        if on_progress:
            on_progress(done, total)
        return name, size

    def inline(m):
        """句子里的图：图标大小的留在句子里（再小也留），大图还是单独成段。"""
        name, size = export(m.group(1))
        if size == 0:
            return ""
        return f"![](images/{name})" if fitz.Pixmap(str(img_dir / name)).height <= ICON_HEIGHT else f"\n\n![](images/{name})\n\n"

    if on_progress:
        on_progress(0, total)
    for line in source_lines:
        m = IMAGE.match(line.strip())
        if m:
            name, size = export(m.group(1))
            if size < 1024:
                continue
            line = f"![](images/{name})"
        elif not line.startswith("    "):
            line = INLINE_IMAGE.sub(inline, line)
        lines.append(line)
    return "\n".join(lines)
