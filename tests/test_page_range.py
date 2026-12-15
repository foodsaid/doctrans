"""页码范围算错时不能悄悄「完成」：只有一条目录书签的 PDF、选中的页太少、没有可翻译的内容。"""
import dataclasses

import pymupdf as fitz
import pytest

from doctrans import config, pipeline, preflight, qa
from doctrans.inspect_pdf import inspect, suggest


def one_bookmark_pdf(path, pages=30, toc_pages=2, page_numbers=False, later=()):
    """第 1 页空白，接着是编号开头、行尾没有页码的印刷目录（最后一页只有几行），再后面是正文；只有一条目录书签。"""
    doc = fitz.open()
    doc.new_page()
    for n in range(toc_pages):
        page = doc.new_page()
        rows = 4 if n == toc_pages - 1 else 30
        for k in range(rows):
            text = "Continued overview" if rows == 4 and k == 3 else f"{n + 1}.{k + 1}     Launching the application"
            page.insert_text((60, 60 + 20 * k), text + (f" {10 + k}" if page_numbers else ""), fontsize=9)
    for n in range(pages - toc_pages - 1):
        page = doc.new_page()
        page.insert_text((60, 60), f"{n + 1}        Copyright", fontsize=14)
        for k in range(25):
            page.insert_text((60, 90 + 20 * k), "The software is described for the users of this system.", fontsize=9)
    doc.set_toc([[1, "Table of Contents", 2], *later])
    doc.save(path)
    return fitz.open(path)


def test_single_contents_bookmark_does_not_swallow_the_book(tmp_path):
    assert suggest(one_bookmark_pdf(tmp_path / "a.pdf"))[0] == "1,4-30"
    assert suggest(one_bookmark_pdf(tmp_path / "b.pdf", page_numbers=True))[0] == "1,4-30"
    assert suggest(one_bookmark_pdf(tmp_path / "c.pdf", pages=120, toc_pages=7))[0] == "1,9-120"
    # 后面有书签，但隔了大半本书
    assert suggest(one_bookmark_pdf(tmp_path / "d.pdf", pages=100, toc_pages=3, later=[[1, "Appendix", 90]]))[0] == "1,5-100"
    # 目录书签指的那页不像目录：只跳过那一页
    plain = one_bookmark_pdf(tmp_path / "e.pdf", toc_pages=0)
    assert suggest(plain)[0] == "1,3-30"


def test_inspect_warns_when_it_would_skip_most_of_the_book(tmp_path, capsys, monkeypatch):
    path = tmp_path / "a.pdf"
    one_bookmark_pdf(path)
    assert "注意: 建议只翻" not in inspect(path, tmp_path / "configs").read_text(encoding="utf-8")
    monkeypatch.setattr("doctrans.inspect_pdf.suggest", lambda doc: ("1", None, None, "numbers"))
    out = inspect(path, tmp_path / "configs", name="other")
    assert "# 注意: 建议只翻 1/30 页，请核对 pages\npages = \"1\"" in out.read_text(encoding="utf-8")
    assert "注意: 建议只翻 1/30 页，请核对 pages" in capsys.readouterr().out
    assert config.load(out).pages == "1"


@pytest.mark.parametrize("mode", ["stop", "warn"])
def test_nothing_to_translate_is_a_failure(tmp_path, mode):
    path = tmp_path / "a.pdf"
    one_bookmark_pdf(path)
    cfg = config.Config(input=path, output=tmp_path / "work", pages="1", preflight=mode)
    with pytest.raises(preflight.PreflightFailed, match="没有可翻译的内容"):
        pipeline.run(cfg, offline=True)
    report = (cfg.output / "qa" / "preflight.md").read_text(encoding="utf-8")
    assert "[stop] 没有可翻译的内容" in report and "[stop] 选中的页太少" in report
    assert not (cfg.output / "zh.pdf").exists()


def test_small_page_ranges_stop_unless_allowed(tmp_path):
    doc = one_bookmark_pdf(tmp_path / "a.pdf")
    cfg = config.Config(input=tmp_path / "a.pdf", output=tmp_path / "work", pages="4-8")
    names = lambda c: [(level, name) for level, name, *_ in preflight.check(c, doc, ["Text."])]
    assert names(cfg) == [("stop", "选中的页太少")]
    assert names(dataclasses.replace(cfg, min_pages=0)) == []
    assert names(dataclasses.replace(cfg, pages="4-9")) == []                     # 正好 20%
    assert names(dataclasses.replace(cfg, pages="all")) == []
    assert preflight.check(cfg, None, ["Text."]) == []                            # EPUB、Word 整本翻译，不看页数


def test_min_pages_is_validated(tmp_path):
    path = tmp_path / "a.toml"
    for value, ok in [("0", True), ("0.5", True), ("20", False), ("true", False), ('"x"', False)]:
        path.write_text(f'input = "a.pdf"\noutput = "w"\n[qa]\nmin_pages = {value}\n', encoding="utf-8")
        if ok:
            config.load(path)
        else:
            with pytest.raises(SystemExit, match="min_pages"):
                config.load(path)


def test_report_does_not_claim_zero_missing_when_nothing_was_translated(tmp_path):
    doc = fitz.open()
    doc.new_page()
    doc.save(tmp_path / "zh.pdf")
    cfg = config.Config(input=tmp_path / "a.pdf", output=tmp_path)
    assert qa.report(cfg, [], [], []).startswith("错误")
    assert "什么都没有翻译" in (tmp_path / "qa" / "report.md").read_text(encoding="utf-8")
