"""每份文档一个 TOML 配置。相对路径以配置文件所在目录为基准。字段说明见 examples/example.toml。"""
import glob
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    input: Path
    output: Path
    pages: str = "all"
    source_lang: str = "German"
    domain: str = ""
    ui_labels: str = "auto"  # 界面名称：auto 由模型决定；translate 译成中文；both 中文后括号带原文
    glossaries: list[Path] = field(default_factory=list)
    chapter_words: list[str] = field(default_factory=lambda: ["Kapitel", "Anhang"])
    figure_word: str = "Abbildung"
    headings: str = "numbers"  # numbers：按「3.1」式编号定标题层级；bookmarks：按 PDF 书签，没收录的按编号补；contents：按印刷目录（没有书签的 PDF）；fonts：按字号（书签、编号、印刷目录都没有的 PDF）；markdown：EPUB / Word 按原标题层级
    # 环境变量 DOCTRANS_LLM_URL 优先于配置里的 [llm] url：容器方式里统一指向 http://ollama:11434，宿主机生成的配置不用改
    llm_url: str = field(default_factory=lambda: os.environ.get("DOCTRANS_LLM_URL", "http://localhost:11434/v1/chat/completions"))
    model: str = "qwen4"  # 16 GB 显卡上又快又好的 MoE 模型；24 GB 以上可换 27B 级稠密模型
    batch: int = 8
    parallel: int = 4
    allow_remote: bool = False  # 模型地址默认只能是本机或私网；公网服务要显式打开
    api_key_env: str = ""  # 模型服务需要 API key 时：存放 key 的环境变量名（key 本身不写进配置）
    # 容器用 DOCTRANS_MINERU_BIN 覆盖配置中可能存在的宿主机绝对路径
    mineru: str = field(default_factory=lambda: os.environ.get("DOCTRANS_MINERU_BIN", "mineru"))
    bilingual: bool = True
    preflight: str = "stop"  # 翻译前结构体检发现严重问题时：stop 停下（不调模型）；warn 只记录
    min_pages: float = 0.2  # PDF 选中的页少于全书的这个比例时，体检报 stop（多半是页码范围算错了）；0 不检查
    accuracy: str = "rules"  # 译文准确性检查：rules 只用规则；review 再让模型复核可疑段和关键段；fix 查出的错带着原因重译，复查通过才替换
    review_model: str = ""  # 复核用的模型，空着就用翻译的模型
    trial: bool = False  # 试译（见 trial.py），由程序设置，不写在配置里
    font_regular: str = ""
    font_bold: str = ""
    page_size: list | None = None  # [宽, 高]（pt）。PDF 默认取原书开本，Word 取文档页面，EPUB 默认 6×9 英寸

    @property
    def name(self):
        return self.output.parent.name if self.trial else self.output.name  # 试译放在「书名/trial」里

    @property
    def is_epub(self):
        return Path(self.input).suffix.lower() == ".epub"

    @property
    def is_docx(self):
        return Path(self.input).suffix.lower() == ".docx"


# 全机默认配置（DOCTRANS_HOME 下的 doctrans.toml）里只能写这些：和机器有关、每本书都一样的设置
MACHINE_KEYS = {
    "llm": ("url", "model", "batch", "parallel", "allow_remote", "api_key_env"),
    "render": ("bilingual", "font_regular", "font_bold"),
    "mineru": ("bin",),
    "qa": ("preflight", "min_pages", "accuracy", "review_model"),
}


def home():
    """数据工作区：环境变量 DOCTRANS_HOME，默认 ~/doctrans-data。"""
    return Path(os.environ.get("DOCTRANS_HOME", "~/doctrans-data")).expanduser().resolve()


def defaults_path():
    return home() / "doctrans.toml"


def read_defaults(path=None):
    """读全机默认配置，没有这个文件时返回 {}。写了不该写在这里的字段时停下，免得以为生效了。"""
    path = Path(path) if path else defaults_path()
    if not path.is_file():
        return {}
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    for section, values in raw.items():
        allowed = MACHINE_KEYS.get(section)
        if allowed is None or not isinstance(values, dict):
            raise SystemExit(f"{path}: 只能写 [llm]、[render]、[mineru]、[qa] 这几节，{section!r} 是每本书自己的设置，写在书的配置里")
        extra = sorted(set(values) - set(allowed))
        if extra:
            raise SystemExit(f"{path}: [{section}] 里只能写 {'、'.join(allowed)}；{'、'.join(extra)} 写在书的配置里")
    return raw


