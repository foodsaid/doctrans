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
    headings: str = "numbers"  # numbers：按「3.1」式编号定标题层级；bookmarks：按 PDF 书签；contents：按印刷目录（没有书签的 PDF）；markdown：EPUB / Word 按原标题层级
    # 环境变量 DOCTRANS_LLM_URL 优先于配置里的 [llm] url：容器方式里统一指向 http://ollama:11434，宿主机生成的配置不用改
    llm_url: str = field(default_factory=lambda: os.environ.get("DOCTRANS_LLM_URL", "http://localhost:11434/v1/chat/completions"))
    model: str = "qwen3.8:27b"
    batch: int = 8
    parallel: int = 4
    allow_remote: bool = False  # 模型地址默认只能是本机或私网；公网服务要显式打开
    api_key_env: str = ""  # 模型服务需要 API key 时：存放 key 的环境变量名（key 本身不写进配置）
    # 容器用 DOCTRANS_MINERU_BIN 覆盖配置中可能存在的宿主机绝对路径
    mineru: str = field(default_factory=lambda: os.environ.get("DOCTRANS_MINERU_BIN", "mineru"))
    bilingual: bool = True
    preflight: str = "stop"  # 翻译前结构体检发现严重问题时：stop 停下（不调模型）；warn 只记录
    font_regular: str = ""
    font_bold: str = ""
    page_size: list | None = None  # [宽, 高]（pt）。PDF 默认取原书开本，Word 取文档页面，EPUB 默认 6×9 英寸

    @property
    def name(self):
        return self.output.name

    @property
    def is_epub(self):
        return Path(self.input).suffix.lower() == ".epub"

    @property
    def is_docx(self):
        return Path(self.input).suffix.lower() == ".docx"


def load(path):
    path = Path(path).resolve()
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.parent
    rel = lambda p: (base / p).resolve()
    s, llm, mineru, render, qa = (raw.get(k, {}) for k in ("structure", "llm", "mineru", "render", "qa"))
    glossaries = []
    for pattern in raw.get("glossaries", []):
        glossaries += sorted(Path(p) for p in glob.glob(str(rel(pattern))))  # 列在前面的优先
    cfg = Config(input=rel(raw["input"]), output=rel(raw["output"]), glossaries=glossaries)
    for key in ("pages", "source_lang", "domain", "ui_labels"):
        if key in raw:
            setattr(cfg, key, raw[key])
    for section, keys in ((s, ("chapter_words", "figure_word", "headings")),
                          (llm, ("model", "batch", "parallel", "allow_remote", "api_key_env")),
                          (render, ("bilingual", "font_regular", "font_bold", "page_size")),
                          (qa, ("preflight",))):
        for key in keys:
            if key in section:
                setattr(cfg, key, section[key])
    if "url" in llm:
        cfg.llm_url = llm["url"]
    if os.environ.get("DOCTRANS_LLM_URL"):
        cfg.llm_url = os.environ["DOCTRANS_LLM_URL"]
    if "bin" in mineru:
        cfg.mineru = str(rel(mineru["bin"])) if "/" in mineru["bin"] else mineru["bin"]
    if os.environ.get("DOCTRANS_MINERU_BIN"):
        cfg.mineru = os.environ["DOCTRANS_MINERU_BIN"]
    if cfg.ui_labels not in ("auto", "translate", "both"):
        raise SystemExit(f"{path}: ui_labels 只能是 auto、translate 或 both，现在是 {cfg.ui_labels!r}")
    if not isinstance(cfg.allow_remote, bool):
        raise SystemExit(f"{path}: [llm] allow_remote 只能是 true 或 false")
    if not (isinstance(cfg.api_key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*|", cfg.api_key_env)):
        raise SystemExit(f"{path}: [llm] api_key_env 写环境变量名（如 \"DOCTRANS_API_KEY\"），不要直接写 key")
    if not re.match(r"https?://[^/\s]+", cfg.llm_url):
        raise SystemExit(f"{path}: [llm] url 必须是 http:// 或 https:// 开头的完整地址，现在是 {cfg.llm_url!r}")
    if cfg.headings not in ("numbers", "bookmarks", "contents", "markdown"):
        raise SystemExit(f"{path}: [structure] headings 只能是 numbers、bookmarks、contents 或 markdown，现在是 {cfg.headings!r}")
    if cfg.page_size is not None and not (
            isinstance(cfg.page_size, list) and len(cfg.page_size) == 2
            and all(isinstance(v, (int, float)) and 144 <= v <= 2000 for v in cfg.page_size)):
        raise SystemExit(f"{path}: [render] page_size 写成 [宽, 高]（单位 pt，如 [432, 648]），现在是 {cfg.page_size!r}")
    if cfg.preflight not in ("stop", "warn"):
        raise SystemExit(f"{path}: [qa] preflight 只能是 stop 或 warn，现在是 {cfg.preflight!r}")
    return cfg
