"""界面名称统一译法（labels.csv）。"""
import json

from doctrans import config, labels, llm, pipeline

PATH = "1. 菜单路径 **SPRO** • **Integration with Other Components** • **General Settings**。"


def _cfg(book, mode="both"):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cfg.ui_labels = mode
    return cfg


def test_labels_reuse_the_books_own_wording_then_ask_once(book):
    cfg, asked = _cfg(book), []
    zh = [PATH, "打开 **与其他组件集成 (Integration with Other Components)**。", "打开「7.1.5 常规设置 (General Settings)」。",
          "字段 **ProductDetails**、**CTyp**、**Ctr**、**IF_HTTP**；**Service Sheet**、**Jane Miller**。"]

    def ask(system, user, count):
        asked.append([x["src"] for x in json.loads(user)])
        names = {"General Settings": "常规设置", "Service Sheet": "服务单", "Jane Miller": "Jane Miller"}
        return [{"i": x["i"], "zh": names[x["src"]]} for x in json.loads(user)]

    table = labels.load_or_build(cfg, zh, [], ask, lambda m: None)
    assert asked == [["General Settings", "Service Sheet", "Jane Miller"]]        # 书里已有的、像字段名的不问
    out = labels.apply([""] * len(zh), zh, table, "both")
    assert out[0] == "1. 菜单路径 **SPRO** • **与其他组件集成 (Integration with Other Components)** • **常规设置 (General Settings)**。"
    assert out[1:3] == zh[1:3]
    assert out[3] == "字段 **ProductDetails**、**CTyp**、**Ctr**、**IF_HTTP**；**服务单 (Service Sheet)**、**Jane Miller**。"
    assert labels.apply([""], [PATH], table, "translate")[0] == "1. 菜单路径 **SPRO** • **与其他组件集成** • **常规设置**。"

    path = cfg.output / labels.FILE
    path.write_text(path.read_text(encoding="utf-8-sig").replace("常规设置", "通用设置"), encoding="utf-8-sig")
    assert labels.load_or_build(cfg, zh, [], ask, lambda m: None)["General Settings"] == "通用设置" and len(asked) == 1


def test_labels_do_not_hide_untranslated_paragraphs_or_touch_code():
    table = {"Save": "保存"}
    failed = "Click **Save** and then wait until the system has written all of the new records to the database."
    for block in (failed, "```\n**Save**\n```", "<table><tr><td>**Save**</td></tr></table>", "![**Save**](x.png)"):
        assert labels.apply([block], [block], table, "both") == [block]


def test_labels_bad_answers_and_unavailable_model_do_not_stop_the_run(book, monkeypatch):
    cfg = _cfg(book)
    bad = lambda system, user, count: [{"i": 0, "zh": "常规设置（General Settings）"}]
    assert labels.load_or_build(cfg, ["**General Settings**。"], [], bad, lambda m: None) == {"General Settings": "General Settings"}
    (cfg.output / labels.FILE).unlink()

    def down(*a, **k):
        raise llm.ModelUnavailable("连不上")
    monkeypatch.setattr(llm, "ask_json", down)
    zh = [PATH, "打开 **与其他组件集成 (Integration with Other Components)**。"]
    out = pipeline.unify_labels(cfg, [""] * 2, zh, lambda m: None, offline=False)
    assert "**与其他组件集成 (Integration with Other Components)** • **General Settings**" in out[0]
    assert not (cfg.output / labels.FILE).exists()                                # 没问成的下次再问
    assert pipeline.unify_labels(cfg, [""] * 2, zh, lambda m: None, offline=True) == out
