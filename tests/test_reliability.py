"""长时间任务的可用性：写坏的缓存、瞬时故障、并发运行、过期的后台任务状态。"""
import io
import json
import os
import subprocess
import threading
import time
import urllib.error

import pytest

from doctrans import auto, config, llm, lock, parse, pipeline, translate

from .conftest import fake_ask_json


def quiet(msg):
    pass


def test_truncated_cache_line_is_skipped_and_new_records_start_on_a_fresh_line(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cache = cfg.output / "translate_cache.jsonl"
    good = {"k": translate.block_key("Erster Satz."), "zh": "第一句。", "ui": "auto", "g": None}
    cache.write_text(json.dumps(good, ensure_ascii=False) + "\n" + '{"k": "abc", "zh": "写到一半', encoding="utf-8")
    monkeypatch.setattr(translate, "ask_json", fake_ask_json)
    logs = []
    zh = translate.translate(cfg, ["Erster Satz.", "Zweiter Satz."], [], logs.append)
    assert zh == ["第一句。", "译Zweiter Satz."]
    assert any("写坏" in m for m in logs)
    lines = cache.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["zh"] == "译Zweiter Satz."          # 新记录没有接在坏行后面
    assert translate.load_cache(cache, quiet)[0][translate.block_key("Zweiter Satz.")] == "译Zweiter Satz."


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def reply(content):
    return FakeResponse(json.dumps({"choices": [{"message": {"content": content}}]}).encode())


def test_transient_model_failures_are_retried_with_backoff(monkeypatch):
    failures = [TimeoutError("timed out"), ConnectionResetError("reset"),
                urllib.error.HTTPError("u", 503, "busy", {}, io.BytesIO(b"{}"))]
    slept = []

    def urlopen(req, timeout):
        if failures:
            raise failures.pop(0)
        return reply('[{"i": 0, "zh": "好"}]')

    monkeypatch.setattr(llm, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_sleep", slept.append)
    assert llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u", log=quiet) == [{"i": 0, "zh": "好"}]
    assert slept == [10, 20, 40]


def test_persistent_model_failure_stops_after_the_retry_budget(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError("u", 502, "bad gateway", {}, io.BytesIO(b"{}"))

    slept = []
    monkeypatch.setattr(llm, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_sleep", slept.append)
    with pytest.raises(llm.ModelUnavailable, match="持续故障"):
        llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u", log=quiet)
    assert sum(slept) >= llm.RETRY_BUDGET and max(slept) <= 120


def ask_with_reply(monkeypatch, reply):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: reply)
    return llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u", log=quiet)


def test_reply_closing_a_string_with_a_chinese_quote_is_repaired(monkeypatch):
    """原文以弯引号结尾（…“army.”）时，小模型常把收尾的 JSON 引号也写成中文右引号：「。”}」。
    temperature 0 下每次重试输出都一样，以前整段只能保留原文。"""
    single = '[{"i": 0, "zh": "形成一支“军队”。”}]'
    assert ask_with_reply(monkeypatch, single) == [{"i": 0, "zh": "形成一支“军队”。”"}]
    batch = '[{"i": 0, "zh": "他说：“好。”}, {"i": 1, "zh": "正常的一段。"}]'
    assert ask_with_reply(monkeypatch, batch) == [{"i": 0, "zh": "他说：“好。”"}, {"i": 1, "zh": "正常的一段。"}]


def test_valid_reply_with_a_chinese_quote_before_a_brace_is_left_alone(monkeypatch):
    """修补只在解析失败时才用：本来合法的回复（字符串里恰好有「”}」）原样返回。"""
    ok = '[{"i": 0, "zh": "公式 {“x”} 与 “y”}"}]'
    assert ask_with_reply(monkeypatch, ok) == [{"i": 0, "zh": "公式 {“x”} 与 “y”}"}]


def test_reply_putting_a_closing_bracket_after_the_quote_is_repaired(monkeypatch):
    """原文以没配对的「]」结尾（[…ff. 1, 2.] ]、两段批注并在一起）时，拆不掉外层方括号，
    小模型把正文的「]」写到 JSON 引号外面，还丢了「}」：「。"], {」。"""
    middle = '[{"i": 0, "zh": "[注：见第二卷。"], {"i": 1, "zh": "第二段。"}]'
    assert ask_with_reply(monkeypatch, middle) == [{"i": 0, "zh": "[注：见第二卷。]"}, {"i": 1, "zh": "第二段。"}]
    last = '[{"i": 0, "zh": "第一段。"}, {"i": 1, "zh": "[注：见第二卷。"]]'
    assert ask_with_reply(monkeypatch, last) == [{"i": 0, "zh": "第一段。"}, {"i": 1, "zh": "[注：见第二卷。]"}]
    kept_brace = '[{"i": 0, "zh": "[注：见第二卷。"]}]'
    assert ask_with_reply(monkeypatch, kept_brace) == [{"i": 0, "zh": "[注：见第二卷。]"}]


def test_reply_copying_a_markdown_escape_is_repaired(monkeypatch):
    """原文里的 Markdown 转义（pandoc 写的「\\$1」）被原样抄进 JSON 字符串，成了非法转义「\\$」。
    补成「\\\\$」，译文和原文一样保留「\\$」；合法的转义不动。"""
    reply = '[{"i": 0, "zh": "小额捐款（\\$1 到 \\$5,000）\\n第二行，路径 C:\\\\x"}]'
    assert ask_with_reply(monkeypatch, reply) == [{"i": 0, "zh": "小额捐款（\\$1 到 \\$5,000）\n第二行，路径 C:\\x"}]


def test_reply_breaking_a_line_with_a_backslash_is_repaired(monkeypatch):
    """翻译表格时，有的模型把换行写成反斜杠后面直接跟真实换行（「|\\⏎|」），不是「\\n」。
    补成「\\n」，表格照样分行；只修反斜杠后面的换行，不动别的。"""
    reply = '[{"i": 0, "zh": "| 扉页 | iv |\\\n| 献词 | vii |\\n| 前言 | ix |"}]'
    assert ask_with_reply(monkeypatch, reply) == [{"i": 0, "zh": "| 扉页 | iv |\n| 献词 | vii |\n| 前言 | ix |"}]


def test_translation_requests_constrain_the_reply_with_a_json_schema(monkeypatch):
    """#35：请求带 JSON Schema，服务端按结构约束解码，模型写不出坏 JSON。条数必须定死：
    只给结构时，有的模型（35B-A3B MoE）每批都马上回一个合法的空数组。"""
    sent = []

    def urlopen(req, timeout):
        sent.append(json.loads(req.data))
        return reply('[{"i": 0, "zh": "甲"}, {"i": 1, "zh": "乙"}]')

    monkeypatch.setattr(llm, "urlopen", urlopen)
    url = "http://localhost:11434/v1/chat/completions"
    assert len(llm.ask_json(url, "m", "s", "u", log=quiet, count=2)) == 2
    schema = sent[0]["response_format"]["json_schema"]["schema"]
    assert schema["minItems"] == schema["maxItems"] == 2
    assert schema["items"]["required"] == ["i", "zh"]
    llm.ask_json(url, "m", "s", "u", log=quiet)                            # 不给条数（术语表等）就不带
    assert "response_format" not in sent[1]


def test_server_without_structured_output_falls_back_once(monkeypatch):
    """不认 response_format 的 OpenAI 兼容服务回 400：这次改为不带重发，同一服务和模型以后都不再带，只提示一次。"""
    sent, logged = [], []

    def urlopen(req, timeout):
        body = json.loads(req.data)
        sent.append("response_format" in body)
        if "response_format" in body:
            raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"error": {"message": "unknown field"}}'))
        return reply('[{"i": 0, "zh": "好"}]')

    monkeypatch.setattr(llm, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_NO_SCHEMA", set())
    url = "http://localhost:11434/v1/chat/completions"
    for _ in range(2):
        assert llm.ask_json(url, "old", "s", "u", log=logged.append, count=1) == [{"i": 0, "zh": "好"}]
    assert sent == [True, False, False]
    assert len([m for m in logged if "response_format" in m]) == 1


def test_rejection_unrelated_to_the_schema_is_still_reported(monkeypatch):
    """不带 Schema 重发也被拒（如超出上下文长度），就不是 Schema 的问题：照常抛出，也不关掉 Schema。"""
    def urlopen(req, timeout):
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"error": {"message": "context too long"}}'))

    monkeypatch.setattr(llm, "urlopen", urlopen)
    monkeypatch.setattr(llm, "_NO_SCHEMA", set())
    with pytest.raises(llm.RequestRejected):
        llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u", log=quiet, count=1)
    assert llm._NO_SCHEMA == set()


def test_reply_that_repair_cannot_fix_still_fails(monkeypatch):
    with pytest.raises(ValueError):
        ask_with_reply(monkeypatch, '[{"i": 0, "zh": "缺了引号}]')


def test_paragraph_wrapped_in_brackets_is_sent_without_them(book, monkeypatch):
    """整段被方括号包住的批注（[Wörtlich: "…"]）：小模型会把正文的「]」和 JSON 的括号弄混，输出坏 JSON，
    重试也一样，最后保留原文。送模型前拆掉外层方括号，译完再包回去；缓存仍按原段落记。"""
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    sent = []

    def model(url, model, system, user, timeout=900, **kw):
        srcs = [x["src"] for x in json.loads(user)]
        sent.extend(srcs)
        if any(s.startswith("[") for s in srcs):
            raise ValueError("Expecting ',' delimiter")       # 模拟小模型被方括号搞乱
        return fake_ask_json(url, model, system, user)

    monkeypatch.setattr(translate, "ask_json", model)
    blocks = ['[Wörtlich: "ohne festen Sitz."]', "[Link](http://x) und [Fußnote][1]", "[a] und [b]", "Normal."]
    zh = translate.translate(cfg, blocks, [], quiet)
    assert zh[0] == '[译Wörtlich: "ohne festen Sitz."]'
    assert 'Wörtlich: "ohne festen Sitz."' in sent
    assert zh[3] == "译Normal."
    cache = translate.load_cache(cfg.output / "translate_cache.jsonl", quiet)[0]
    assert cache[translate.block_key(blocks[0])] == zh[0]
    # 只拆整段外层成对的方括号：链接、引用式脚注、两组并列的方括号不动（照样送原文）
    assert "[Link](http://x) und [Fußnote][1]" in sent and "[a] und [b]" in sent


def test_reply_length_is_capped_and_a_cut_off_reply_is_reported(monkeypatch):
    """小模型偶尔陷入重复、一直生成，以前要等 15 分钟超时，还被当成服务故障反复重发。
    现在请求带输出上限（按输入长度留足余量），回复被截断时抛 Truncated，不当成服务故障。"""
    sent = []

    def urlopen(req, timeout):
        sent.append(json.loads(req.data))
        return FakeResponse(json.dumps({"choices": [{"message": {"content": '[{"i": 0, "zh": "好好好'},
                                                     "finish_reason": "length"}]}).encode())

    monkeypatch.setattr(llm, "urlopen", urlopen)
    user = json.dumps([{"i": 0, "src": "x" * 3000}])
    with pytest.raises(llm.Truncated):
        llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", user, log=quiet)
    assert len(sent) == 1 and sent[0]["max_tokens"] >= len(user)          # 一次就停，不当成瞬时故障重发
    assert llm.output_limit("[]") >= 1024                                   # 短请求也留足余量


def test_warmup_reply_cut_off_at_one_token_is_fine(monkeypatch):
    def urlopen(req, timeout):
        return FakeResponse(json.dumps({"choices": [{"message": {"content": "O"}, "finish_reason": "length"}]}).encode())

    monkeypatch.setattr(llm, "urlopen", urlopen)
    assert llm.warmup("http://localhost:11434/v1/chat/completions", "m", log=quiet) >= 0


def test_cut_off_batch_falls_back_to_single_paragraphs_without_retrying(book, monkeypatch):
    """被截断的批次原样重试也一样（温度为 0），直接退回逐段；逐段也被截断的保留原文。"""
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cfg.batch, cfg.parallel = 3, 1
    calls = []

    def model(url, model, system, user, timeout=900, **kw):
        items = json.loads(user)
        calls.append(len(items))
        if len(items) > 1 or "Endlos" in items[0]["src"]:
            raise llm.Truncated("回复被截断")
        return fake_ask_json(url, model, system, user)

    monkeypatch.setattr(translate, "ask_json", model)
    out = translate.translate(cfg, ["Erster Satz.", "Endlos wiederholt.", "Dritter Satz."], [], quiet)
    assert calls == [3, 1, 1, 1]
    assert out == ["译Erster Satz.", "Endlos wiederholt.", "译Dritter Satz."]


def test_finished_batches_are_cached_even_when_another_batch_fails(book, monkeypatch):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    cfg.batch, cfg.parallel = 1, 2
    started = threading.Event()

    def model(url, model, system, user, timeout=900, **kw):
        if "Langsam" in user:
            started.set()
            time.sleep(0.3)
            return fake_ask_json(url, model, system, user)
        started.wait(2)
        raise llm.ModelUnavailable("Ollama 停了")

    monkeypatch.setattr(translate, "ask_json", model)
    with pytest.raises(llm.ModelUnavailable):
        translate.translate(cfg, ["Langsam übersetzt.", "Schnell kaputt."], [], quiet)
    cache = translate.load_cache(cfg.output / "translate_cache.jsonl", quiet)[0]
    assert cache == {translate.block_key("Langsam übersetzt."): "译Langsam übersetzt."}


def test_one_output_folder_one_process(book, tmp_path):
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    with lock.Lock(cfg.output / ".lock"):
        with pytest.raises(lock.Busy):
            pipeline.run(cfg, offline=True)
        with pytest.raises(lock.Busy):
            lock.Lock(cfg.output / ".lock").acquire()


def test_stale_locks_are_taken_over(tmp_path):
    path = tmp_path / ".lock"
    dead = subprocess.Popen(["python3", "-c", "pass"])
    dead.wait()
    for holder in ({"pid": dead.pid, "start": "1"},                              # 进程已不在
                   {"pid": os.getpid(), "start": "not-my-start-time"}):        # pid 被别的进程复用
        if lock.start_time(os.getpid()) is None and holder["pid"] == os.getpid():
            continue                                                            # 平台查不到启动时间
        path.write_text(json.dumps(holder), encoding="utf-8")
        with lock.Lock(path) as held:
            assert held.holder()["pid"] == os.getpid()
        assert not path.exists()


def test_dt_stop_never_signals_a_process_whose_pid_was_reused(tmp_path, monkeypatch):
    if lock.start_time(os.getpid()) is None:
        pytest.skip("这个平台查不到进程启动时间")
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    state = {"pid": os.getpid(), "start": "from-an-earlier-boot", "group": True, "current": "x.pdf", "log": "l"}
    auto.state_path().write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(auto.os, "killpg", lambda *a: pytest.fail("不该停别的进程"), raising=False)  # Windows 没有 killpg
    real_kill = os.kill
    monkeypatch.setattr(auto.os, "kill", lambda pid, sig: real_kill(pid, 0) if sig == 0 else pytest.fail("不该停别的进程"))
    auto.stop()
    assert not auto.state_path().exists()


def test_two_workers_cannot_run_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    with lock.Lock(tmp_path / auto.LOCK_NAME):
        assert auto.worker([tmp_path / "a.pdf"], tmp_path / "log")[0][0] == "未开始"


def test_hung_mineru_fails_the_check_instead_of_hanging(monkeypatch):
    def run(cmd, **kwargs):
        assert kwargs.get("timeout")
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(parse.subprocess, "run", run)
    with pytest.raises(SystemExit, match="超过"):
        parse.check_local_only("mineru")


def test_qa_reports_urls_and_tags_the_model_added():
    from doctrans import qa
    blocks = ["Siehe *https://example.org/doc*.You", "<table><tr><td>a</td></tr></table>", "Normaler Satz.",
              "Login: https://&lt;customer&gt;.eu10.example.cloud"]
    zh = ["见 *https://example.org/doc*。您", "<table><tr><td>甲</td></tr></table>",
          '普通句子。<img src="http://evil.example/x?d=1">', "登录：https://&lt;客户名称&gt;.eu10.example.cloud"]
    assert qa.added_markup(blocks, zh) == [(zh[2][:60], ["http://evil.example", "<img>"])]


def test_qa_does_not_flag_translated_metadata_in_book_catalog_entries():
    from doctrans import qa
    blocks = [
        "A. Example Sample Handbook 2024, 608 pages, hardcover and e-book "
        "[example.invalid/book](http://example.invalid/book)",
        "Copyright 2024 Example Publishing, Boston, first edition 2024",
    ]
    zh = [
        "A. Example Sample Handbook 2024, 608 页，精装版和电子书 "
        "[example.invalid/book](http://example.invalid/book)",
        blocks[1],
    ]

    assert qa.untranslated(blocks, zh) == [blocks[1]]


def test_link_targets_broken_by_the_model_are_restored_from_the_source(book):
    """模型在链接地址里插了空格（「csrc.example. gov」），链接就坏了、质检报「新出现的网址」。
    去掉空白后和原文的链接地址一样的，换回原文的地址；已有缓存不用重译。"""
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    src = "Publications are available at [https://csrc.example.gov/publications.](https://csrc.example.gov/publications)"
    other = "See [the guide](https://example.org/guide) for details."
    broken = "出版物可在[https://csrc.example.gov/publications.](https://csrc.example. gov/publications)获取"
    invented = "详见[指南](https://evil.example/guide)。"                       # 原文没有的地址：不动，交给质检
    cell = ("<table><tr><td>Available at https://www.example.gov/memo.pdf</td>"
            "<td>[doi](https://doi.example/1)</td></tr></table>")                # 同一块里别处有真链接
    linked = ("<table><tr><td>网址：[https://www.example.gov/memo.pdf](https://www.example.gov/memo.pdf)</td>"
              "<td>[doi](https://doi.example/1)</td></tr></table>")
    pairs = [(src, broken), (other, invented), (cell, linked)]
    lines = [{"k": translate.block_key(b), "zh": z, "ui": "auto", "g": None} for b, z in pairs]
    (cfg.output / "translate_cache.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in lines),
                                                      encoding="utf-8")
    zh = translate.translate(cfg, [src, other, cell], [], quiet, offline=True)
    assert zh[2] == ("<table><tr><td>网址：https://www.example.gov/memo.pdf</td>"
                     "<td>[doi](https://doi.example/1)</td></tr></table>")                  # 裸网址不改成链接
    assert zh[0] == "出版物可在[https://csrc.example.gov/publications.](https://csrc.example.gov/publications)获取"
    assert zh[1] == invented


def test_qa_reads_urls_glued_to_the_preceding_word_in_the_source():
    """原文里网址和前一个词粘在一起（OCR 丢了空格），译文把它们分开了：不是新网址。"""
    from doctrans import qa
    blocks = ["Vision Version 1.0 June 2007. Available athttp://www.acqnotes.example/Attachments/vision.pdf"]
    zh = ["愿景 1.0 版，2007 年 6 月。网址：http://www.acqnotes.example/Attachments/vision.pdf"]
    assert qa.added_markup(blocks, zh) == []
    assert qa.hosts("nodata:here and xjavascript:alert(1)") == set()          # 粘着词的 data:/javascript: 不算


def test_qa_lists_index_bibliography_and_catalogue_entries_apart_from_missed_prose():
    """书后索引、参考书目、出版社广告目录保留原文是常规做法：单独列出，不算疑似漏译；正文漏译照报。"""
    from doctrans import qa
    index = "Electricity, 76\nElectrodynamics, 13, 19, 41, 44,\n76\nElectromagnetic theory, 49\n— waves, 63\nManifold (see Continuum)"
    biblio = "The Principle of Relativity: E. Cunningham, Monographs on Physics. Longmans, Green & Co. Camb. Univ. Press, 1920."
    catalogue = "Grahame (Kenneth). THE WIND IN THE WILLOWS. Tenth Edition. Cr. 8vo. 7s. 6d. net."
    titles = "THE BALLAD OF THE WHITE HORSE. ALL THINGS CONSIDERED. TREMENDOUS TRIFLES. ALARMS AND DISCURSIONS."
    prose = "In your schooldays most of you who read this book made acquaintance with the noble building of geometry."
    citation = "The Space-Time Manifold of Relativity: E. B. Wilson and G. N. Lewis, Proc. Amer. Soc. Arts & Science."
    one_entry = "Lowness of structure connected with variability, 149."
    run_in = "Cyanogen bands, 124 Darwinian theory, 116 Davidson, 121 Deductive thought, 116 Derivation of laws, 115"
    linked = "Geology:\n future progress of, 487.\n imperfection of the record, [279](#epub-cf32).\n time, [282](#epub-a1)."
    sentence = "He was born at Shrewsbury on the twelfth of February, 1809, and was the fifth child of a large family."
    year = "I finally left Walden September 6th, and the whole account of my stay there ended in the year of 1847."
    note = '[Tu Mu takes this to mean "facing south," and Ch’en Hao "facing east." Cf. infra, §§ 11, 13.'
    ledger = ("My expenses for the year were as follows, and I bought most of the boards from a merchant whom I shall "
              "call Smith & Co. at a fair price; " * 6)                          # 长段正文里的「& Co.」
    blocks = [index, biblio, catalogue, titles, citation, one_entry, run_in, linked, prose, sentence, year, ledger]
    left = qa.untranslated(blocks, blocks)
    assert [b for b in left if not qa.reference_matter(b)] == [prose, sentence, year, ledger]
    assert not qa.reference_matter(note)                                    # 注释里的「§§ 11, 13.」不是索引
    assert [b for b in left if qa.reference_matter(b)] == blocks[:8]


def test_qa_flags_tables_and_headings_kept_in_the_source_language():
    """翻译失败的段落保留原文（不进缓存）。表格、标题、方括号开头的段落以前整个跳过，失败了也看不出来。
    译文和原文一字不差、又有成段外文的，不管什么格式都报。"""
    from doctrans import qa
    table = "| | PAGE |\n| --- | --- |\n| Frontispiece | iv |\n| Heading to Chapter I. | 1 |\n| Mr. and Mrs. Bennet | 5 |"
    note = "[Tu Mu says that this was the usual practice of the commanders in his time.]"
    done = "| | 页码 |\n| --- | --- |\n| 卷首插图 | iv |"
    footnote = ('<small><span class="docvortex-page-footnote" data-block-type="page_footnote">'
                "5 [https://blog.example.invalid/zero-trust-architecture](https://blog.example.invalid/zt)</span></small>")
    blocks = [table, note, "# Chapter I.", "| ID | SKU |\n| --- | --- |\n| A1 | B2 |", done.replace("页码", "PAGE"), footnote]
    zh = [table, note, "# Chapter I.", blocks[3], done, footnote]           # 只有网址的页脚：标签属性不算外文
    assert qa.untranslated(blocks, zh) == [table, note]                     # 短标题、纯数据表格不报


# ---- API key 与模型预热 ----

def test_api_key_comes_only_from_the_named_environment_variable(book, monkeypatch, tmp_path):
    seen = []

    def urlopen(req, timeout):
        seen.append(req.get_header("Authorization"))
        return reply('[{"i": 0, "zh": "好"}]')

    monkeypatch.setattr(llm, "urlopen", urlopen)
    url = "http://localhost:11434/v1/chat/completions"
    llm.ask_json(url, "m", "s", "u", log=quiet)
    llm.ask_json(url, "m", "s", "u", key="secret-123", log=quiet)
    assert seen == [None, "Bearer secret-123"]

    text = book.read_text(encoding="utf-8").replace("[render]", '[llm]\napi_key_env = "DT_TEST_KEY"\n[render]')
    book.write_text(text, encoding="utf-8")
    cfg = config.load(book)
    monkeypatch.delenv("DT_TEST_KEY", raising=False)
    with pytest.raises(llm.ModelUnavailable, match="DT_TEST_KEY"):
        llm.api_key(cfg.api_key_env)
    monkeypatch.setenv("DT_TEST_KEY", "secret-456")
    assert llm.api_key(cfg.api_key_env) == "secret-456"
    assert llm.api_key("") is None

    book.write_text(text.replace('"DT_TEST_KEY"', '"sk-abc-123"'), encoding="utf-8")
    with pytest.raises(SystemExit, match="环境变量名") as e:
        config.load(book)
    assert "sk-abc-123" not in str(e.value)                              # 写错时也不回显 key


def test_rejected_key_stops_with_a_clear_message(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError("u", 401, "unauthorized", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(llm, "urlopen", urlopen)
    with pytest.raises(llm.ModelUnavailable, match="api_key_env"):
        llm.ask_json("http://localhost:11434/v1/chat/completions", "m", "s", "u", log=quiet)


def test_warmup_loads_the_model_and_tolerates_servers_that_reject_it(monkeypatch, no_warmup):
    bodies = []

    def urlopen(req, timeout):
        bodies.append(json.loads(req.data))
        return reply("OK")

    monkeypatch.setattr(llm, "urlopen", urlopen)
    no_warmup("http://localhost:11434/v1/chat/completions", "m", log=quiet)
    assert bodies[0]["model"] == "m" and bodies[0]["max_tokens"] == 1

    def rejects(req, timeout):
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(llm, "urlopen", rejects)
    no_warmup("http://localhost:11434/v1/chat/completions", "m", log=quiet)  # 不抛出
    with pytest.raises(llm.RemoteNotAllowed):
        no_warmup("http://8.8.8.8/v1/chat/completions", "m", log=quiet)


@pytest.mark.parametrize("value, expect", [(None, "排队，正常 ✓"), ("1", "✓"), ("4", "✓"), ("x", "不是整数")])
def test_doctor_compares_ollama_parallel_with_the_config(monkeypatch, value, expect):
    from doctrans import cli, sysinfo
    monkeypatch.setattr(sysinfo, "service_env", lambda name, var: value)
    cfg = config.Config(input=".", output=".")
    assert expect in cli.ollama_parallel_hint(cfg)[0]
    cfg.llm_url = "http://192.168.1.50:11434/v1/chat/completions"          # 别的机器上的 Ollama 读不到设置
    assert cli.ollama_parallel_hint(cfg) == []


# ---- 运行状态、卡死提示、磁盘预检、完成通知 ----

def test_status_json_tracks_stages_and_batches(book, monkeypatch):
    from doctrans import progress
    stages = []
    real_update = progress.Status.update

    def spy(self, **fields):
        real_update(self, **fields)
        stages.append((self.data["stage"], self.data["done"], self.data["total"]))

    monkeypatch.setattr(progress.Status, "update", spy)
    monkeypatch.setattr(translate, "ask_json", fake_ask_json)
    cfg = config.load(book)
    pipeline.run(cfg)
    seen = [s for s, *_ in stages]
    assert [s for k, s in enumerate(seen) if k == 0 or s != seen[k - 1]] == \
        ["开始", "解析", "导出图片", "体检", "翻译", "核对", "排版", "质检", "完成"]
    assert ("翻译", 0, 2) in stages and ("翻译", 2, 2) in stages          # 每批写进缓存后更新进度
    final = progress.read(cfg.output)
    assert final["stage"] == "完成" and final["pid"] == os.getpid()


def test_status_records_failures(book, monkeypatch):
    from doctrans import progress

    def broken(*a, **k):
        raise llm.ModelUnavailable("连不上")

    monkeypatch.setattr(translate, "ask_json", broken)
    cfg = config.load(book)
    with pytest.raises(llm.ModelUnavailable):
        pipeline.run(cfg)
    data = progress.read(cfg.output)
    assert data["stage"] == "失败" and "连不上" in data["error"]
    assert "连不上" in progress.describe(data)


def test_stalled_or_vanished_runs_are_pointed_out():
    from doctrans import progress
    now = 100_000
    fine = {"stage": "翻译", "done": 3, "total": 10, "updated": now - 60, "heartbeat": now - 10}
    assert "3/10" in progress.describe(fine, now) and "卡住" not in progress.describe(fine, now)
    stalled = {**fine, "updated": now - 41 * 60}
    assert "卡住" in progress.describe(stalled, now)
    assert "卡住" not in progress.describe({**stalled, "stage": "解析"}, now)   # 解析一个范围本来就慢
    gone = {**fine, "heartbeat": now - 10 * 60}
    assert "没有报到" in progress.describe(gone, now)


def test_heartbeat_keeps_beating_while_a_step_runs(tmp_path, monkeypatch):
    from doctrans import progress
    monkeypatch.setattr(progress, "HEARTBEAT", 0.05)
    with progress.Status(tmp_path) as st:
        st.stage("翻译", total=5)
        first = progress.read(tmp_path)["heartbeat"]
        deadline = time.time() + 5  # 等心跳变化，不靠固定时长：Windows 运行机上线程调度和文件替换都可能慢
        later = progress.read(tmp_path)
        while time.time() < deadline and not (later and later["heartbeat"] > first):
            time.sleep(0.05)
            later = progress.read(tmp_path) or later
    assert later["heartbeat"] > first and later["updated"] <= first + 0.01


def test_status_write_retries_when_windows_holds_the_file(tmp_path, monkeypatch):
    """Windows 上 status.json 正被读时 os.replace 报 PermissionError：重试后写成；一直失败也不中断任务。"""
    from doctrans import progress
    monkeypatch.setattr(progress, "REPLACE_WAIT", 0)
    real, fails = os.replace, {"left": 3}

    def flaky(src, dst):
        if fails["left"]:
            fails["left"] -= 1
            raise PermissionError(13, "file in use")
        real(src, dst)

    monkeypatch.setattr(progress.os, "replace", flaky)
    with progress.Status(tmp_path) as st:
        st.stage("翻译", total=2)
        assert progress.read(tmp_path)["stage"] == "翻译"
        fails["left"] = 10 ** 6                                            # 一直被占用：放弃这次写入，不抛异常
        st.advance()
        fails["left"] = 0
    assert progress.read(tmp_path)["stage"] == "完成"


def test_low_disk_stops_before_anything_is_written(book, monkeypatch):
    import collections

    from doctrans import preflight
    Usage = collections.namedtuple("Usage", "total used free")
    monkeypatch.setattr(preflight.shutil, "disk_usage", lambda p: Usage(10, 10, 200 * 1024 ** 2))
    monkeypatch.setattr(translate, "ask_json", lambda *a, **k: pytest.fail("空间不够时不应开始"))
    cfg = config.load(book)
    with pytest.raises(preflight.PreflightFailed, match="磁盘只剩 0.2 GB"):
        pipeline.run(cfg)
    assert not (cfg.output / "translate_cache.jsonl").exists()


def test_worker_notifies_when_done(tmp_path, monkeypatch):
    from doctrans import notify
    sent = []
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    monkeypatch.setattr(notify, "send", lambda title, body, ok=True, log=print: sent.append((title, body, ok)))
    monkeypatch.setattr(auto, "ensure_config", lambda pdf: (_ for _ in ()).throw(RuntimeError("坏了")))
    auto.worker([tmp_path / "a.pdf"], tmp_path / "w.log")
    assert sent == [("doctrans：0 本完成，1 本未完成", "[失败] a.pdf", False)]


def test_notify_command_gets_the_summary_and_desktop_can_be_turned_off(monkeypatch, tmp_path):
    import sys

    from doctrans import notify
    out = tmp_path / "got.txt"
    script = tmp_path / "hook.py"
    script.write_text("import os, sys\nopen(sys.argv[1], 'w', encoding='utf-8').write("
                      "os.environ['DOCTRANS_RESULT'] + '|' + sys.stdin.read())\n", encoding="utf-8")
    monkeypatch.setenv("DOCTRANS_NOTIFY_CMD", f'"{sys.executable}" "{script}" "{out}"')
    monkeypatch.setattr(notify, "_desktop", lambda *a: pytest.fail("DOCTRANS_NOTIFY=off 时不弹桌面通知"))
    errors = []
    notify.send("doctrans：1 本完成", "[完成] a.pdf", ok=True, log=errors.append)
    assert not errors
    assert out.read_text(encoding="utf-8") == "ok|doctrans：1 本完成\n[完成] a.pdf\n"


# ---- dt purge ----

def _purge_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    monkeypatch.setattr(auto.Path, "home", lambda: tmp_path / "userhome")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    pdf = inbox / "Book.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    out = tmp_path / "work" / "Book"
    (out / "images").mkdir(parents=True)
    (out / "qa").mkdir()
    for name in ("zh.pdf", "bi.pdf", "zh.md", "zh.html", "source_1-9.md", "translate_cache.jsonl", "run.log"):
        (out / name).write_text("x", encoding="utf-8")
    (out / "images" / "a.png").write_bytes(b"x" * 10)
    (out / "qa" / "report.md").write_text("x", encoding="utf-8")
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "Book.toml").write_text('input = "../inbox/Book.pdf"\noutput = "../work/Book"\n', encoding="utf-8")
    for d in ("Book", "common"):
        (tmp_path / "glossary" / d).mkdir(parents=True)
    blobs = tmp_path / "userhome" / ".mineru" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "abc").write_bytes(b"copy")
    later = time.time() + 5
    os.utime(out / "zh.pdf", (later, later))                              # 成品比原文和配置新：算完成
    monkeypatch.setattr(auto, "_mineru_running", lambda cfg_paths: None)   # 不替换全局 subprocess.run：锁的存活判断要用
    return pdf, out, blobs


def test_purge_keeps_finished_pdfs_and_reports_by_default(tmp_path, monkeypatch):
    pdf, out, blobs = _purge_workspace(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="--yes"):
        auto.purge(["Book.pdf"])                                          # 测试里 stdin 不是终端：不确认就不删
    assert auto.purge(["book"], yes=True)
    assert sorted(p.name for p in out.iterdir()) == ["bi.pdf", "qa", "zh.pdf"]
    assert pdf.exists() and (blobs / "abc").exists()                     # 原文和 MinerU 副本不动
    assert auto.is_done(config.load(tmp_path / "configs" / "Book.toml"), tmp_path / "configs" / "Book.toml")


def test_purge_all_and_mineru_blobs(tmp_path, monkeypatch):
    pdf, out, blobs = _purge_workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(auto.sys, "stdin", type("Tty", (), {"isatty": staticmethod(lambda: True)})())
    assert auto.purge(["Book"], everything=True, ask=lambda q: "no") == []          # 没输入 yes 就不删
    assert out.exists()
    assets = blobs.parent / "doclib" / "temp" / "read-assets"
    assets.mkdir(parents=True)
    (assets / "page.png").write_bytes(b"copy")
    auto.purge(["Book"], everything=True, mineru=True, ask=lambda q: "yes")
    assert not assets.exists() and assets.parent.is_dir()                           # 导出图片的副本也删，别的不动
    assert not out.exists() and not (tmp_path / "configs" / "Book.toml").exists()
    assert not (tmp_path / "glossary" / "Book").exists() and (tmp_path / "glossary" / "common").exists()
    assert pdf.exists() and blobs.is_dir() and not any(blobs.iterdir())


def test_notify_command_keeps_quoted_windows_paths(monkeypatch):
    from doctrans import notify
    monkeypatch.setattr(notify.os, "name", "nt")
    assert notify.split_command(r'"C:\Program Files\Py\python.exe" "C:\a b\hook.py" --x') == \
        [r"C:\Program Files\Py\python.exe", r"C:\a b\hook.py", "--x"]


def test_mineru_server_state_is_read_from_its_status_command(monkeypatch):
    def run(text):
        return lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, text, "")
    monkeypatch.setattr(auto.subprocess, "run", run("Server is running (pid 9)"))
    assert auto._mineru_running([]) == "mineru"
    monkeypatch.setattr(auto.subprocess, "run", run("Server is not running."))
    assert auto._mineru_running([]) is None


def test_purge_refuses_while_something_is_running(tmp_path, monkeypatch):
    pdf, out, blobs = _purge_workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(auto, "_mineru_running", lambda cfg_paths: "mineru")
    with pytest.raises(SystemExit, match="server stop"):
        auto.purge([], mineru=True, yes=True)
    with lock.Lock(out / ".lock"):                                         # 有进程正在写这本书
        with pytest.raises(lock.Busy):
            auto.purge(["Book"], yes=True)
    assert (out / "translate_cache.jsonl").exists()


def test_llm_url_environment_variable_overrides_the_config(book, monkeypatch):
    """容器方式里 DOCTRANS_LLM_URL 指向 compose 里的 ollama，宿主机上生成的配置（写的 localhost）不用改。"""
    monkeypatch.delenv("DOCTRANS_LLM_URL", raising=False)
    assert config.load(book).llm_url.startswith("http://localhost:")
    monkeypatch.setenv("DOCTRANS_LLM_URL", "http://ollama:11434/v1/chat/completions")
    assert config.load(book).llm_url == "http://ollama:11434/v1/chat/completions"
    assert config.Config(input=".", output=".").llm_url == "http://ollama:11434/v1/chat/completions"


def test_mineru_bin_environment_variable_overrides_the_config(book, monkeypatch):
    monkeypatch.delenv("DOCTRANS_MINERU_BIN", raising=False)
    book.write_text(book.read_text(encoding="utf-8") +
                    '\n[mineru]\nbin = "/host/.local/bin/mineru"\n', encoding="utf-8")
    # 带 / 的路径按配置文件所在目录解析成绝对路径：Windows 上会补上配置文件所在的盘符，期望值按同样规则算
    assert config.load(book).mineru == str((book.parent / "/host/.local/bin/mineru").resolve())
    monkeypatch.setenv("DOCTRANS_MINERU_BIN", "mineru")
    assert config.load(book).mineru == "mineru"
    assert config.Config(input=".", output=".").mineru == "mineru"


def _other_container(monkeypatch):
    """模拟本进程在一个容器里；记录里的 pid 属于同一台机器上的另一个 PID 命名空间。"""
    monkeypatch.setattr(lock, "namespace", lambda: ("boot-1", "pid:[1111]"))
    return {"pid": 7, "start": "x", "boot": "boot-1", "pidns": "pid:[2222]", "since": time.time()}


def test_lock_held_in_another_container_is_judged_by_its_heartbeat(tmp_path, monkeypatch):
    holder = _other_container(monkeypatch)
    path = tmp_path / ".lock"
    path.write_text(json.dumps(holder), encoding="utf-8")
    with pytest.raises(lock.Busy, match="另一个容器"):   # 心跳新鲜：pid 在这里查不到也不能抢
        lock.Lock(path).acquire()
    old = time.time() - 4 * lock.HEARTBEAT
    os.utime(path, (old, old))
    with lock.Lock(path) as held:                         # 3 分钟没心跳：对方已不在
        assert held.holder()["pidns"] == "pid:[1111]"
    path.write_text(json.dumps({**holder, "boot": "boot-0"}), encoding="utf-8")
    with lock.Lock(path):                                 # 机器重启过：直接失效
        pass


def test_lock_heartbeat_refreshes_the_lock_file(tmp_path, monkeypatch):
    monkeypatch.setattr(lock, "HEARTBEAT", 0.05)
    path = tmp_path / ".lock"
    with lock.Lock(path):
        old = time.time() - 600
        os.utime(path, (old, old))
        time.sleep(0.3)
        assert time.time() - path.stat().st_mtime < 60


def test_status_and_stop_leave_a_task_in_another_container_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path))
    state = {**_other_container(monkeypatch), "group": True, "current": "x.pdf", "log": "l",
             "started": time.time(), "todo": [], "output": None}
    auto.state_path().write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / auto.LOCK_NAME).write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(auto.os, "killpg", lambda *a: pytest.fail("不该停别的进程"), raising=False)
    monkeypatch.setattr(auto.os, "kill", lambda *a: pytest.fail("不该停别的进程"))
    assert auto.running()["current"] == "x.pdf"
    auto.stop()
    assert "另一个容器" in capsys.readouterr().out
    assert auto.state_path().exists() and (tmp_path / auto.LOCK_NAME).exists()


