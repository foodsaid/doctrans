"""macOS 上 Homebrew 的库路径：只在导入期间生效。"""
import os

from doctrans import pango


def test_homebrew_libraries_only_during_import_on_macos(tmp_path, monkeypatch):
    (tmp_path / "lib").mkdir()
    monkeypatch.setenv("HOMEBREW_PREFIX", str(tmp_path))
    monkeypatch.delenv(pango.VARIABLE, raising=False)
    with pango.homebrew_libraries("linux"):
        assert pango.VARIABLE not in os.environ
    with pango.homebrew_libraries("darwin"):
        assert os.environ[pango.VARIABLE].split(":")[0] == str(tmp_path / "lib")
    assert pango.VARIABLE not in os.environ
    monkeypatch.setenv(pango.VARIABLE, "/own")
    with pango.homebrew_libraries("darwin"):
        assert os.environ[pango.VARIABLE].startswith(f"/own:{tmp_path / 'lib'}")
    assert os.environ[pango.VARIABLE] == "/own"
