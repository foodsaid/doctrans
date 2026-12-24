"""解析进度：从 MinerU 日志的真实格式里取数字，取不到时不影响解析。"""
import subprocess

from doctrans import parse, parse_progress

HEAD = "2026-12-24 20:26:11.683 +08:00 | INFO     | mineru.backend.analysis.pdf.window:_log_processing_window:117 - "


def window(n, first, last, pages=316):
    return f"{HEAD}Hybrid processing window {n}/5: pages {first}-{last}/{pages} (64 pages)\n"


def blocks(done, total):
    return f"\rVLM Predict:  {100 * done // total}%|█████▋    | {done}/{total} [15:15<11:25,  1.40s/it]"


def watcher(tmp_path, text="", pages=316):
    path, seen = tmp_path / "log", []
    path.write_text(text, encoding="utf-8")
    watch = parse_progress.Watch(pages, lambda *a: seen.append(a), path)

    def write(more, mode="a"):
        with open(path, mode, encoding="utf-8", newline="") as f:
            f.write(more)
        watch.check()
        return seen
    return write


def test_pages_are_counted_from_ranges():
    assert parse_progress.page_count("2-7,12-327") == 322 and parse_progress.page_count("5") == 1


def test_window_and_formula_counts_become_pages(tmp_path):
    write = watcher(tmp_path, window(4, 193, 256) + blocks(5, 10))                # 上一本书留下的：不算
    assert write("\rLayout Predict: 100%|███| 64/64 [00:09<00:00,  7.06it/s]") == []
    assert write(window(1, 1, 64)) == [(0, "第 1/5 段")]
    assert write(blocks(1138, 1138) + "\n" + window(2, 65, 128))[1:] == [(64, "第 2/5 段")]
    assert write(blocks(1, 1126) + blocks(563, 1126))[2:] == [(96, "第 2/5 段，公式和表格 563/1126")]
    assert len(write("\rOCR-det: 100%|███| 843/843 [00:13<00:00]")) == 3          # 没有新的识别进度：不重复报


def test_a_line_cut_in_half_is_read_next_time(tmp_path):
    write, line = watcher(tmp_path), window(2, 65, 128)
    assert write(line[:-30]) == []
    assert write(line[-30:]) == [(64, "第 2/5 段")]


def test_other_jobs_and_new_or_missing_logs(tmp_path):
    write = watcher(tmp_path, "x" * 5000)
    assert write(window(1, 1, 64, pages=280) + blocks(1, 2)) == []                # 别的程序在解析另一份文档
    assert write(window(3, 129, 192), mode="w") == [(128, "第 3/5 段")]            # 日志换了新文件
    seen = []
    parse_progress.Watch(3, seen.append, tmp_path / "none").check()
    assert seen == []


def test_parse_reports_pages_across_ranges_and_skips_cached_ones(tmp_path, monkeypatch):
    log, seen = tmp_path / "log", []
    log.write_text("")
    monkeypatch.setattr(parse, "check_local_only", lambda mineru: True)
    monkeypatch.setattr(parse_progress.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(parse_progress, "LOG", "log")
    real = parse_progress.Watch
    monkeypatch.setattr(parse_progress, "Watch", lambda pages, report: real(pages, report, poll=0.01))

    def run(cmd, timeout):
        with open(log, "a", encoding="utf-8") as f:
            f.write(f"{HEAD}Hybrid processing window 1/1: pages 1-10/10 (10 pages)\n" + blocks(5, 10))
        for _ in range(500):
            if seen:
                break
            parse.time.sleep(0.01)
        cmd[-1].write_text("新解析的", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(parse, "_run", run)
    (tmp_path / "source_2-7.md").write_text("有缓存的", encoding="utf-8")
    cfg = type("Cfg", (), {"output": tmp_path, "mineru": "mineru", "input": "x.pdf"})()
    assert parse.parse_pdf(cfg, "2-7,12-21", on_progress=lambda *a: seen.append(a)) == "有缓存的\n\n新解析的"
    assert seen == [(11, 16, "第 1/1 段，公式和表格 5/10")]
