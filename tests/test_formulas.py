"""公式：行间公式换成 MinerU 按块导出的原书截图，行内公式排成上下标文字。用伪 MinerU，不依赖真实服务。"""
import json
import re
import subprocess

import pymupdf as fitz

from doctrans import parse, qa, render, translate
from doctrans.mathtext import inline_math, to_html
from doctrans.structure import to_blocks

from .test_guards import fake_mineru


def test_inline_formulas_become_html_but_code_and_prices_do_not():
    assert to_html(r"a _ {\theta} = \frac {1}{r} (r ^ {2})") == "a<sub>θ</sub> = 1/r (r<sup>2</sup>)"
    assert to_html(r"\sqrt{x^2 + y^2} \leq \mathbf{V}_{1} \cos \gamma") == "√(x<sup>2</sup> + y<sup>2</sup>) ≤ V<sub>1</sub> cos γ"
    assert to_html(r"\frac{a+b}{c}") == "(a+b)/c"
    assert to_html(r"H \triangleleft G") == "H ◁ G" and to_html(r"\square") == "□"
    assert to_html(r"F \hookrightarrow \overline{F}") == 'F ↪ <span class="over">F</span>'
    assert '<span class="over">ab<sub>1</sub></span>' in render.to_html(r"设 $\overline{ab_1}$ 为")        # 排版白名单放行
    assert "class" not in render.sanitize('<span class="other">x</span>')
    assert to_html(r"\widehat{\alpha}_{k}") == "α\u0302<sub>k</sub>"
    assert to_html(r"\tau \circ t") == "τ ∘ t" and to_html(r"90^{\circ}") == "90°"
    assert to_html(r"s \not\prec S") == "s ⊀ S" and to_html(r"\binom{p}{k}") == "C(p, k)"
    assert to_html(r"a \equiv b \bmod n") == "a ≡ b mod n" and to_html(r"\deg(f)") == "deg(f)"
    assert inline_math("坐标$(r,\\theta)$与 $F_x$。") == "坐标<var>(r,θ)</var>与 <var>F<sub>x</sub></var>。"   # 中文紧挨着也认
    for text in ["costs $5 and $10", "`echo $HOME$x`", "```\nA=$a_b$\n```", "$$x$$"]:
        assert inline_math(text) == text, text                                           # 价格、代码、行间公式不动
    html_text = render.to_html("分量 $v_{r}$ 和 $v_\\theta$")
    assert "<var>v<sub>r</sub></var>" in html_text and "<var>v<sub>θ</sub></var>" in html_text  # 排版白名单保留



def test_escaped_dollar_signs_render_as_dollars():
    """MinerU 在价格前加的转义 \\$ 不能原样露在成品里；代码里的照旧，行内公式照常。"""
    html_text = render.to_html("板材 \\$ 8.03½，共计 \\$28.12½；捐款（\\$1 至 \\$5,000）。公式 $F_x$。`echo \\$HOME`")
    assert "\\$" not in html_text.split("<code>")[0]
    assert "板材 $ 8.03½" in html_text and "（$1 至 $5,000）" in html_text and "<var>F<sub>x</sub></var>" in html_text
    assert "<code>echo \\$HOME</code>" in html_text


def test_dot_leader_lists_keep_their_line_breaks():
    """一行一项、带点线的价目表（原书排成等宽表格）不能挤成一段；普通段落的软换行照旧合并。"""
    table = ("板材..........................  \\$ 8.03½，大多是简陋的板材。\n"
             "    屋顶侧面的废弃木瓦........  4.00\n"
             "    椽子...........................  1.25\n"
             "    两个带玻璃的二手窗户\n"
             "        ...................  2.43\n"
             "        总计..................... \\$28.12½")
    html_text = render.to_html(table + "\n\n普通段落第一行\n第二行。")
    assert html_text.count("<br") == 5
    assert "<p>普通段落第一行\n第二行。</p>" in html_text

