"""命令行入口（doctrans 与 dt 等价）。日常只需要：
  dt <PDF/EPUB/Word 文件名或路径>             翻译一本（找不到时到工作区 inbox/ 里找），后台运行
  dt trial <书>                               先试译第一章的开头，几分钟看到成品的样子
  dt inbox                                   按顺序翻译 inbox 里所有没完成的书
  dt status / dt stop                        看进度 / 停止（已翻译的段落有缓存，重跑即续上）
  dt purge <书> [--all] / dt purge --mineru   删除书稿留在本机的副本（中间文件 / 整本 / MinerU 的副本）
高级用法：
  doctrans inspect  <pdf/epub/docx>...       体检并生成配置草稿（默认写到 ./configs/）
  doctrans glossary <配置> <索引起-止页> -o 输出.csv    从书后索引生成术语表
  doctrans run      <配置>...                 批量执行（逐份排队，一份失败不影响后面的）
  doctrans render   <配置>...                 只用缓存重新排版，不调模型
  doctrans terms    <配置>...                 找出一词多译，写成 terms.csv 供核对；render 时按它统一，不重译
  doctrans doctor   [配置]                    检查 MinerU 本地模式、遥测、模型服务、字体
"""
import argparse
import subprocess
import sys
import traceback
from pathlib import Path

from . import config


def cmd_inspect(args):
    from .inspect_pdf import inspect
    for pdf in args.pdf:
        inspect(pdf, args.configs)


def cmd_glossary(args):
    from .glossary import build
    cfg = config.load(args.config)
    first, last = (int(x) for x in args.pages.split("-"))
    build(cfg, first, last, Path(args.output).resolve())


def cmd_run(args, offline=False, collect_terms=False):
    from .llm import ModelUnavailable
    from .lock import Busy
    from .pipeline import run
    from .preflight import PreflightFailed
    failed = []
    for path in args.config:
        try:
            run(config.load(path), offline=offline, collect_terms=collect_terms)
        except (ModelUnavailable, PreflightFailed, Busy) as e:
            print(f"[{Path(path).stem}] {e}")
            failed.append(path)
        except Exception:
            traceback.print_exc()
            failed.append(path)
    if failed:
        print("失败: " + ", ".join(failed))
        sys.exit(1)


def env_check(cfg):
    """检查 MinerU 本地模式和遥测、模型服务、字体、提交钩子。返回 (必要项是否都通过, 每项一行说明)。"""
    import os

    from .llm import ModelUnavailable, api_key, check_endpoint, has_model, list_models
    from .parse import check_local_only
    from .render import font_faces, system_cjk_family
    ok, lines = True, []
    try:
        listen = "只监听本机" if check_local_only(cfg.mineru) else "监听地址本平台查不了"
        lines.append(f"MinerU   本地模式、遥测已关、{listen}  ✓ ({cfg.mineru})")
    except (SystemExit, FileNotFoundError) as e:
        lines.append(f"MinerU   ✗ {e}")
        ok = False
    try:
        check_endpoint(cfg.llm_url, cfg.allow_remote)
        models_url, names = list_models(cfg.llm_url, key=api_key(cfg.api_key_env), allow_remote=cfg.allow_remote)
        found = has_model(cfg.model, names)
        mark = f"{cfg.model} ✓" if found else f"✗ 未找到 {cfg.model}，现有 {names}"
        lines.append(f"模型服务 {models_url} {mark}")
        ok &= found
    except (ModelUnavailable, ValueError) as e:
        lines.append(f"模型服务 ✗ {e}")
        ok = False
    except OSError as e:
        lines.append(f"模型服务 ✗ {e}（Ollama 没启动？）")
        ok = False
    lines += ollama_parallel_hint(cfg)
    from . import perms
    from .auto import home
    for path in perms.private_dirs(home()):
        mode = perms.exposed(path)
        if mode is not None:
            lines.append(f"权限     {path} 是 {mode:o}，同一台机器上的其他账户能读到书稿和译文：执行 dt setup 改成 700")
    proxies = sorted(k for k in os.environ if k.lower() in ("http_proxy", "https_proxy", "all_proxy"))
    if proxies:
        lines.append(f"代理     检测到 {', '.join(proxies)}：doctrans 不走代理，书稿直接发往模型地址 ✓")
    faces = font_faces(cfg.font_regular, cfg.font_bold)
    family = None if faces else system_cjk_family()
    lines.append("字体     " + ("按文件声明 ✓" if faces else f"系统字体 {family} ✓" if family
                                else "没找到中文字体（Windows 的微软雅黑、macOS 的苹方或冬青黑体、Linux 的 Noto Sans CJK），成品里的中文可能显示成方框"))
    try:
        hooks = subprocess.run(["git", "-C", str(Path(__file__).parent), "config", "core.hooksPath"], check=True,
                               capture_output=True, text=True, timeout=10).stdout.strip()
        lines.append("提交检查 已启用 ✓" if hooks == ".githooks" else
                     f"提交检查 core.hooksPath 是 {hooks!r}，不是 .githooks（在仓库里执行 git config core.hooksPath .githooks）")
    except (subprocess.SubprocessError, FileNotFoundError):
        lines.append("提交检查 未启用（在仓库里执行 git config core.hooksPath .githooks）")
    return ok, lines


