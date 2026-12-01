"""生成 GitHub Release 的发版说明：CHANGELOG.md 里本版本的章节（人工写的分类说明）
+ 与上一个版本相比的依赖版本变化（从锁定清单自动对比）+ 完整提交列表。

用法：python scripts/release_notes.py v0.2.0 > notes.md
本版本在 CHANGELOG.md 里没有章节、或章节为空时报错退出，发布流程随之中止。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCKS = {"requirements.txt": "运行依赖", "requirements-dev.txt": "开发与测试依赖"}


def changelog_section(text, version):
    """CHANGELOG 中「## [版本] - 日期」到下一个「## [」之间的内容（不含标题行）。"""
    m = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.S | re.M)
    if not m:
        raise SystemExit(f"CHANGELOG.md 里没有 [{version}] 的章节")
    body = m.group(1).strip()
    if not re.search(r"^- ", body, re.M):
        raise SystemExit(f"CHANGELOG.md 的 [{version}] 章节没有任何条目")
    return body


def pins(text):
    """锁定清单里的 {包名: 版本}。"""
    return {m.group(1).lower(): m.group(2) for m in re.finditer(r"^([A-Za-z0-9_.\-]+)==([^\s;]+)", text, re.M)}


def pin_changes(old, new):
    """[(包, 原版本, 新版本)]，新增的原版本为空，移除的新版本为空。"""
    names = sorted(set(old) | set(new))
    return [(n, old.get(n, ""), new.get(n, "")) for n in names if old.get(n) != new.get(n)]


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def previous_tag(tag):
    return git("describe", "--tags", "--abbrev=0", "--match", "v*", f"{tag}^") or None


def file_at(ref, path):
    return git("show", f"{ref}:{path}") if ref else ""


def main(tag):
    version = tag.removeprefix("v")
    lines = [changelog_section((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), version), ""]
    prev = previous_tag(tag)
    base = prev or git("rev-list", "--max-parents=0", tag)

    dep_lines = []
    for path, label in LOCKS.items():
        changes = pin_changes(pins(file_at(base, path)), pins(file_at(tag, path)))
        if changes:
            dep_lines += [f"**{label}**（`{path}`）", "", "| 包 | 原版本 | 新版本 |", "|---|---|---|"]
            dep_lines += [f"| {n} | {o or '（新增）'} | {v or '（移除）'} |" for n, o, v in changes] + [""]
    lines += ["### 锁定依赖的版本变化（自动生成）", ""]
    if not prev:
        lines += ["首个发布版本：锁定的依赖版本见附件 requirements.txt。", ""]
    else:
        lines += dep_lines or ["与上一版本相比没有变化。", ""]

    commits = git("log", "--no-merges", "--format=- %s (%h)", f"{prev}..{tag}" if prev else tag)
    since = f"自上一版本 {prev}" if prev else "首个发布版本，全部提交"
    lines += [f"### 提交列表（{since}，自动生成）", "", commits or "（无）", ""]
    repo = os.environ.get("GITHUB_REPOSITORY")
    if prev and repo:
        lines.append(f"完整对比：https://github.com/{repo}/compare/{prev}...{tag}")
    print("\n".join(lines))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("v"):
        raise SystemExit("用法：python scripts/release_notes.py vX.Y.Z")
    main(sys.argv[1])
