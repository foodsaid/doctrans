"""dt setup：装好依赖之后的本机配置，一条命令做完 README 里要手敲的几步，并说明还差什么。
只改本机设置、只读本机状态，不联网：要下载的东西（MinerU、它的模型、Pango）只给出命令，由安装脚本或用户自己执行。"""
import importlib
import os
import platform
import shutil
import subprocess
from pathlib import Path

from . import parse

MINERU_VERSION = "4.4.4"  # 已验证的 MinerU 版本，和 docs/dependencies.md 第 2 节一致
WORKSPACE = ("inbox", "configs", "glossary/common", "work")


def mineru_install_hint():
    return f"uv tool install --python 3.12 mineru=={MINERU_VERSION}"


def pango_hint():
    system = platform.system()
    if system == "Darwin":
        return "brew install pango"
    if system == "Windows":
        return ("winget install --id MSYS2.MSYS2 -e，然后 C:\\msys64\\usr\\bin\\bash.exe -lc "
                "\"pacman -Sy --noconfirm --needed mingw-w64-x86_64-pango\"，"
                "再设环境变量 WEASYPRINT_DLL_DIRECTORIES=C:\\msys64\\mingw64\\bin")
    return "用系统包管理器安装 Pango（如 sudo apt install libpango-1.0-0 libpangoft2-1.0-0）"


def mineru_version(mineru, run=subprocess.run):
    """读 mineru --version 的版本号；读不出返回 None。"""
    try:
        out = run([mineru, "--version"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    words = (out.stdout + out.stderr).replace(",", " ").split()
    return next((w.lstrip("v") for w in words if w.lstrip("v")[:1].isdigit() and "." in w), None)


def setup(home, mineru="mineru", log=print, run=subprocess.run, which=shutil.which, mineru_home=None):
    """返回 (是否都就绪, 还要用户做的事)。每一步都能重复执行。"""
    todo = []
    for sub in WORKSPACE:
        (home / sub).mkdir(parents=True, exist_ok=True)
    log(f"工作区   {home}（inbox、configs、glossary/common、work）✓")

    if not which(mineru):
        log("MinerU   ✗ 没找到")
        todo.append(f"安装 MinerU：{mineru_install_hint()}")
    else:
        version = mineru_version(mineru, run)
        if version != MINERU_VERSION:
            log(f"MinerU   版本 {version or '读不出'}，已验证的是 {MINERU_VERSION}")
            todo.append(f"换成已验证版本：uv tool install --force --python 3.12 mineru=={MINERU_VERSION}")
        mineru_home = mineru_home or Path.home() / ".mineru"
        mineru_home.mkdir(exist_ok=True)
        try:  # 设置写在 MinerU 自己的配置里，本地服务要在运行；从 ~/.mineru 启动，文档副本不落到别处
            parse._run([mineru, "server", "start"], parse.QUICK, cwd=mineru_home)
            parse._run([mineru, "config", "set", "parse_server.local.mode", "managed"], parse.QUICK, check=True)
            parse._run([mineru, "telemetry", "disable"], parse.QUICK, check=True)
            listen_checked = parse.check_local_only(mineru)
            log("MinerU   本地模式、遥测已关" + ("、只监听本机" if listen_checked else "（本平台查不了监听地址）") + " ✓")
        except (RuntimeError, subprocess.CalledProcessError, SystemExit) as e:
            log(f"MinerU   ✗ 没能锁定为本地模式：{e}")
            todo.append("手动执行 mineru config set parse_server.local.mode managed 和 mineru telemetry disable")
        models = mineru_home / "models"
        if models.is_dir() and any(models.iterdir()):
            log(f"模型文件 MinerU 的模型已在 {models} ✓")
        else:
            log("模型文件 MinerU 的模型还没下载（约 2 GB）")
            todo.append("下载 MinerU 的模型：mineru-kit models download --tier standard（或第一次解析时自动下载）")

    try:
        importlib.import_module("weasyprint")
        log("排版库   WeasyPrint 和 Pango 可用 ✓")
    except (ImportError, OSError) as e:
        log(f"排版库   ✗ {str(e).splitlines()[0][:120]}")
        todo.append(f"安装 Pango：{pango_hint()}")

    if os.environ.get("DOCTRANS_HOME") is None and home != Path("~/doctrans-data").expanduser().resolve():
        todo.append(f"设环境变量 DOCTRANS_HOME={home}")
    return not todo, todo


def cmd_setup(args):
    from . import auto, cli, config
    home = auto.home()
    cfg = config.Config(input=Path("."), output=Path("."))
    ok, todo = setup(home, mineru=cfg.mineru)
    print()
    _, lines = cli.env_check(cfg)
    print("\n".join(line for line in lines if line.startswith(("模型服务", "并发", "字体", "代理"))))
    print()
    if any(line.startswith("模型服务") and "✗" in line for line in lines):
        ok = False
        todo.append(f"准备模型服务：本机装 Ollama 后执行 ollama pull {cfg.model}；模型在另一台机器上时，"
                    "设环境变量 DOCTRANS_LLM_URL 指向它（如 http://192.168.x.x:11434/v1/chat/completions），"
                    "或写进每本书配置的 [llm] url")
    if todo:
        print("还差这几步：")
        print("\n".join(f"  {n}. {t}" for n, t in enumerate(todo, 1)))
        print("做完再执行一次 dt setup。")
    else:
        print(f"本机准备好了。把 PDF / EPUB / Word 放进 {home / 'inbox'}，然后执行：dt \"书名.pdf\"")
        print("模型服务在另一台机器上时，在配置的 [llm] 里写它的地址，或设环境变量 DOCTRANS_LLM_URL。")
    raise SystemExit(0 if ok else 1)
