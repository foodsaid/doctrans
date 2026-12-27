"""译后统一术语（terms.csv）。"""
import json

import pytest

from doctrans import cli, config, terms

FILLER = [("The valve opens slowly in cold weather.", "阀门在寒冷天气里缓慢打开。"),
          ("Check the pump before the season starts.", "季节开始前请检查水泵。")]


def _book(main=20, other=6):
    pairs = [(f"Open the change request number {i} and read it.", f"打开第 {i} 份更改请求并阅读。") for i in range(main // 2)]
    pairs += [(f"Our {i} change requests were approved.", f"更改请求 {i} 已获批准。") for i in range(main // 2)]
    pairs += [(f"Close change request {i} today.", f"今天关闭变更请求 {i}。" if i % 2 else f"变更请求 {i} 今天关闭。") for i in range(other)]
    pairs += [(f"{s} ({i})", f"{z}（{i}）") for i in range(20) for s, z in FILLER]
    return [s for s, _ in pairs], [z for _, z in pairs]


def _agree(user, count):
    return [{"i": x["i"], "a": "更改请求", "b": "变更请求", "same": True} for x in json.loads(user)]


def test_mixed_terms_are_found_with_whole_words():
    found = terms.mixed(*_book())
    assert [(m.source, m.target, m.variants) for m in found if " " in m.source] == [("change request", "更改请求", (("变更请求", 6),))]
    assert terms.mixed(*_book(other=0)) == []
    # 术语表里有的词以术语表为准，哪怕它用得少
    by_glossary = terms.mixed(*_book(), glossary=[("Change Request", "变更请求")])
    assert ("变更请求", "更改请求") in [(m.target, m.variants[0][0]) for m in by_glossary]


@pytest.mark.parametrize("a, b, same", [("更改请求", "变更请求", True), ("物料单据", "物料凭证", True), ("维度", "尺寸", False),
                                        ("内部仓库", "仓库内部", False), ("主数据", "主数据表", False)])
def test_alike(a, b, same):
    assert terms.alike(a, b) == same


def test_single_words_need_equal_short_renderings():
    assert terms.fits("upload", "上传", "上载") and not terms.fits("processor", "处理人员", "处理器")


def test_the_model_can_veto_and_cannot_invent():
    blocks, zh = _book()
    found = terms.mixed(blocks, zh)
    assert terms.confirm(found, blocks, zh, _agree)[0].variants == (("变更请求", 6),)
    no = lambda user, count: [{**x, "same": False} for x in _agree(user, count)]
    invented = lambda user, count: [{**x, "b": "变化请求"} for x in _agree(user, count)]

    def broken(user, count):
        raise ValueError("坏 JSON")
    for ask in (no, invented, broken, lambda user, count: []):
        assert terms.confirm(found, blocks, zh, ask) == []


def test_apply_touches_only_paragraphs_with_the_term():
    table = [("change request", "更改请求", ["变更请求"])]
    one = lambda s, z: terms.apply([s], [z], table)[0]
    assert one("Open **Change\nRequests** now.", "现在打开「变更请求 (Change Request)」。") == "现在打开「更改请求 (Change Request)」。"
    assert one("Ask for a modification.", "提出变更请求。") == "提出变更请求。"
    assert one("A change request: `变更请求`, $变更请求$.", "变更请求：`变更请求`，$变更请求$。") == "更改请求：`变更请求`，$变更请求$。"
    both = "更改请求和变更请求不同。"
    assert one("A change request differs from a request for change.", both) == both          # 可能是两个东西，不动
    assert one("A change request is one change request.", "变更请求就是更改请求。") == "更改请求就是更改请求。"
    # 译法里含着混用译法时不会叠加
    assert terms.apply(["material number"], ["物料号和物料编号"], [("material number", "物料编号", ["物料号"])]) == ["物料号和物料编号"]
    assert terms.apply(["material number"], ["物料编号"], [("material number", "物料编号", ["编号"])]) == ["物料编号"]


def test_apply_does_not_double_words_or_split_slashed_pairs():
    table = [("outbound delivery order", "外向交货订单", ["外向交货单", "出库交货单"])]
    one = lambda z: terms.apply(["The outbound delivery order"], [z], table)[0]
    assert one("创建外向交货单订单。") == "创建外向交货订单。"
    assert one("创建外向交货单。") == "创建外向交货订单。"
    assert one("入库/出库交货单") == "入库/出库交货单"


def test_terms_file_is_kept_and_bad_rows_are_skipped(book):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    blocks, zh = _book()
    path = cfg.output / terms.FILE
    assert "1 个词组" in terms.build(cfg, blocks, zh, [], _agree, lambda m: None)
    assert terms.read(path) == [("change request", "更改请求", ["变更请求"])]
    report = (cfg.output / "qa" / "terms.md").read_text(encoding="utf-8")
    assert "变更请求 → **更改请求**" in report and "今天关闭变更请求 1" in report
    path.write_text("source,target,variants\nchange request,变更请求,更改请求\nx,,y\nz\n", encoding="utf-8")   # 手改过、有坏行

    def never(user, count):
        raise AssertionError("已有 terms.csv 时不该再问模型")
    terms.build(cfg, blocks, zh, [], never, lambda m: None)
    assert terms.read(path) == [("change request", "变更请求", ["更改请求"])]
    assert terms.read(cfg.output / "missing.csv") == []


def test_command_line_only_collects(monkeypatch, book):
    seen = {}
    monkeypatch.setattr("doctrans.pipeline.run", lambda cfg, **kw: seen.update(kw))
    monkeypatch.setattr("sys.argv", ["doctrans", "terms", str(book)])
    cli.main()
    assert seen == {"offline": True, "collect_terms": True}


def test_plurals_in_y_match():
    assert terms._singular("company entities") == "company entity" and terms._singular("time series") == "time series"
    assert terms._singular("data analysis") == "data analysis"
    assert terms.source_pattern("company entity").search("Two company entities.") and terms.source_pattern("process step").search("process steps")
