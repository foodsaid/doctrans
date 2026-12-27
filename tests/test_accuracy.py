"""译文准确性检查：规则（verify）、模型复核和重译（review）、断在引号处的译文、跨图的半句话。"""
import json

import pytest
from .conftest import fake_ask_json

from doctrans import config, pipeline, review, structure, translate, verify

RATIO = verify.DEFAULT_RATIO


def kinds(src, zh):
    return {f.kind for f in verify.check_pair(0, src, zh, RATIO)}


@pytest.mark.parametrize("src, zh", [
    ("The budget grew by 800 million euros.", "预算增长了 8 亿欧元。"),
    ("About 10,000 users and 2.5 million records.", "约 1 万名用户和 250 万条记录。"),
    ("In the 1980s two vendors led the market.", "20 世纪 80 年代，两家供应商领先市场。"),
    ("Valid from 28.06.2023 on.", "自 2023 年 6 月 28 日起有效。"),
    ("Valid from 28.06.2023 on.", "自 2023.06.28 起有效。"),
    ("Es kostet 300.000 Euro.", "费用为 30 万欧元。"),
    ("Der Bau kostet acht Mrd € und 100 T € im Jahr.", "建设耗资 80 亿欧元，另加每年 10 万欧元。"),
    ("Open the page at https://example.com:8443/sld and wait 5 seconds.", "打开 https://example.com:8443/sld，等待 5 秒。"),
    ("Then open the login page of the service in your browser at https://example.com/a.", "然后在浏览器中打开该服务的登录页面 https://example.com/a"),
    ("The service may not add the &lt;X_TRACE&gt; header.", "服务可能不会添加 <X_TRACE> 标头。"),
    ("Repeat steps 1 and 2.", "重复步骤 1,2。"),
    ("Twenty-four hours and twelve steps.", "24 小时，12 个步骤。"),
    ("Use a paper size (A4,8.5x11 etc.).", "使用纸张大小（A4、8.5x11 等）。"),
    ("The Q3 2020 release is out.", "2020 年第三季度版本已发布。"),
    ("COVID-19 changed everything.", "新冠疫情改变了一切。"),
    ("Set CONN_4 to 5 V.", "把 CONN_4 设为 5 V。"),
    ("Last but not least, save the file.", "最后，保存文件。"),
    ("Choose the <Not Assigned> field.", "选择该字段。"),
    ("Press the key for 5 seconds.", "按住该键 5 秒。"),
])
def test_correct_translations_are_not_flagged(src, zh):
    assert kinds(src, zh) == set()


@pytest.mark.parametrize("src, zh, kind", [
    ("The budget grew by 800 million euros.", "预算增长了 800 万欧元。", verify.NUMBER),
    ("See Figure 5 for details.", "详情见图 5.1。", verify.NUMBER),
    ("Tighten to 25 mm.", "拧紧到 25 厘米。", verify.UNIT),
    ("Connect CONN_4 first.", "先连接 CONN_5。", verify.CODE),
    ("Do not open the valve.", "打开阀门。", verify.NEGATION),
    ("Open the file and check every row of the table. Then save the file under a new name and close the window.",
     "打开文件并检查表格的每一行。", verify.OMISSION),
    ("The small lamp called “Night Owl” is not made of glass but of recycled paper.", "这盏小灯名为", verify.OMISSION),
])
def test_wrong_translations_are_flagged(src, zh, kind):
    assert kind in kinds(src, zh)


def test_code_images_and_references_are_not_checked():
    blocks = ["```\nx = 5\n```", "![](images/a.png)", "Total 5"]
    assert verify.check(blocks, blocks) == ([], 0)


