"""一条命令：dt <PDF/EPUB/Word 或目录>。找文件 → 自动生成配置和术语表 → 后台排队翻译 → dt status 看进度。

- 文件：先按给出的路径找，找不到就到工作区的 inbox/ 里找（大小写、多余空格不敏感；匹配到多个时列出来，不擅自选）。
- 目录（如 inbox）：按文件名顺序处理其中所有 PDF、EPUB 和 Word（.docx），已经完成且原文、配置、术语表都没改过的跳过。
- 配置名和输出目录名就是原文件名（不另起短名）。已有配置指向同一个文件时沿用它，原有的缓存和成品继续有效。
- 工作区默认 ~/doctrans-data，用环境变量 DOCTRANS_HOME 改。
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

import pymupdf as fitz

from . import config, epub, lock, notify, office, parse, progress

STATE_NAME = ".dt-running.json"
LOCK_NAME = ".dt.lock"


def home():
    return config.home()


def _norm(name):
    name = re.sub(r"\.(?:pdf|epub|docx)\s*$", "", name.strip(), flags=re.I)
    return re.sub(r"\s+", " ", name).strip().lower()


def inbox_pdfs(folder):
    """目录里的 PDF、EPUB 和 Word，按文件名排序；指向同一文件的软链接和原文件只保留一个（有配置指向的那个名字优先）。"""
    files = sorted((p for p in Path(folder).iterdir() if p.suffix.lower() in epub.SUFFIXES and p.is_file()),
                   key=lambda p: p.name.lower())
    configured = {cfg.input.resolve(): Path(cfg.input) for cfg in all_configs().values()}
    seen, out = set(), []
    for p in files:
        real = p.resolve()
        if real in seen:
            continue
        seen.add(real)
        out.append(configured.get(real, real if p.is_symlink() else p))
    return sorted(out, key=lambda p: p.name.lower())


def resolve(arg):
    """命令行参数 → PDF 列表。目录展开为其中的 PDF；文件名找不到时到 inbox 里模糊匹配。"""
    p = Path(arg).expanduser()
    for candidate in (p, home() / arg, home() / "inbox" / arg):
        if candidate.is_dir():
            return inbox_pdfs(candidate)
        if candidate.is_file():
            if reason := office.unsupported(candidate, epub.SUFFIXES):
                raise SystemExit(reason)
            return [candidate.absolute()]
    pool = inbox_pdfs(home() / "inbox") if (home() / "inbox").is_dir() else []
    want = _norm(Path(arg).name)
    for match in (lambda q: _norm(q.name) == want, lambda q: want in _norm(q.name)):
        hits = [q for q in pool if match(q)]
        if len(hits) == 1:
            return hits
        if len(hits) > 1:
            names = "\n".join(f"  {q.name}" for q in hits)
            raise SystemExit(f"「{arg}」匹配到多个文件，请写得更具体（同一本书有几种格式时加上扩展名）：\n{names}")
    raise SystemExit(f"找不到「{arg}」：当前目录和 {home() / 'inbox'} 里都没有")


def all_configs():
    out = {}
    for path in sorted((home() / "configs").glob("*.toml")):
        try:
            out[path] = config.load(path)
        except Exception:  # 写坏的配置不影响别的书
            continue
    return out


def find_config(pdf):
    real = Path(pdf).resolve()
    return next((path for path, cfg in all_configs().items() if cfg.input.resolve() == real), None)


def guess_domain(pdf):
    """书的主题：PDF / EPUB / Word 元数据标题；没有就取文件名里「作者 - 书名 (年份, 出版社)」的书名部分。"""
    if epub.is_epub(pdf):
        title = epub.Book(pdf).title
    elif office.is_docx(pdf):
        title = office.Document(pdf).title
    else:
        title = (fitz.open(pdf).metadata or {}).get("title", "").strip()
    if len(title) < 8 or re.search(r"\.(pdf|docx?)$|^microsoft|untitled", title, re.I):
        title = re.sub(r"\s*\([^)]*\)\s*$", "", Path(pdf).stem.strip())
        title = title.split(" - ", 1)[1] if " - " in title else title
    return title.strip()[:100]


def ensure_config(pdf, log=print):
    """已有配置就沿用；没有就生成（界面名称中文带原文，带上 glossary/common），有书后索引时自动生成术语表。"""
    from .glossary import build
    from .inspect_pdf import _configured_input, inspect, suggest
    existing = find_config(pdf)
    if existing:
        return existing
    ws = home()
    base = Path(pdf).stem.strip() or "doc"
    # 同一本书的另一种格式已有配置（同名、扩展名不同）：共用它的术语表（EPUB、Word 没法从索引生成）
    sibling = _configured_input(ws / "configs" / f"{base}.toml")
    shared = [ws / "glossary" / base] if sibling and sibling.suffix.lower() != Path(pdf).suffix.lower() else []
    path = inspect(pdf, ws / "configs", name=base, domain=guess_domain(pdf), ui_labels="both",
                   extra_glossaries=[*shared, ws / "glossary" / "common"])
    name = path.stem
    # EPUB 的索引是链接列表、Word 没有页码，暂不抽术语
    index = None if epub.is_epub(pdf) or office.is_docx(pdf) else suggest(fitz.open(pdf))[1]
    glossary_dir = ws / "glossary" / name
    if index and not list(glossary_dir.glob("*.csv")):
        log(f"[{name}] 从书后索引（第 {index[0]}-{index[1]} 页）生成术语表")
        build(config.load(path), index[0], index[1], glossary_dir / "index.csv")
    return path


def is_done(cfg, cfg_path):
    """成品比原文、配置、术语表都新，就算完成。"""
    zh = cfg.output / "zh.pdf"
    if not zh.exists():
        return False
    inputs = [cfg.input, Path(cfg_path), *cfg.glossaries]
    return zh.stat().st_mtime > max(p.stat().st_mtime for p in inputs if p.exists())


def state_path():
    return home() / STATE_NAME


def running():
    """正在运行的后台任务状态（dict），没有则 None。进程已不在、或 pid 已被别的进程复用时清掉残留状态。"""
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:  # 后台任务持有全局锁并刷新它的修改时间：任务在别的容器里时靠它判断
        touched = (home() / LOCK_NAME).stat().st_mtime
    except OSError:
        touched = None
    if isinstance(state, dict) and lock.is_alive(state, touched):
        return state
    state_path().unlink(missing_ok=True)
    return None


def _write_state(state):
    state_path().write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def plan(args):
    """把命令行参数变成待处理的 PDF 列表；批量（给目录）时跳过已完成的。"""
    pdfs, skipped = [], []
    for arg in args:
        is_batch = any(c.is_dir() for c in (Path(arg).expanduser(), home() / arg))
        for pdf in resolve(arg):
            if any(p.resolve() == pdf.resolve() for p in pdfs):
                continue
            path = find_config(pdf)
            if is_batch and path and is_done(config.load(path), path):
                skipped.append(pdf.name)
                continue
            pdfs.append(pdf)
    return pdfs, skipped


def worker(pdfs, log_path):
    """逐本处理（前台）。一本失败不影响下一本；模型服务不可用时整批停下。"""
    from .llm import ModelUnavailable
    from .pipeline import run
    from .preflight import PreflightFailed
    worker_lock = lock.Lock(home() / LOCK_NAME, "后台任务")
    try:
        worker_lock.acquire()
    except lock.Busy as e:
        print(f"没有开始：{e}。用 dt status 查看。")
        return [("未开始", "", str(e))]
    group = os.name != "nt" and os.getpgid(0) == os.getpid()  # 自己是进程组长时 dt stop 才按组停（连同 MinerU）
    state = {**lock.identity(), "group": group, "log": str(log_path), "started": time.time(),
             "todo": [p.name for p in pdfs], "current": None, "output": None}
    _write_state(state)
    results = []
    try:
        for pdf in pdfs:
            state.update(current=pdf.name, output=None, todo=state["todo"][1:])
            _write_state(state)
            try:
                path = ensure_config(pdf)
                cfg = config.load(path)
                state["output"] = str(cfg.output)
                _write_state(state)
                run(cfg)
                results.append(("完成", pdf.name, f"{cfg.output / 'zh.pdf'}（质检见 qa/report.md）"))
            except PreflightFailed as e:
                results.append(("体检未过", pdf.name, str(e)))
            except lock.Busy as e:
                results.append(("跳过", pdf.name, str(e)))
            except ModelUnavailable as e:
                results.append(("停止", pdf.name, f"{e}；启动模型服务后重新执行同一条命令即可续上"))
                break
            except Exception as e:
                traceback.print_exc()
                results.append(("失败", pdf.name, f"{type(e).__name__}: {e}"))
    finally:
        state_path().unlink(missing_ok=True)
        worker_lock.release()
    print("\n==== 汇总 ====")
    for status, name, detail in results:
        print(f"[{status}] {name}\n        {detail}")
    ok = all(status == "完成" for status, *_ in results)
    done = sum(status == "完成" for status, *_ in results)
    title = f"doctrans：{done} 本完成" + ("" if ok else f"，{len(results) - done} 本未完成")
    notify.send(title, "\n".join(f"[{status}] {name}" for status, name, _ in results), ok=ok)
    return results


def start(args, foreground=False):
    """dt <PDF 或目录>... 的入口。"""
    from .cli import env_check
    pdfs, skipped = plan(args)
    for name in skipped:
        print(f"跳过（已完成）：{name}")
    if not pdfs:
        print("没有需要处理的文件。")
        return
    busy = running()
    if busy:
        raise SystemExit(f"已有任务在后台运行（正在处理：{busy['current']}）。用 dt status 查看，等它结束，或 dt stop 停止。")
    path = find_config(pdfs[0])
    ok, lines = env_check(config.load(path) if path else config.machine())
    if not ok:
        raise SystemExit("运行环境有问题，未开始：\n" + "\n".join(lines))
    print(f"共 {len(pdfs)} 本，按顺序处理：")
    for k, pdf in enumerate(pdfs, 1):
        print(f"  {k}. {pdf.name}{'' if find_config(pdf) else '（新书：自动生成配置和术语表）'}")
    new = next((pdf for pdf in pdfs if not find_config(pdf)), None)
    if new:
        print(f"  想先看样例：dt stop 停下，再执行 dt trial \"{new.name}\"，只译约 20 页")
    logs = home() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / time.strftime("dt-%Y%m%d-%H%M%S.log")
    if foreground:
        worker(pdfs, log_path)
        return
    cmd = [sys.executable, "-m", "doctrans", "worker", "--log", str(log_path), *map(str, pdfs)]
    # Windows 上不用 DETACHED_PROCESS：没有控制台的进程再启动控制台程序（mineru.exe、powershell、tasklist），
    # 系统会给每个都弹一个新终端窗口。CREATE_NO_WINDOW 给后台任务一个看不见的控制台，子进程跟着用它。
    kw = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
          else {"start_new_session": True})
    with open(log_path, "w", encoding="utf-8") as out:
        subprocess.Popen(cmd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}, **kw)
    print(f"已在后台开始，关掉终端也不会中断（电脑不要睡眠）。\n  看进度：dt status\n  停止：  dt stop\n  日志：  {log_path}")


def _last_line(path, pattern=None):
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    lines = [ln for ln in lines if ln.strip() and (not pattern or re.search(pattern, ln))]
    return lines[-1] if lines else ""


def status():
    busy = running()
    if busy:
        minutes = (time.time() - busy["started"]) / 60
        print(f"后台运行中（{minutes:.0f} 分钟）：{busy['current']}")
        book_log = Path(busy["output"]) / "run.log" if busy.get("output") else None
        latest = max((p for p in (book_log, Path(busy["log"])) if p and p.exists()), key=lambda p: p.stat().st_mtime,
                     default=None)
        book_status = progress.read(busy["output"]) if busy.get("output") else None
        if book_status:
            print(f"  阶段：{progress.describe(book_status)}")
        if latest:
            print(f"  日志：{_last_line(latest)}")
        if busy["todo"]:
            print(f"  排队：{len(busy['todo'])} 本")
        print(f"  日志文件：{busy['log']}")
    else:
        print("没有正在运行的任务。")
    inbox = home() / "inbox"
    if not inbox.is_dir():
        return
    print(f"\n{inbox}：")
    configs = {cfg.input.resolve(): (path, cfg) for path, cfg in all_configs().items()}
    for pdf in inbox_pdfs(inbox):
        path, cfg = configs.get(pdf.resolve(), (None, None))
        if busy and pdf.name == busy["current"]:
            mark = "进行中"
        elif cfg is None:
            mark = "未开始"
        elif is_done(cfg, path):
            mark = "完成  "
        elif "[stop]" in _read(cfg.output / "qa" / "preflight.md"):
            mark = "体检未过"
        else:
            mark = "未完成"
        last = progress.read(cfg.output) if cfg and mark == "未完成" else None
        note = f"（上次停在：{progress.describe(last)}）" if last and last.get("stage") == "失败" else ""
        print(f"  [{mark}] {pdf.name}{note}")


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def stop():
    busy = running()
    if not busy:
        print("没有正在运行的任务。")
        return
    if lock.is_foreign(busy):
        print(f"任务在另一个容器或宿主机上运行（当时在处理：{busy['current']}），这里停不了它的进程："
              "到运行它的终端按 Ctrl+C，或用 docker ps 找到那个容器后 docker stop。")
        return
    pid = busy["pid"]
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        try:
            if busy.get("group") and os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)  # 后台任务自成一组：连同它启动的 MinerU 一起停
            else:
                os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass  # 恰好刚结束
    state_path().unlink(missing_ok=True)
    (home() / LOCK_NAME).unlink(missing_ok=True)
    print(f"已停止（当时在处理：{busy['current']}）。已翻译的段落都在缓存里，重新执行同一条命令即可续上。")


KEEP = {"zh.pdf", "bi.pdf", "qa"}  # dt purge 默认保留：成品和质检报告


def _size(path):
    if path.is_file() or path.is_symlink():
        return path.lstat().st_size
    return sum(p.lstat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def _remove(path):
    import shutil
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _config_for(arg):
    """purge 的目标 → 配置路径：先按 PDF 找（同 dt <书>），原文已经移走时按配置名找。"""
    try:
        pdfs = resolve(arg)
    except SystemExit:
        pdfs = []
    paths = [p for p in map(find_config, pdfs) if p]
    if not paths:
        stem = _norm(Path(arg).name)
        paths = [p for p in all_configs() if _norm(p.stem) == stem]
    if not paths:
        raise SystemExit(f"找不到「{arg}」的配置：dt purge 只清理 doctrans 处理过的书")
    return paths


OUTPUT_MARKS = ("status.json", "run.log", "translate_cache.jsonl", "zh.pdf", "zh.md")  # doctrans 输出目录里才有的文件


def _check_purgeable(cfg, cfg_path):
    """配置的 output 是手写的：指到家目录、工作区或放原文的目录时，「删掉输出目录」就成了删掉别的东西。
    不像 doctrans 输出目录的一律不删。"""
    out = cfg.output.resolve()
    workspace = home().resolve()
    protected = {Path(out.anchor), Path.home().resolve(), workspace, *workspace.parents,
                 *(workspace / d for d in ("work", "inbox", "configs", "glossary", "logs"))}
    if out in protected or out in Path.home().resolve().parents:
        raise SystemExit(f"{cfg_path}：output = {out} 是家目录或工作区本身，不删。请把 output 改成这本书自己的目录")
    if Path(cfg.input).resolve().is_relative_to(out):
        raise SystemExit(f"{cfg_path}：原文 {cfg.input} 在输出目录 {out} 里面，不删（会连原文一起删掉）")
    if out.is_dir() and not any((out / m).exists() for m in OUTPUT_MARKS) and not any(out.glob("source_*.md")):
        raise SystemExit(f"{cfg_path}：{out} 里没有 doctrans 生成的文件（{'、'.join(OUTPUT_MARKS)}），不像输出目录，不删")


def purge_plan(args, everything=False, mineru=False):
    """[(路径, 说明)]：要删的东西。原文 PDF 和 glossary/common 永远不动；输出目录可疑时整个停下（_check_purgeable）。"""
    items = []
    for arg in args:
        for cfg_path in _config_for(arg):
            cfg = config.load(cfg_path)
            _check_purgeable(cfg, cfg_path)
            if everything:
                items += [(cfg.output, "输出目录（含成品）"), (Path(cfg_path), "配置")]
                gl = home() / "glossary" / Path(cfg_path).stem
                if gl.is_dir() and gl.name != "common":
                    items.append((gl, "自动生成的术语表"))
            elif cfg.output.is_dir():
                items += [(p, "中间文件") for p in sorted(cfg.output.iterdir()) if p.name not in KEEP]
    if mineru:
        blobs = Path.home() / ".mineru" / "blobs"
        if blobs.is_dir():
            items += [(p, "MinerU 文档副本") for p in sorted(blobs.iterdir())]
        # 以前每导出一张图 MinerU 就在这里留一份，它自己不清理
        items.append((Path.home() / ".mineru" / "doclib" / "temp" / "read-assets", "MinerU 导出图片的副本"))
    return [(p, why) for p, why in items if p.exists() or p.is_symlink()]


def _mineru_running(cfg_paths):
    """MinerU 本地服务是否在运行（在运行时它可能正在写 blobs）。找不到 mineru 命令时当作没在运行。"""
    bins = {config.load(p).mineru for p in cfg_paths} or {"mineru"}
    for mineru in bins:
        try:
            out = subprocess.run([mineru, "server", "status"], capture_output=True, text=True, timeout=60,
                                 env=parse.mineru_env())
        except (OSError, subprocess.SubprocessError):
            continue
        text = out.stdout + out.stderr
        if "not running" not in text and "running" in text.lower():
            return mineru
    return None


def purge(args, everything=False, mineru=False, yes=False, ask=input):
    """删除书稿留在本机的副本。默认只删中间文件（解析结果、图片、译文缓存、HTML、日志），保留成品 PDF 和质检报告；
    --all 连输出目录、配置和自动生成的术语表一起删；--mineru 清空 MinerU 存的文档副本（~/.mineru/blobs）和导出图片的副本。"""
    if not args and not mineru:
        raise SystemExit("要指定书（如 dt purge \"书名.pdf\"），或 --mineru 清理 MinerU 的文档副本")
    busy = running()
    if busy:
        raise SystemExit(f"后台任务正在运行（{busy['current']}），等它结束或 dt stop 后再清理")
    if mineru:
        held = _mineru_running(list(all_configs()))
        if held:
            raise SystemExit(f"MinerU 本地服务正在运行，可能在写文档副本：先执行 {held} server stop")
    items = purge_plan(args, everything, mineru)
    if not items:
        print("没有需要清理的文件。")
        return []
    total = sum(_size(p) for p, _ in items)
    print("将删除：")
    for path, why in items:
        print(f"  [{why}] {path}")
    print(f"共 {len(items)} 项，{total / 1024 ** 2:.0f} MB。原文 PDF 不会删除。")
    if not everything and args:
        print("删除后不能再只重排版（dt render）；要改译文需重新解析和翻译。")
    if not yes:
        if not sys.stdin.isatty():
            raise SystemExit("没有确认：非交互运行时加 --yes")
        if ask("确认删除？输入 yes：").strip().lower() != "yes":
            print("已取消。")
            return []
    outputs = {p.parent for p, why in items if why == "中间文件"} | {p for p, why in items if why == "输出目录（含成品）"}
    locks = [lock.Lock(out / ".lock", f"输出目录 {out}") for out in outputs if out.is_dir()]
    try:
        for held in locks:
            held.acquire()  # 有进程正在写这本书时 Busy，不删
        for path, _ in items:
            if path.name != ".lock":
                _remove(path)
    finally:
        for held in locks:
            held.release()
        for out in outputs:
            if everything and out.is_dir() and not any(out.iterdir()):
                out.rmdir()
    print("已清理。")
    return items