def ollama_parallel_hint(cfg):
    """本机 Ollama 同时只处理 OLLAMA_NUM_PARALLEL 个请求，多出的排队，排队时间也算进每个请求的超时。
    只对本机地址做（别的机器上的设置读不到）；只提示，不算失败。"""
    import ipaddress
    from urllib.parse import urlsplit

    from .sysinfo import service_env
    host = urlsplit(cfg.llm_url).hostname or ""
    try:
        local = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = False
    if not local:
        return []
    value = service_env("ollama", "OLLAMA_NUM_PARALLEL")
    # 不给固定建议：多开处理槽快不快看机器。模型放不下显存时（16 GB 跑 qwen4）开 4 个只快约 14%，每个槽的上下文还减半；
    # 只开 1 个时请求在服务端排队，模型一直有活干，排队时间远小于 900 秒的超时
    if value is None:
        return [f"并发     Ollama 用默认的处理槽数（通常 1 个）；配置 parallel = {cfg.parallel} 的请求在服务端排队，正常 ✓"
                "（多开处理槽是否更快看显卡和模型，见手册 3.3）"]
    try:
        n = int(value)
    except ValueError:
        return [f"并发     Ollama 的 OLLAMA_NUM_PARALLEL={value!r} 不是整数"]
    return [f"并发     Ollama OLLAMA_NUM_PARALLEL={n}，配置 parallel = {cfg.parallel} ✓"]


def cmd_doctor(args):
    cfg = config.load(args.config) if args.config else config.machine()
    ok, lines = env_check(cfg)
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


def main():
    from . import auto
    prog = Path(sys.argv[0]).stem if Path(sys.argv[0]).stem in ("dt", "doctrans") else "doctrans"
    p = argparse.ArgumentParser(prog=prog, description="本地批量翻译长篇 PDF / EPUB / Word 为中文并重排成书",
                                epilog=f"常用：{prog} trial \"书名.pdf\"    {prog} \"书名.pdf\"    {prog} inbox    {prog} status    {prog} stop")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("translate", help="翻译 PDF/EPUB/Word 或目录里的所有 PDF/EPUB/Word（默认动作，可省略这个词）")
    s.add_argument("target", nargs="+", help="PDF/EPUB/Word 文件名或路径，或目录（如 inbox）")
    s.add_argument("--fg", action="store_true", help="在前台运行（默认转到后台）")
    s.set_defaults(func=lambda a: auto.start(a.target, foreground=a.fg))
    s = sub.add_parser("trial", help="试译第一章的开头（约 20 页），几分钟看到成品的样子")
    s.add_argument("book", help="PDF/EPUB/Word 文件名或路径")
    s.set_defaults(func=lambda a: __import__("doctrans.trial", fromlist=["start"]).start(a.book))
    s = sub.add_parser("status", help="查看后台任务进度和 inbox 里各本书的状态")
    s.set_defaults(func=lambda a: auto.status())
    s = sub.add_parser("stop", help="停止后台任务")
    s.set_defaults(func=lambda a: auto.stop())
    s = sub.add_parser("purge", help="删除书稿在本机的副本：中间文件、整本书、MinerU 的文档副本")
    s.add_argument("target", nargs="*", help="书（PDF/EPUB/Word 文件名、路径或配置名）")
    s.add_argument("--all", action="store_true", help="连成品 PDF、配置和自动生成的术语表一起删（原文不删）")
    s.add_argument("--mineru", action="store_true", help="清空 MinerU 存的文档副本 ~/.mineru/blobs")
    s.add_argument("-y", "--yes", action="store_true", help="不再确认")
    s.set_defaults(func=lambda a: auto.purge(a.target, everything=a.all, mineru=a.mineru, yes=a.yes))
    s = sub.add_parser("worker", help="（内部使用）后台任务的执行进程")
    s.add_argument("--log", required=True)
    s.add_argument("pdf", nargs="+")
    s.set_defaults(func=lambda a: auto.worker([Path(x) for x in a.pdf], a.log))
    s = sub.add_parser("inspect", help="体检 PDF、EPUB 或 Word，生成配置草稿")
    s.add_argument("pdf", nargs="+")
    s.add_argument("--configs", default="configs", help="配置草稿目录（默认 ./configs）")
    s.set_defaults(func=cmd_inspect)
    s = sub.add_parser("glossary", help="从书后索引生成术语表")
    s.add_argument("config")
    s.add_argument("pages", help="索引页范围，如 1035-1052")
    s.add_argument("-o", "--output", required=True, help="输出 CSV，建议放在配置里 glossaries 指向的目录")
    s.set_defaults(func=cmd_glossary)
    s = sub.add_parser("run", help="解析、翻译、排版、质检（可断点续跑）")
    s.add_argument("config", nargs="+")
    s.set_defaults(func=cmd_run)
    s = sub.add_parser("render", help="只用缓存重新排版，不调模型")
    s.add_argument("config", nargs="+")
    s.set_defaults(func=lambda a: cmd_run(a, offline=True))
    s = sub.add_parser("terms", help="找出一词多译（「更改请求 / 变更请求」），写成 terms.csv 和预览；核对后运行 render 统一，不重译")
    s.add_argument("config", nargs="+")
    s.set_defaults(func=lambda a: cmd_run(a, offline=True, collect_terms=True))
    s = sub.add_parser("setup", help="装好依赖后的本机配置：建工作区、把 MinerU 锁成本地模式，并说明还差什么（不联网）")
    s.set_defaults(func=lambda a: __import__("doctrans.setup_env", fromlist=["cmd_setup"]).cmd_setup(a))
    s = sub.add_parser("doctor", help="检查运行环境")
    s.add_argument("config", nargs="?")
    s.set_defaults(func=cmd_doctor)
    argv = sys.argv[1:] or ["status"]
    if argv[0] not in sub.choices and not argv[0].startswith("-"):
        argv = ["translate", *argv]  # dt 书名.pdf 等同于 dt translate 书名.pdf
    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