def test_windows_tasklist_output_is_read_as_bytes():
    """Windows 上上次运行被强制结束、留下锁文件时，再跑要能认出锁已过期：tasklist 对不存在的进程打一行 GBK 的中文提示，
    以前按 UTF-8 解码失败、stdout 成了 None，直接报 TypeError。"""
    from doctrans.lock import listed_by_tasklist
    missing = "信息: 没有运行的任务匹配指定标准。\r\n".encode("gbk")
    alive = b'"python.exe","29880","Console","1","51,200 K"\r\n'
    assert not listed_by_tasklist(missing, 29880)
    assert not listed_by_tasklist(None, 29880)
    assert listed_by_tasklist(alive, 29880)
    assert not listed_by_tasklist(alive, 2988)  # 不能把 29880 当成 2988


def test_numbered_references_in_technical_reports_are_reference_matter():
    """技术报告的参考文献「[1] 作者 (2019) 题名」「[2] … April 2014.」保留原文，不算漏译；
    以「[1]」开头的正文脚注、没有年份的方括号文字照旧。"""
    from doctrans import qa
    refs = ["[1] Cam-Winget N (ed.), Appala S, Pope S, Saint-Andre P (2019) Using Extensible Messaging and Presence "
            "Protocol (XMPP) for Security Information Exchange. RFC 8600.",
            "[2] Software Defined Perimeter Working Group “SDP Specification 1.0” Cloud Security Alliance. April 2014.",
            "[12] Stanton B, Theofanos MF (2016) Security Fatigue. IT Professional 18(5):26-32."]
    for ref in refs:
        assert qa.reference_matter(ref), ref
    note = "[3] This guidance applies to every agency that runs its own network, and the operators should read it first."
    assert not qa.reference_matter(note)
    assert not qa.reference_matter("[Tu Mu takes this to mean facing south, in the year of the campaign.]")