PAGE = """<!-- page 5 of 9 -->

1 - 1

Text with $F$.

$$
F _ {x} = m a _ {x}
$$

![Image block](doc:abc1234/tier:standard/page:5/block:4)

$$
1 - 4
$$

$$\\text{SELECT * FROM t}$$

$$
a _ {y} = \\frac {d ^ {2} y}{d t ^ {2}}
$$

<!-- page 6 of 9 -->

$$
r ^ {2} = K
$$

end
"""


def mineru_blocks(calls, shift=None):
    """伪 MinerU：read 某页某块时返回该块的 Markdown；shift={页: 偏移} 模拟页尾零碎文字并进上一块导致的错位。"""
    privacy = fake_mineru("managed", "disabled")
    pages = {}
    for part in PAGE.split("<!-- page ")[1:]:
        number, body = part.split(" of 9 -->", 1)
        pages[int(number)] = [b.strip() for b in body.strip().split("\n\n")]

    def run(cmd, **kwargs):
        if cmd[1] != "read":
            return privacy(cmd, **kwargs)
        calls.append(cmd[2])
        page = int(cmd[2].split("/page:")[1].split("/")[0])
        if "/block:" not in cmd[2]:
            return subprocess.CompletedProcess(cmd, 0, stdout="\n\n".join(pages[page]), stderr="")
        n = int(cmd[2].rsplit(":", 1)[1]) + (shift or {}).get(page, 0)
        blocks = pages[page]
        text = blocks[n - 1] if 1 <= n <= len(blocks) else ""
        return subprocess.CompletedProcess(cmd, 0 if text else 1, stdout=text, stderr="" if text else "Error: no block")
    return run


def cfg_for(tmp_path, name="work"):
    out = tmp_path / name
    out.mkdir()
    return type("Cfg", (), {"output": out, "input": tmp_path / "x.pdf", "mineru": "mineru", "name": "t"})()


