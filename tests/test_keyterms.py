"""翻译前自动提取术语（keyterms.csv）。"""
import json

from doctrans import config, keyterms, translate

BOOK = [f"The heat exchanger in unit {i} cools the pump housing before restart." for i in range(6)] + \
       [f"Clean every heat exchanger after {i} days." for i in range(6)] + \
       [f"Measure the flow rate at point {i}." for i in range(9)]


def model(answers, second=None):
    """answers：{词组: 译法}，None 表示模型说不是术语。second 是换例句再问时的回答。"""
    calls = []

    def ask(system, user, count, schema=None):
        items = json.loads(user)
        calls.append((system, [x["phrase"] for x in items]))
        now = second if second is not None and len(calls) > 1 else answers
        return [{"i": x["i"], "term": now.get(x["phrase"]) is not None, "zh": now.get(x["phrase"]) or "无"} for x in items]
    ask.calls = calls
    return ask


def _cfg(book):
    cfg = config.load(book)
    cfg.source_lang = "English"
    cfg.output.mkdir(parents=True, exist_ok=True)
    return cfg


def test_recurring_phrases_are_candidates_once_and_english_only():
    found = dict(keyterms.candidates(BOOK, "English"))
    assert found["heat exchanger"] == 12 and found["flow rate"] == 9
    assert "pump housing" not in found                                       # 只有 6 段
    assert keyterms.candidates(BOOK, "German") == [] and keyterms.candidates(BOOK, "Russian") == []
    assert keyterms.candidates(["The heat exchanger is hot."] * 20, "English") == []   # 逐字重复的套话只算一次
    longer = [f"It is the plate heat exchanger of {i}." for i in range(10)]
    assert [p for p, _ in keyterms.candidates(longer, "English") if "heat" in p] == ["plate heat exchanger"]


def test_only_terms_both_passes_agree_on_are_kept(book):
    cfg = _cfg(book)
    ask = model({"heat exchanger": "热交换器", "flow rate": "流量"}, second={"heat exchanger": "换热器", "flow rate": "速度"})
    assert keyterms.load_or_build(cfg, BOOK, [], ask, lambda m: None) == [("heat exchanger", "热交换器")]
    assert keyterms.load_or_build(cfg, BOOK, [], None, lambda m: None) == [("heat exchanger", "热交换器")]    # 照用文件，不再问
    (cfg.output / keyterms.FILE).unlink()
    ask = model({"heat exchanger": "热交换器"})
    assert keyterms.load_or_build(cfg, BOOK, [("Heat Exchanger", "换热器")], ask, lambda m: None) == []       # 术语表里有的不问
    assert all("heat exchanger" not in asked for _, asked in ask.calls)


def test_unusable_and_inconsistent_renderings_are_dropped():
    assert not any(map(keyterms.usable, ["heat exchanger", "热", "热交换的", "热交换器（设备）", "这是一个很长很长很长很长很长的解释说明"]))
    assert keyterms.usable("PSP 元素")
    assert keyterms.consistent({"abelian group": "阿贝尔群", "finite abelian group": "有限交换群", "finite group": "有限群"}) == {
        "abelian group": "阿贝尔群", "finite group": "有限群"}


def test_terms_go_into_the_batches_that_use_them(book, monkeypatch):
    cfg = _cfg(book)
    cfg.batch, cfg.parallel = 8, 1
    seen, choose = [], model({"heat exchanger": "热交换器"})

    def ask(url, name, system, user, count=None, schema=None, **kw):
        if "terminologist" in system:
            return choose(system, user, count, schema)
        if "proper names" in system:
            return []
        seen.append((system, user))
        return [{"i": x["i"], "zh": "译文。"} for x in json.loads(user)]
    monkeypatch.setattr(translate, "ask_json", ask)
    monkeypatch.setattr(translate.llm, "warmup", lambda *a, **k: 0)
    translate.translate(cfg, BOOK, [], lambda m: None)
    assert seen and all(("heat exchanger = 热交换器" in s) == ("heat exchanger" in u) for s, u in seen)

    # 已经译了大半的书不再生成
    (cfg.output / keyterms.FILE).unlink()
    choose.calls.clear()
    translate.translate(cfg, [*BOOK, "One new paragraph about a heat exchanger."], [], lambda m: None)
    assert choose.calls == [] and not (cfg.output / keyterms.FILE).exists()


def test_a_bad_answer_does_not_stop_the_translation(book, monkeypatch):
    cfg, log = _cfg(book), []

    def ask(url, name, system, user, count=None, schema=None, **kw):
        if "terminologist" in system:
            raise ValueError("坏 JSON")
        return [] if "proper names" in system else [{"i": x["i"], "zh": "译文。"} for x in json.loads(user)]
    monkeypatch.setattr(translate, "ask_json", ask)
    monkeypatch.setattr(translate.llm, "warmup", lambda *a, **k: 0)
    zh = translate.translate(cfg, BOOK, [], log.append)
    assert set(zh) == {"译文。"} and any("术语没提取成" in m for m in log)
