"""dt setup：装好依赖之后的本机配置，一条命令做完 README 里要手敲的几步，并说明还差什么。
只改本机设置、只读本机状态，不联网：要下载的东西（MinerU、它的模型、Pango）只给出命令，由安装脚本或用户自己执行。"""
import importlib
import os
import platform
import shutil
import subprocess
from pathlib import Path

from . import parse, perms
from .pango import homebrew_libraries

MINERU_VERSION = "4.5.6"  # 已验证的 MinerU 版本，和 docs/dependencies.md 第 2 节一致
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


def models_ready(mineru, models, run=subprocess.run):
    """MinerU 当前版本要用的模型齐不齐（mineru-kit models verify，不联网）。升级后可能要换一套模型，
    目录里有旧版本的不算数。命令跑不起来时退回看目录是不是空的。"""
    if not (models.is_dir() and any(models.iterdir())):
        return False
    try:
        return run([str(Path(mineru).with_stem("mineru-kit")), "models", "verify", "--tier", "standard"],
                   capture_output=True, text=True, timeout=parse.QUICK, env=parse.mineru_env()).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def setup(home, mineru="mineru", log=print, run=subprocess.run, which=shutil.which, mineru_home=None):
    """返回 (是否都就绪, 还要用户做的事)。每一步都能重复执行。"""
    todo = []
    for sub in WORKSPACE:
        (home / sub).mkdir(parents=True, exist_ok=True)
    log(f"工作区   {home}（inbox、configs、glossary/common、work）✓")
    for path in (home, mineru_home or Path.home() / ".mineru"):
        was = perms.lock_down(path)
        if was is not None:
            log(f"权限     {path} 原来是 {was:o}，同一台机器上的其他账户能读到书稿和译文：改成 700（只有本人能访问）✓")

    if not which(mineru):
        log("MinerU   ✗ 没找到")
        todo.append(f"安装 MinerU：{mineru_install_hint()}")
    else:
        version = mineru_version(mineru, run)
        if version != MINERU_VERSION:
            log(f"MinerU   版本 {version or '读不出'}，已验证的是 {MINERU_VERSION}")
            todo.append(f"换成已验证版本：uv tool install --force --python 3.12 mineru=={MINERU_VERSION}")
        mineru_home = mineru_home or Path.home() / ".mineru"
        mineru_home.mkdir(mode=perms.PRIVATE, exist_ok=True)
        try:  # 设置写在 MinerU 自己的配置里，本地服务要在运行；从 ~/.mineru 启动，文档副本不落到别处
            parse.start_server(mineru, mineru_home)
            parse._run([mineru, "config", "set", "parse_server.local.mode", "managed"], parse.QUICK, check=True)
            parse._run([mineru, "telemetry", "disable"], parse.QUICK, check=True)
            listen_checked = parse.check_local_only(mineru)
            log("MinerU   本地模式、遥测已关" + ("、只监听本机" if listen_checked else "（本平台查不了监听地址）") + " ✓")
        except (RuntimeError, subprocess.CalledProcessError, SystemExit) as e:
            log(f"MinerU   ✗ 没能锁定为本地模式：{e}")
            todo.append("手动执行 mineru config set parse_server.local.mode managed 和 mineru telemetry disable")
        models = mineru_home / "models"
        if models_ready(mineru, models, run):
            log(f"模型文件 MinerU 的模型已在 {models} ✓")
        else:
            log("模型文件 MinerU 的模型没下载，或缺当前版本要用的（全新下载约 2 GB，升级只补缺的）")
            todo.append("下载 MinerU 的模型：mineru-kit models download --tier standard（或第一次解析时自动下载）")

    try:
        with homebrew_libraries():
            importlib.import_module("weasyprint")
        log("排版库   WeasyPrint 和 Pango 可用 ✓")
    except (ImportError, OSError) as e:
        log(f"排版库   ✗ {str(e).splitlines()[0][:120]}")
        todo.append(f"安装 Pango：{pango_hint()}")

    if os.environ.get("DOCTRANS_HOME") is None and home != Path("~/doctrans-data").expanduser().resolve():
        todo.append(f"设环境变量 DOCTRANS_HOME={home}")
    return not todo, todo


