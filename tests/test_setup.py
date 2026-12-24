"""dt setup 和安装脚本：用假的 MinerU，不联网、不改真实的 MinerU 设置。"""
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from doctrans import parse, setup_env

ROOT = Path(__file__).resolve().parent.parent


def fake_mineru(calls, version="4.4.0", mode="managed", models_ok=True):
    def run(cmd, timeout=None, **kw):
        calls.append(cmd[1:])
        out = {"--version": f"mineru, version {version}", "status": "running", "get": f"parse_server.local.mode = {mode}"}
        text = next((v for k, v in out.items() if k in cmd), "")
        if cmd[1:3] == ["telemetry", "status"]:
            text = "state: disabled"
        return subprocess.CompletedProcess(cmd, int("verify" in cmd and not models_ok), text, "")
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
    _, todo = setup_env.setup(tmp_path / "data", log=lambda m: None, run=fake_mineru(calls, models_ok=False),
                              which=lambda _: "/bin/mineru", mineru_home=home)
    assert any("models download" in t for t in todo)                           # 目录里只有旧版本的模型：不算齐
    _, todo = setup_env.setup(tmp_path / "data", log=lambda m: None, run=fake_mineru(calls, version="4.99.1"),
                              which=lambda _: "/bin/mineru", mineru_home=home)
    assert any("--force" in t and setup_env.MINERU_VERSION in t for t in todo)   # 版本不是已验证的：提示换回


def test_model_check_runs_the_kit_next_to_mineru(tmp_path):
    calls = []
    (tmp_path / "old").mkdir()
    run = lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", "")
    assert setup_env.models_ready("mineru", tmp_path, run)
    assert setup_env.models_ready(str(Path("/opt/bin/mineru.exe")), tmp_path, run)
    assert calls[0][0] == "mineru-kit" and Path(calls[1][0]) == Path("/opt/bin/mineru-kit.exe")

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    assert setup_env.models_ready("mineru", tmp_path, missing)                 # 没有 mineru-kit：退回看目录
    assert not setup_env.models_ready("mineru", tmp_path / "none", missing)


def test_install_scripts_take_the_mineru_version_from_the_release_lockfile():
    """脚本比 Release 新（MinerU 已升级、doctrans 还没发版）时，脚本里写的版本和清单锁的不一样，约束会互相矛盾装不上。"""
    script = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    pattern = re.search(r"sed -n '(s/\^mineru==.*?/p)'", script).group(1)
    lock = (ROOT / "requirements-mineru.txt").read_text(encoding="utf-8")
    assert re.findall(r"^mineru==([0-9.]*)", lock, re.M) == [setup_env.MINERU_VERSION]
    assert pattern == r"s/^mineru==\([0-9.]*\).*/\1/p"
    assert "'^mineru==([0-9.]+)'" in (ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")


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


@pytest.mark.skipif(os.name == "nt", reason="Windows 的家目录靠 ACL，不处理")
def test_setup_makes_the_workspace_and_mineru_home_private(tmp_path, monkeypatch):
    """工作区和 ~/.mineru 是 755 时，同一台机器上的其他账户能读到书稿、译文和 MinerU 的文档副本：改成 700。"""
    data, mineru_home = tmp_path / "data", tmp_path / ".mineru"
    for d in (data, mineru_home / "blobs"):
        d.mkdir(parents=True)
    os.chmod(data, 0o755)
    os.chmod(mineru_home, 0o775)
    monkeypatch.setattr(parse, "_run", fake_mineru([]))
    monkeypatch.setattr(parse, "check_listen", lambda: True)
    lines = []
    setup_env.setup(data, log=lines.append, run=fake_mineru([]), which=lambda _: "/bin/mineru",
                    mineru_home=mineru_home)
    assert stat.S_IMODE(data.stat().st_mode) == 0o700 and stat.S_IMODE(mineru_home.stat().st_mode) == 0o700
    assert sum("改成 700" in m for m in lines) == 2
    lines.clear()
    setup_env.setup(data, log=lines.append, run=fake_mineru([]), which=lambda _: "/bin/mineru",
                    mineru_home=mineru_home)
    assert not any("改成 700" in m for m in lines)                     # 已经是 700：不再提


@pytest.mark.skipif(os.name == "nt", reason="Windows 的家目录靠 ACL，不处理")
def test_doctor_points_out_a_workspace_others_can_read(tmp_path, monkeypatch):
    from doctrans import cli, config, perms
    monkeypatch.setenv("DOCTRANS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(perms.Path, "home", lambda: tmp_path / "home")
    (tmp_path / "data").mkdir()
    os.chmod(tmp_path / "data", 0o750)
    monkeypatch.setattr("doctrans.parse.check_local_only", lambda mineru: True)
    monkeypatch.setattr("doctrans.llm.list_models", lambda *a, **kw: ("u", ["qwen4:latest"]))
    _, lines = cli.env_check(config.Config(input=tmp_path, output=tmp_path))
    assert any(line.startswith("权限") and "750" in line and "dt setup" in line for line in lines)
