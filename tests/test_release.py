"""发版管理：版本号必须有对应的变更记录；发版说明脚本的解析逻辑。"""
import importlib.util
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("release_notes", ROOT / "scripts" / "release_notes.py")
release_notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_notes)


def test_current_version_has_a_dated_changelog_section():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", text, re.M), version
    assert release_notes.changelog_section(text, version)
    assert "## [未发布]" in text


def test_changelog_section_extraction_and_errors():
    text = "# 变更记录\n\n## [未发布]\n\n## [1.1.0] - 2026-01-02\n\n### 新增\n\n- 甲\n\n## [1.0.0] - 2026-01-01\n\n- 乙\n"
    assert release_notes.changelog_section(text, "1.1.0") == "### 新增\n\n- 甲"
    assert release_notes.changelog_section(text, "1.0.0") == "- 乙"
    with pytest.raises(SystemExit):
        release_notes.changelog_section(text, "2.0.0")                 # 没有章节
    with pytest.raises(SystemExit):
        release_notes.changelog_section(text, "未发布")                 # 章节为空


def test_pin_changes_lists_upgrades_additions_and_removals():
    old = release_notes.pins("a==1.0\nB==2.0 ; sys_platform == 'win32'\n    # via x\nc==3.0\n")
    new = release_notes.pins("a==1.1\nb==2.0\nd==4.0\n")
    assert release_notes.pin_changes(old, new) == [("a", "1.0", "1.1"), ("c", "3.0", ""), ("d", "", "4.0")]


def test_hashed_lockfile_pins_are_still_read():
    text = "a==1.0 ; python_version >= '3.11' \\\n    --hash=sha256:00\n    # via x\nb==2.0 \\\n    --hash=sha256:11\n"
    assert release_notes.pins(text) == {"a": "1.0", "b": "2.0"}


def test_every_documented_mineru_install_uses_the_verified_version():
    """CI 的 mineru-audit 从 dependencies.md 的「当前已验证版本为」读版本；各处安装命令必须和它一致。"""
    deps = (ROOT / "docs" / "dependencies.md").read_text(encoding="utf-8")
    verified = re.search(r"当前已验证版本为 ([0-9][0-9.]*[0-9])", deps).group(1)
    for name in ("README.md", "README.zh-CN.md", "docs/manual.md", "docs/dependencies.md", "skill/SKILL.md",
                 "docker/requirements-mineru.txt", "requirements-mineru.txt"):
        for version in re.findall(r"mineru==([0-9][0-9.]*[0-9])", (ROOT / name).read_text(encoding="utf-8")):
            assert version == verified, f"{name} 里写的是 mineru=={version}，已验证版本是 {verified}"


def test_release_ships_the_mineru_lockfile_the_install_scripts_use():
    """一键安装脚本从 Release 下载 requirements-mineru.txt 按哈希装 MinerU：发布流程要把它放进产物，
    它才会进 SHA256SUMS 和来源证明。"""
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert re.search(r"cp requirements\.txt requirements-mineru\.txt scripts/install\.sh scripts/install\.ps1 dist/", workflow)
    lock = (ROOT / "requirements-mineru.txt").read_text(encoding="utf-8")
    assert "--hash=sha256:" in lock and "onnxruntime-windowsml" in lock and "sys_platform == 'darwin'" in lock  # 三个平台都在
    for script in ("scripts/install.sh", "scripts/install.ps1"):
        text = (ROOT / script).read_text(encoding="utf-8-sig")
        assert "requirements-mineru.txt" in text and "--require-hashes --reinstall" in text
        assert "uv pip sync" in text                                              # 删掉清单里没有的包，见下
    for name in ("requirements-mineru.txt", "docker/requirements-mineru.txt"):    # 有漏洞的包和只有网页界面才要的包，doctrans 用不到
        packages = set(re.findall(r"^([\w.-]+)==", (ROOT / name).read_text(encoding="utf-8"), re.M))
        assert not packages & {"orjson", "gradio", "mineru-webui"}, name
        assert "gh attestation verify" in text and "release.yml" in text


def test_shell_variables_are_braced_before_chinese_text():
    """macOS 自带的 bash 3.2 把「$VAR（」里的全角括号当成变量名的一部分，set -u 下脚本当场中止。"""
    for path in [*(ROOT / "scripts").glob("*.sh"), *(ROOT / ".githooks").iterdir()]:
        assert not re.findall(r"\$[A-Za-z_][A-Za-z_0-9]*[^\x00-\x7f]", path.read_text(encoding="utf-8")), path