def test_headings_that_are_only_a_chapter_number_are_kept_and_not_sent(book, monkeypatch):
    """「# I.」「# III.」「## 12」这类只有章号的标题照原样保留、不送模型：模型时而保留、时而译成「第三章」，前后不一。"""
    from .conftest import fake_ask_json as fake
    cfg = config.load(book)
    cfg.output.mkdir(parents=True, exist_ok=True)
    sent = []
    monkeypatch.setattr(translate, "ask_json", lambda url, model, system, user, **kw: sent.append(user) or fake(url, model, system, user))
    monkeypatch.setattr(llm, "warmup", lambda *a, **kw: 0)
    assert not translate.CHAPTER_NUMBER.fullmatch("# CIVIL") and not translate.CHAPTER_NUMBER.fullmatch("# DID")
    assert translate.CHAPTER_NUMBER.fullmatch("# XLIV.") and translate.CHAPTER_NUMBER.fullmatch("## MCMXII")
    blocks = ["# I.", "Als Gregor Samsa erwachte.", "# **III.**", "## 12", "# III. Die Rückkehr", "# I"]
    zh = translate.translate(cfg, blocks, [], lambda m: None)
    assert zh[0] == "# I." and zh[2] == "# **III.**" and zh[3] == "## 12" and zh[5] == "# I"
    assert zh[4] == "# 译III. Die Rückkehr"                                      # 章号后面有标题：照常翻译
    assert not any('"# I."' in s or "III.**" in s or '"## 12"' in s for s in sent)