def test_cut_short_translation_is_retried_with_corner_quotes(book, monkeypatch):
    """译文在直引号处断掉：换掉原文的引号再译，不把半截译文写进缓存。"""
    src = "The garden shed, called \"Finance\", is painted green every spring by the whole family."
    sent = []

    def ask(url, model, system, user, **kw):
        text = json.loads(user)[0]["src"]
        sent.append(text)
        return [{"i": 0, "zh": "花园小屋，名为" if '"' in text else "花园小屋名为「财务」，全家每年春天把它漆成绿色。"}]

    monkeypatch.setattr(translate, "ask_json", ask)
    monkeypatch.setattr(translate.names, "load_or_build", lambda *a, **k: [])
    monkeypatch.setattr(translate.llm, "warmup", lambda *a, **k: 0)
    cfg = config.load(book)
    assert translate.translate(cfg, [src], [], lambda *a: None) == ["花园小屋名为「财务」，全家每年春天把它漆成绿色。"]
    assert "「Finance」" in sent[1]


def test_corner_quotes_leave_html_and_inches_alone():
    assert translate.corner_quotes('<td class="a">x</td>') == '<td class="a">x</td>'
    assert translate.corner_quotes("„Finanzwesen“ und “cloud”") == "「Finanzwesen」 und 「cloud」"


# ---- 模型复核和重译 ----

SRC = "You must not change the exchange rate after posting the document in the system."
BAD = "过账凭证后，您必须更改系统中的汇率。"
GOOD = "在系统中过账凭证后，您不得更改汇率。"


def reviewing(monkeypatch, retry=GOOD, verdict=None, calls=None):
    """伪模型：复核时译文没有「不」就报否定错误；重译时返回 retry。"""
    def ask(url, model, system, user, **kw):
        items = json.loads(user)
        if calls is not None:
            calls.append((model, items))
        if "previous" in items[0]:
            return [{"i": 0, "zh": retry}]
        if verdict is not None:
            return verdict(items)
        return [{"i": it["i"], "errors": [] if "不" in it["zh"] else [
            {"type": "negation", "src": "must not change", "zh": it["zh"][-6:], "why": "丢了否定"}]} for it in items]
    monkeypatch.setattr(review.llm, "ask_json", ask)


def run_review(book, mode, zh=BAD, src=SRC, **kw):
    cfg = config.load(book)
    cfg.accuracy = mode
    out, line = review.run(cfg, [src], [zh], [], lambda *a: None, **kw)
    return cfg, out, (cfg.output / "qa" / "accuracy.md").read_text(encoding="utf-8")


def test_fix_replaces_only_after_both_checks_pass(book, monkeypatch):
    reviewing(monkeypatch)
    cfg, out, report = run_review(book, "fix")
    assert out == [GOOD]
    assert "旧译文" in report and BAD in report and GOOD in report
    cache, _, _ = translate.load_cache(cfg.output / "translate_cache.jsonl")
    assert cache[translate.block_key(SRC)] == GOOD


@pytest.mark.parametrize("retry", ["过账之后您可以更改系统中的汇率。", "在系统中过账 3 份凭证后，您不得更改汇率。", "# 您不得更改汇率。", ""])
def test_fix_keeps_the_old_translation_when_the_new_one_fails(book, monkeypatch, retry):
    reviewing(monkeypatch, retry=retry)
    cfg, out, report = run_review(book, "fix")
    assert out == [BAD] and "要核对 1 段" in report
    assert not (cfg.output / "translate_cache.jsonl").exists() or not (cfg.output / "translate_cache.jsonl").read_text()


def test_review_reports_but_never_changes(book, monkeypatch):
    reviewing(monkeypatch)
    _, out, report = run_review(book, "review")
    assert out == [BAD] and "丢了否定" in report


def test_rules_mode_and_offline_never_call_the_model(book, monkeypatch):
    calls = []
    reviewing(monkeypatch, calls=calls)
    run_review(book, "rules")
    run_review(book, "fix", offline=True)
    assert calls == []


