"""正文里的行内公式（$F_x$、$r^{2}$、$\\theta$）转成 HTML：上下标、希腊字母和常用符号。

行间公式（$$…$$）在 PDF 里截成原书的图（见 parse.formula_images）；行内公式夹在句子中间，截图会把一句话
切碎，所以排版时换成文字。只做常见写法；分式写成 a/b，根号写成 √(x)。代码块和行内代码里的 $ 不动。
"""
import html
import re

SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ",
    "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν",
    "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ",
    "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ",
    "Pi": "Π", "Sigma": "Σ", "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω",
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
    "neq": "≠", "ne": "≠", "approx": "≈", "equiv": "≡", "sim": "∼", "simeq": "≃", "propto": "∝", "infty": "∞",
    "partial": "∂", "nabla": "∇", "sum": "∑", "prod": "∏", "int": "∫", "oint": "∮", "rightarrow": "→",
    "to": "→", "leftarrow": "←", "Rightarrow": "⇒", "leftrightarrow": "↔", "circ": "°", "degree": "°",
    "prime": "′", "ldots": "…", "cdots": "⋯", "dots": "…", "in": "∈", "notin": "∉", "subset": "⊂",
    "cup": "∪", "cap": "∩", "forall": "∀", "exists": "∃", "angle": "∠", "perp": "⊥", "parallel": "∥",
    "subseteq": "⊆", "supseteq": "⊇", "supset": "⊃", "emptyset": "∅", "varnothing": "∅", "setminus": "∖",
    "wedge": "∧", "land": "∧", "vee": "∨", "lor": "∨", "neg": "¬", "lnot": "¬", "mid": "|", "ll": "≪", "gg": "≫",
    "ast": "∗", "star": "⋆", "oplus": "⊕", "otimes": "⊗", "langle": "⟨", "rangle": "⟩", "hbar": "ℏ", "ell": "ℓ",
    "leftrightarrows": "⇄", "mapsto": "↦", "uparrow": "↑", "downarrow": "↓", "Leftrightarrow": "⇔",
    "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "vert": "|", "Vert": "‖", "|": "‖", "colon": ":",
    "%": "%", "$": "$", "{": "{", "}": "}", "_": "_", "&": "&", ",": " ", ";": " ", "quad": " ", "qquad": " ",
}
# 运算符和关系符：两边留空格（2 × 3、E ⊆ V）
BINARY = {"cdot", "times", "div", "pm", "mp", "leq", "le", "geq", "ge", "neq", "ne", "approx", "equiv", "sim", "simeq",
          "propto", "rightarrow", "to", "leftarrow", "Rightarrow", "leftrightarrow", "Leftrightarrow", "mapsto", "in",
          "notin", "subset", "subseteq", "supset", "supseteq", "cup", "cap", "setminus", "wedge", "land", "vee", "lor",
          "ll", "gg", "oplus", "otimes", "perp", "parallel", "mid"}
FUNCTIONS = {"sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
             "log", "ln", "exp", "lim", "max", "min", "det", "sup", "inf"}
STYLES = {"mathrm", "mathbf", "mathit", "mathsf", "mathtt", "boldsymbol", "bm", "text", "textrm", "textbf",
          "operatorname", "mathcal", "mathbb", "vec", "hat", "bar", "overline", "tilde", "dot", "ddot"}
# 前后不能紧挨英文字母或数字（中文可以：译文里「坐标$(r,\theta)$」常不留空格）
INLINE = re.compile(r"(?<![\\$A-Za-z0-9])\$(?![\s$])([^$\n]{1,300}?)(?<![\s\\])\$(?![A-Za-z0-9$])")
CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.S)


def _group(tex, i):
    """tex[i] 起的一个参数（{…} 或单个字符/命令），返回 (内容, 结束位置)。"""
    while i < len(tex) and tex[i] == " ":
        i += 1
    if i >= len(tex):
        return "", i
    if tex[i] == "{":
        depth, j = 0, i
        while j < len(tex):
            depth += {"{": 1, "}": -1}.get(tex[j], 0)
            if depth == 0:
                return tex[i + 1:j], j + 1
            j += 1
        return tex[i + 1:], len(tex)
    if tex[i] == "\\":
        m = re.match(r"\\([A-Za-z]+|.)", tex[i:])
        return m.group(0), i + len(m.group(0))
    return tex[i], i + 1


def _convert(tex):
    out, i = [], 0
    while i < len(tex):
        c = tex[i]
        if c == "\\":
            m = re.match(r"\\([A-Za-z]+|.)", tex[i:])
            name, i = m.group(1), i + len(m.group(0))
            if name == "frac":
                a, i = _group(tex, i)
                b, i = _group(tex, i)
                a, b = _convert(a), _convert(b)
                wrap = lambda s: s if len(re.sub(r"<[^>]+>", "", s)) <= 1 else f"({s})"
                out.append(f"{wrap(a)}/{wrap(b)}")
            elif name == "sqrt":
                a, i = _group(tex, i)
                out.append(f"√({_convert(a)})")
            elif name in STYLES:
                a, i = _group(tex, i)
                out.append(_convert(a))
            elif name in ("left", "right", "big", "Big", "bigl", "bigr", "Bigl", "Bigr", "displaystyle", "limits"):
                continue
            elif name in SYMBOLS:
                symbol = html.escape(SYMBOLS[name])
                out.append(f" {symbol} " if name in BINARY else symbol)
            elif name in FUNCTIONS:
                out.append(name)
            else:
                out.append(f" {html.escape(name)} ")  # 不认识的命令：名字照写，和前后隔开
        elif c in "_^":
            a, i = _group(tex, i + 1)
            tag = "sub" if c == "_" else "sup"
            out.append(f"<{tag}>{_convert(a)}</{tag}>")
        elif c in "{}":
            i += 1
        elif c == "~":
            out.append(" ")
            i += 1
        else:
            out.append(html.escape(c))
            i += 1
    return "".join(out)


def to_html(tex):
    """一个行内公式的 LaTeX → HTML 片段。"""
    text = re.sub(r"\s+", " ", _convert(tex.strip())).strip()
    return re.sub(r" ?(<su[bp]>) ?| (</su[bp]>)", r"\1\2", text)  # MinerU 在上下标里外加的空格（a _ {x}）去掉


def inline_math(markdown_text):
    """把 Markdown 里代码以外的 $…$ 换成 HTML（<var>：排版白名单允许，默认斜体）。"""
    parts = CODE.split(markdown_text)
    for k in range(0, len(parts), 2):  # 偶数位是代码以外的文字
        parts[k] = INLINE.sub(lambda m: f"<var>{to_html(m.group(1))}</var>"
                              if re.search(r"[A-Za-z\\_^]", m.group(1)) else m.group(0), parts[k])
    return "".join(parts)