def test_qa_reports_words_split_between_chinese_and_latin_letters():
    """「The Project Gutenberg eBook」译成「格utenberg电子书」：前半个字母被换成汉字，后半截留着。原文和代码里的正常混排不报。"""
    from doctrans import qa
    blocks = ["## The Project Gutenberg eBook of Die Verwandlung", "Use pip install numpy to set it up.", "He met Kafka in Prague."]
    zh = ["## 格utenberg电子书：《变形记》", "用 pip install numpy 安装。", "他在布拉格见到了卡夫卡。"]
    assert qa.split_words(blocks, zh) == [("格utenberg", "Gutenberg")]
    assert qa.split_words(["Das ist iOS und eBay."], ["这是 iOS 和 eBay。"]) == []
    assert qa.split_words(["Visit the Gutenberg site."], ["访问古腾堡utenberg网站。"]) == [("堡utenberg", "Gutenberg")]


def test_windows_background_job_gets_a_hidden_console(tmp_path, monkeypatch, capsys):
    """Windows 上后台任务不能用 DETACHED_PROCESS：它再启动的 mineru.exe、powershell 每个都会弹出一个终端窗口
    （本机实测）。要用 CREATE_NO_WINDOW，子进程共用一个看不见的控制台。"""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    monkeypatch.setattr(auto, "plan", lambda args: ([pdf], []))
    monkeypatch.setattr(auto, "running", lambda: None)
    monkeypatch.setattr(auto, "find_config", lambda p: None)
    monkeypatch.setattr(auto, "home", lambda: tmp_path)
    monkeypatch.setattr(auto.config, "machine", lambda: None)
    monkeypatch.setattr("doctrans.cli.env_check", lambda cfg: (True, []))
    monkeypatch.setattr(auto.os, "name", "nt")
    monkeypatch.setattr(auto.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(auto.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(auto.subprocess, "DETACHED_PROCESS", 0x8, raising=False)
    seen = {}
    monkeypatch.setattr(auto.subprocess, "Popen", lambda cmd, **kw: seen.update(kw))
    auto.start([str(pdf)])
    assert seen["creationflags"] == 0x08000000 | 0x200


@pytest.mark.parametrize("output", ["..", "../..", "../work", "../inbox", "~"])
def test_purge_refuses_outputs_that_are_not_a_book_directory(tmp_path, monkeypatch, output):
    """手改的配置把 output 指到工作区、家目录或放原文的目录时，dt purge --all --yes 不能把它们删掉。"""
    pdf, out, blobs = _purge_workspace(tmp_path, monkeypatch)
    target = (tmp_path / "userhome").as_posix() if output == "~" else output
    (tmp_path / "configs" / "Book.toml").write_text(f'input = "../inbox/Book.pdf"\noutput = "{target}"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="不删"):
        auto.purge(["Book"], everything=True, yes=True)
    assert pdf.exists() and out.exists() and (tmp_path / "configs").exists()


def test_purge_refuses_a_directory_without_doctrans_files(tmp_path, monkeypatch):
    pdf, out, blobs = _purge_workspace(tmp_path, monkeypatch)
    other = tmp_path / "photos"
    other.mkdir()
    (other / "a.jpg").write_bytes(b"x")
    (tmp_path / "configs" / "Book.toml").write_text(f'input = "../inbox/Book.pdf"\noutput = "{other.as_posix()}"\n', encoding="utf-8")
    with pytest.raises(SystemExit, match="不像输出目录"):
        auto.purge(["Book"], yes=True)
    assert (other / "a.jpg").exists()


def test_numbered_references_in_paper_collections_are_reference_matter():
    from doctrans import qa
    for ref in ("1. Muster, J., Beispiel, O. (eds.): The Digital Shopfloor. River Publishers (2019)",
                "7. Wang, Y.: A cognitive informatics reference model. Int. J. Cogn. Inform. 3(1), 1–16 (2009c)",
                "12. Some Group: Reference architecture, 2021. [https://doi.org/10.1000/x](https://doi.org/10.1000/x)"):
        assert qa.reference_matter(ref), ref
    for step in ("1. In 2019, the company decided to move all of its planning data into the new system.",
                 "3. Open the Settings dialog, select the fiscal year 2021, and choose Save to keep your changes.",
                 "2. Muster, J., asks the buyer to confirm the order before it is released to the supplier."):
        assert not qa.reference_matter(step), step