def _apply(cfg, raw, base):
    """把一份配置里写了的字段覆盖到 cfg 上。相对路径以 base 为基准。"""
    s, llm, mineru, render, qa = (raw.get(k, {}) for k in ("structure", "llm", "mineru", "render", "qa"))
    for key in ("pages", "source_lang", "domain", "ui_labels"):
        if key in raw:
            setattr(cfg, key, raw[key])
    for section, keys in ((s, ("chapter_words", "figure_word", "headings")),
                          (llm, ("model", "batch", "parallel", "allow_remote", "api_key_env")),
                          (render, ("bilingual", "font_regular", "font_bold", "page_size")),
                          (qa, ("preflight", "min_pages", "accuracy", "review_model"))):
        for key in keys:
            if key in section:
                setattr(cfg, key, section[key])
    if "url" in llm:
        cfg.llm_url = llm["url"]
    if "bin" in mineru:
        cfg.mineru = str((base / mineru["bin"]).resolve()) if "/" in mineru["bin"] else mineru["bin"]


def _apply_env(cfg):
    # 环境变量优先于所有配置文件：容器方式里统一指向容器内的服务，宿主机生成的配置不用改
    if os.environ.get("DOCTRANS_LLM_URL"):
        cfg.llm_url = os.environ["DOCTRANS_LLM_URL"]
    if os.environ.get("DOCTRANS_MINERU_BIN"):
        cfg.mineru = os.environ["DOCTRANS_MINERU_BIN"]


def _with_defaults(cfg, defaults=None):
    path = Path(defaults) if defaults else defaults_path()
    raw = read_defaults(path)
    if raw:
        _apply(cfg, raw, path.parent)
        _validate(cfg, path)
    return cfg


def machine(defaults=None):
    """不针对哪本书的配置（环境检查、dt setup 用）：代码默认值 + 全机默认配置 + 环境变量。"""
    cfg = _with_defaults(Config(input=Path("."), output=Path(".")), defaults)
    _apply_env(cfg)
    return cfg


def load(path, defaults=None):
    """优先级从高到低：环境变量、这本书的配置、全机默认配置（doctrans.toml）、代码里的默认值。"""
    path = Path(path).resolve()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.parent
    rel = lambda p: (base / p).resolve()
    glossaries = []
    for pattern in raw.get("glossaries", []):
        glossaries += sorted(Path(p) for p in glob.glob(str(rel(pattern))))  # 列在前面的优先
    cfg = _with_defaults(Config(input=rel(raw["input"]), output=rel(raw["output"]), glossaries=glossaries), defaults)
    _apply(cfg, raw, base)
    _apply_env(cfg)
    _validate(cfg, path)
    return cfg


def _validate(cfg, path):
    if cfg.ui_labels not in ("auto", "translate", "both"):
        raise SystemExit(f"{path}: ui_labels 只能是 auto、translate 或 both，现在是 {cfg.ui_labels!r}")
    if not isinstance(cfg.allow_remote, bool):
        raise SystemExit(f"{path}: [llm] allow_remote 只能是 true 或 false")
    if not (isinstance(cfg.api_key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*|", cfg.api_key_env)):
        raise SystemExit(f"{path}: [llm] api_key_env 写环境变量名（如 \"DOCTRANS_API_KEY\"），不要直接写 key")
    if not re.match(r"https?://[^/\s]+", cfg.llm_url):
        raise SystemExit(f"{path}: [llm] url 必须是 http:// 或 https:// 开头的完整地址，现在是 {cfg.llm_url!r}")
    if cfg.headings not in ("numbers", "bookmarks", "contents", "fonts", "markdown"):
        raise SystemExit(f"{path}: [structure] headings 只能是 numbers、bookmarks、contents、fonts 或 markdown，现在是 {cfg.headings!r}")
    if cfg.page_size is not None and not (
            isinstance(cfg.page_size, list) and len(cfg.page_size) == 2
            and all(isinstance(v, (int, float)) and 144 <= v <= 2000 for v in cfg.page_size)):
        raise SystemExit(f"{path}: [render] page_size 写成 [宽, 高]（单位 pt，如 [432, 648]），现在是 {cfg.page_size!r}")
    if cfg.preflight not in ("stop", "warn"):
        raise SystemExit(f"{path}: [qa] preflight 只能是 stop 或 warn，现在是 {cfg.preflight!r}")
    if cfg.accuracy not in ("rules", "review", "fix"):
        raise SystemExit(f"{path}: [qa] accuracy 只能是 rules、review 或 fix，现在是 {cfg.accuracy!r}")
    if not isinstance(cfg.review_model, str):
        raise SystemExit(f"{path}: [qa] review_model 写模型名（字符串），现在是 {cfg.review_model!r}")
    if isinstance(cfg.min_pages, bool) or not isinstance(cfg.min_pages, (int, float)) or not 0 <= cfg.min_pages <= 1:
        raise SystemExit(f"{path}: [qa] min_pages 是 0 到 1 之间的比例（如 0.2），现在是 {cfg.min_pages!r}")
    return cfg