def test_display_formulas_become_block_images_with_a_cache(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(parse.subprocess, "run", mineru_blocks(calls))
    cfg = cfg_for(tmp_path)
    md = parse.formula_images(cfg, PAGE)
    assert "![formula](doc:abc1234/tier:standard/page:5/block:3)" in md
    assert "![formula](doc:abc1234/tier:standard/page:5/block:7)" in md
    assert "![formula](doc:abc1234/tier:standard/page:6/block:1)" in md
    assert "\n1 - 4\n" in md and "$$\n1 - 4" not in md                                  # 只有数字的「公式」还原成文字
    assert "$$\\text{SELECT * FROM t}$$" in md                                           # 被认成公式的代码另有处理
    assert "Text with $F$." in md and md.count("<!-- page") == 2                         # 行内公式和页标记不动
    assert json.loads((cfg.output / "formulas.json").read_text(encoding="utf-8"))
    calls.clear()
    assert parse.formula_images(cfg, PAGE) == md and calls == []                          # 续跑：查过的不再查


def test_formula_blocks_are_found_when_numbering_is_off_and_left_alone_when_missing(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(parse.subprocess, "run", mineru_blocks(calls, shift={5: -1}))   # MinerU 的块号比位置小 1
    md = parse.formula_images(cfg_for(tmp_path), PAGE)
    assert "page:5/block:4)" in md and "page:5/block:8)" in md
    monkeypatch.setattr(parse.subprocess, "run", mineru_blocks(calls, shift={5: 9, 6: 9}))  # 对不上：保留 LaTeX
    md = parse.formula_images(cfg_for(tmp_path, "other"), PAGE)
    assert "F _ {x} = m a _ {x}" in md and "![formula]" not in md


def test_formula_paragraphs_are_not_reported_as_untranslated():
    zh = ["$$\nF = ma\n$$", "轨道方程 $\\Gamma = \\frac{a(1 - \\epsilon^2)}{1 + \\epsilon \\cos \\theta} = \\frac{p}{1 + \\epsilon \\cos \\theta}$ 偏心率"]
    assert qa.untranslated(zh, zh) == []


def test_numbered_steps_keep_counting_after_a_screenshot():
    md = "1. 打开窗口。\n\n![](images/page_1_block_1.png)\n\n2. 单击图标 ![](images/page_1_block_2.png)，然后保存。\n\n3. 关闭。"
    html_text = render.to_html(md)
    assert '<ol start="2" style="counter-reset: list-item 1">' in html_text and html_text.count("<ol") == 2              # 第 2、3 步是同一个列表
    assert '<p><img alt="" src="images/page_1_block_1.png"></p>' in html_text         # 独占一段的图不是图标
    assert '<img class="icon" alt="" src="images/page_1_block_2.png">' in html_text
    assert 'start="2"' in render.to_html('<div class="de" markdown="1">\n\n2. Click the icon.\n\n</div>')   # 对照版
    assert '</ul>\n<ol start="3"' in render.to_html("- 甲\n\n- 乙\n\n3. 第三步")
    assert "onclick" not in render.to_html('<ol start="x" onclick="y"><li>a</li></ol>')


def test_icons_the_model_dropped_are_put_back():
    src = "Click ![](images/a.png) and then ![](images/b.png)."
    assert translate.finish(src, "单击 ![](images/a.png)，然后继续。") == "单击 ![](images/a.png)，然后继续。 ![](images/b.png)"
    assert translate.finish("Text", "文字") == "文字"


def test_the_pdf_really_prints_the_continued_number(tmp_path):
    render.render("", "1. 打开窗口。\n\n中间的图注。\n\n7. 保存。\n\n8. 关闭。", tmp_path / "x", "x", (400, 500), ("", ""))
    with fitz.open(tmp_path / "x.pdf") as pdf:
        text = "".join(page.get_text() for page in pdf)
    assert [n for n in re.findall(r"(\d+)\.", text)] == ["1", "7", "8"]


def test_underlines_misread_from_a_screenshot_frame_are_dropped():
    src = "Define the table, in this case <u>which elements are placed into the Columns. You can add Filter.</u>"
    assert translate.finish(src, "定义表格，<u>哪些元素放在列中。可以添加过滤器。</u>") == "定义表格，哪些元素放在列中。可以添加过滤器。"
    link = "The process is depicted in <u>Figure 1.8</u>."                        # 交叉引用的下划线是真的
    assert translate.finish(link, "流程见<u>图 1.8</u>。") == "流程见<u>图 1.8</u>。"


def test_half_a_tag_does_not_leak_into_the_rest_of_the_book():
    assert translate.finish("See <b>A</b> and H<sub>2</sub>O", "见 <b>甲，H<sub>2</sub>O") == "见 甲，H<sub>2</sub>O"
    assert translate.finish("Use `<b>` here", "这里用 `<b>`") == "这里用 `<b>`"                  # 行内代码是正文
    assert translate.finish("```\n<b>\n```", "```\n<b>\n```") == "```\n<b>\n```"


def test_chapter_names_listed_in_the_preface_are_not_the_chapters():
    toc = [(1, "Preface", 2), (1, "1 Basics", 4), (1, "2 Planning", 6)]
    md = ("<!-- page 2 of 9 -->\n\n## Preface\n\n## 1 Basics\n\nAbout basics.\n\n## 2 Planning\n\nAbout planning.\n\n"
          "<!-- page 4 of 9 -->\n\n## Chapter 1 Basics\n\nText.\n\n<!-- page 6 of 9 -->\n\n## 2 Planning\n\nText.")
    blocks = to_blocks(md, [], toc, outline_pages=True)
    assert [b for b in blocks if b.startswith("# ")] == ["# Preface", "# 1 Basics", "# 2 Planning"]
    assert blocks.index("# 1 Basics") > blocks.index("About planning.")


def test_bookmarks_nested_under_contents_move_up_one_level():
    toc = [(1, "Cover", 1), (1, "Contents", 2), (2, "1 Basics", 4), (3, "1.1 Scope", 4)]
    assert to_blocks("## 1 Basics\n\n## 1.1 Scope\n\nText.", [], toc) == ["# 1 Basics", "## 1.1 Scope", "Text."]
    normal = [(1, "Cover", 1), (1, "1 Basics", 4), (2, "1.1 Scope", 4)]
    assert to_blocks("## 1 Basics\n\n## 1.1 Scope\n\nText.", [], normal) == ["# 1 Basics", "## 1.1 Scope", "Text."]
