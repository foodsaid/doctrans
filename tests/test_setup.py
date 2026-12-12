"""dt setup 和安装脚本：用假的 MinerU，不联网、不改真实的 MinerU 设置。"""
import re
import subprocess
from pathlib import Path

from doctrans import parse, setup_env

ROOT = Path(__file__).resolve().parent.parent


def fake_mineru(calls, version="4.4.0", mode="managed"):
    def run(cmd, timeout=None, **kw):
        calls.append(cmd[1:])
        out = {"--version": f"mineru, version {version}", "status": "running", "get": f"parse_server.local.mode = {mode}"}
        text = next((v for k, v in out.items() if k in cmd), "")
        if cmd[1:3] == ["telemetry", "status"]:
            text = "state: disabled"
        return subprocess.CompletedProcess(cmd, 0, text, "")
    return run


def test_setup_creates_the_workspace_and_says_how_to_install_a_missing_mineru(tmp_path):
    lines = []
    ok, todo = setup_env.setup(tmp_path / "data", log=lines.append, which=lambda _: None)
    assert not ok and all((tmp_path / "data" / d).is_dir() for d in setup_env.WORKSPACE)
    assert any(f"mineru=={setup_env.MINERU_VERSION}" in t for t in todo)


def test_setup_locks_mineru_to_local_mode_and_checks_models_without_downloading(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(parse, "_run", fake_mineru(calls))
    monkeypatch.setattr(parse, "check_listen", lambda: True)
    home = tmp_path / ".mineru"
    ok, todo = setup_env.setup(tmp_path / "data", log=lambda m: None, run=fake_mineru(calls),
                               which=lambda _: "/bin/mineru", mineru_home=home)
    assert ["config", "set", "parse_server.local.mode", "managed"] in calls and ["telemetry", "disable"] in calls
    assert not any("download" in " ".join(c) for c in calls)                  # 只给出下载命令，不自己下
    assert any("mineru-kit models download" in t for t in todo)
    (home / "models" / "standard").mkdir(parents=True)
    ok, todo = setup_env.setup(tmp_path / "data", log=lambda m: None, run=fake_mineru(calls),
                               which=lambda _: "/bin/mineru", mineru_home=home)
    assert not any("models download" in t for t in todo)
    _, todo = setup_env.setup(tmp_path / "data", log=lambda m: None, run=fake_mineru(calls, version="4.5.1"),
                              which=lambda _: "/bin/mineru", mineru_home=home)
    assert any("--force" in t and setup_env.MINERU_VERSION in t for t in todo)   # 版本不是已验证的：提示换回


def test_install_scripts_pin_the_verified_mineru_and_the_released_version():
    """安装脚本里的 MinerU 版本和 doctrans 版本跟代码、pyproject 一致，发版时一起改。"""
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M).group(1)
    deps = (ROOT / "docs" / "dependencies.md").read_text(encoding="utf-8")
    assert f"mineru=={setup_env.MINERU_VERSION}" in deps
    for name in ("install.sh", "install.ps1"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert f'MINERU_VERSION="{setup_env.MINERU_VERSION}"' in text or f'$MineruVersion = "{setup_env.MINERU_VERSION}"' in text, name
        assert re.search(rf'[-"]{re.escape(version)}[}}"]', text), name           # 默认安装的版本 = pyproject
        assert "SHA256SUMS" in text and "--require-hashes" in text, name      # 校验发布包、按哈希装依赖


def test_font_check_asks_fontconfig_for_the_css_families():
    """macOS、Linux 不按文件声明字体，靠 CSS 里的族名由 fontconfig 找：环境检查要问 fontconfig，不能一律报没找到。"""
    from doctrans import render

    def fc(found):
        def run(cmd, **kw):
            name = cmd[-1]
            family = name if name in found else "Verdana"
            return subprocess.CompletedProcess(cmd, 0, f"{family},Other", "")
        return run

    assert render.system_cjk_family(run=fc({"PingFang SC"}), which=lambda _: "/usr/bin/fc-match") == "PingFang SC"
    assert render.system_cjk_family(run=fc(set()), which=lambda _: "/usr/bin/fc-match") is None
    assert render.system_cjk_family(run=fc({"PingFang SC"}), which=lambda _: None) is None   # 没有 fontconfig