DEFAULTS_TEMPLATE = """\
# doctrans 全机默认配置：所有书共用，dt setup 生成，可以随便改。
# 书的配置里写了同名字段时以书的为准；环境变量 DOCTRANS_LLM_URL 又优先于两者。
# 这里只能写 [llm]、[render]、[mineru]、[qa]；页码、语言、术语表这些每本书不同的设置写在 configs/ 里。改完执行 dt setup 检查。

[llm]
url = "{url}"
model = "{model}"
# 模型服务上现有的模型：{available}
# 怎么选（手册 3.3）：能整个放进显存的最快；16 GB 显卡上，12B 级或 35B-A3B 这类 MoE 模型比 27B 快几倍；27B 级适合 24 GB 以上的显卡。
# parallel = 4   # 同时发几个请求；Ollama 只开 1 个处理槽（OLLAMA_NUM_PARALLEL）时多出的请求排队

# [render]
# font_regular = "/path/to/regular.ttc"   # 不写时自动找微软雅黑、苹方、Noto Sans CJK；写的话粗体也要写
# font_bold = "/path/to/bold.ttc"
"""


def pick_model(default, names):
    """模板里默认填的模型：代码默认的那个在服务上就用它，否则用服务上第一个不是向量模型的。"""
    from .llm import has_model, is_embedding
    if has_model(default, names):
        return default
    return next((n for n in names if not is_embedding(n)), default)


def write_defaults(path, cfg, list_models=None):
    """没有全机默认配置时按模型服务上已有的模型写一份模板。已有的不动。返回是否新写了。"""
    if path.exists():
        return False
    from .llm import api_key, is_embedding
    if list_models is None:
        from .llm import list_models
    try:
        _, names = list_models(cfg.llm_url, key=api_key(cfg.api_key_env), allow_remote=cfg.allow_remote)
    except Exception:  # 连不上模型服务时照样写模板，模型名用代码默认值
        names = []
    chat = [n for n in names if not is_embedding(n)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DEFAULTS_TEMPLATE.format(url=cfg.llm_url, model=pick_model(cfg.model, names),
                                             available="、".join(chat) or "（没连上模型服务，读不到）"), encoding="utf-8")
    return True


def pinned_books(configs_dir, model):
    """书的配置里写死了、和默认不同的模型：[(配置名, 模型)]。读不了的配置略过（运行时会报具体错误）。"""
    import tomllib
    out = []
    for path in sorted(configs_dir.glob("*.toml")):
        try:
            pinned = tomllib.loads(path.read_text(encoding="utf-8")).get("llm", {}).get("model")
        except (OSError, ValueError):
            continue
        if pinned and pinned != model:
            out.append((path.name, pinned))
    return out


def cmd_setup(args):
    from . import auto, cli, config
    home = auto.home()
    defaults = config.defaults_path()
    created = write_defaults(defaults, config.machine())
    cfg = config.machine()
    print(f"默认配置 {defaults}（{'新建，' if created else ''}模型 {cfg.model}，所有书共用）")
    ok, todo = setup(home, mineru=cfg.mineru)
    print()
    _, lines = cli.env_check(cfg)
    print("\n".join(line for line in lines if line.startswith(("模型服务", "并发", "字体", "代理"))))
    pinned = pinned_books(home / "configs", cfg.model)
    if pinned:
        print(f"\n这些书的配置里写死了别的模型，不跟默认的 {cfg.model} 走（要跟默认走，删掉它们 [llm] 里的 model 那一行）：")
        print("\n".join(f"  {name}：{model}" for name, model in pinned))
    print()
    if any(line.startswith("模型服务") and "✗" in line for line in lines):
        ok = False
        todo.append(f"准备模型服务：本机装 Ollama 后执行 ollama pull {cfg.model}，或在 {defaults} 里把 model 改成已有的模型；"
                    "模型在另一台机器上时，把那里的 url 改成它的地址（如 http://192.168.x.x:11434/v1/chat/completions），"
                    "或设环境变量 DOCTRANS_LLM_URL")
    if todo:
        print("还差这几步：")
        print("\n".join(f"  {n}. {t}" for n, t in enumerate(todo, 1)))
        print("做完再执行一次 dt setup。")
    else:
        print(f"本机准备好了。把 PDF / EPUB / Word 放进 {home / 'inbox'}，然后执行：dt \"书名.pdf\"")
        print(f"换模型或模型服务地址：改 {defaults}，所有书都生效。")
    raise SystemExit(0 if ok else 1)