def test_findings_need_real_quotes(book, monkeypatch):
    """引文在原文、译文里找不到：模型编的，丢掉。"""
    reviewing(monkeypatch, verdict=lambda items: [{"i": 0, "errors": [
        {"type": "wrong", "src": "the vendor pays the invoice", "zh": "汇率", "why": "编的"},
        {"type": "wrong", "src": "exchange rate", "zh": "供应商付款", "why": "编的"}]}])
    _, _, report = run_review(book, "review", zh=GOOD)
    assert "编的" not in report and "复核了 1 段" in report


def test_broken_review_reply_is_not_counted_as_passed(book, monkeypatch):
    reviewing(monkeypatch, verdict=lambda items: [{"i": 7}])
    _, _, report = run_review(book, "review", zh=GOOD)
    assert "没查成 1 段" in report and "复核了 0 段" in report


def test_review_is_cached_and_uses_its_own_model(book, monkeypatch):
    calls = []
    reviewing(monkeypatch, calls=calls)
    cfg = config.load(book)
    cfg.accuracy, cfg.review_model = "review", "other-model"
    for _ in range(2):
        review.run(cfg, [SRC], [GOOD], [], lambda *a: None)
    assert [m for m, _ in calls] == ["other-model"]


def test_model_failure_still_writes_the_rule_report(book, monkeypatch):
    def down(*a, **k):
        raise review.llm.ModelUnavailable("连不上")
    monkeypatch.setattr(review.llm, "ask_json", down)
    _, out, report = run_review(book, "fix")
    assert out == [BAD] and "没有做模型复核" in report


def test_run_writes_accuracy_report(book, monkeypatch):
    monkeypatch.setattr(translate, "ask_json", fake_ask_json)
    cfg = config.load(book)
    pipeline.run(cfg)
    assert (cfg.output / "qa" / "accuracy.md").exists()
    assert "accuracy.md" in (cfg.output / "qa" / "report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("line", ['accuracy = "always"', "accuracy = true", "review_model = 3"])
def test_bad_accuracy_settings_are_rejected(book, line):
    book.write_text(book.read_text(encoding="utf-8") + f"\n[qa]\n{line}\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        config.load(book)


# ---- 被图和页眉隔开的半句话 ----

HALF = "The planning run compares the requirements of every plant with the available stock and creates"
REST = "planned orders for all materials that are short in the next four weeks of the horizon."


def blocks_of(*parts):
    return structure.to_blocks("\n\n".join(parts), ["Chapter"])


def test_sentence_split_by_a_captioned_figure_is_joined():
    blocks = blocks_of("<!-- page 1 of 2 -->", HALF, "![](images/a.png)", "Figure 2.1 Planning run", "<!-- page 2 of 2 -->", REST)
    assert f"{HALF} {REST}" in blocks


def test_formula_image_and_short_labels_are_not_joined():
    assert REST in blocks_of("<!-- page 1 of 2 -->", HALF, "![](images/a.png)", REST)
    assert REST in blocks_of("<!-- page 1 of 2 -->", "Notes on garden tools", "![](images/a.png)", "Figure 2.1 Planning run", REST)


def test_minor_wording_is_dropped_but_omissions_are_kept():
    error = {"type": "wrong", "src": "exchange rate", "zh": "汇率", "why": "措辞", "misleads": False}
    assert review.accepted(0, error, SRC, GOOD) is None
    assert review.accepted(0, error | {"misleads": True}, SRC, GOOD)
    assert review.accepted(0, error | {"type": "omission", "zh": ""}, SRC, GOOD)


def test_fix_leaves_paragraphs_only_the_rules_flagged(book, monkeypatch):
    """模型没看出错的不改：规则误报时，带着错误的理由重译会把对的改坏。"""
    calls = []
    reviewing(monkeypatch, verdict=lambda items: [{"i": it["i"], "errors": []} for it in items], calls=calls)
    _, out, report = run_review(book, "fix")
    assert out == [BAD] and "要核对 1 段" in report
    assert not any("previous" in items[0] for _, items in calls)
