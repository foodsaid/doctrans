"""漏洞检查的豁免：只认写明的编号和包，有了修复版本就失效。"""
import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("audit_deps", Path(__file__).resolve().parent.parent / "scripts" / "audit_deps.py")
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def judge(monkeypatch, name="Pillow", vid="GHSA-x", aliases=("CVE-1",), fixed=()):
    monkeypatch.setattr(audit, "EXEMPT", {"CVE-1": ("pillow", "用不到")})
    vuln = {"id": vid, "aliases": list(aliases), "fix_versions": list(fixed)}
    bad, exempt = audit.judge({"dependencies": [{"name": "ok", "version": "1", "vulns": []}, {"name": "skipped", "skip_reason": "x"},
                                                {"name": name, "version": "13.0.0", "vulns": [vuln]}]})
    return len(bad), len(exempt)


def test_exemption_holds_only_until_a_fix_is_released(monkeypatch):
    assert judge(monkeypatch) == (0, 1)                                    # 编号写在别名里也认
    assert judge(monkeypatch, vid="CVE-1", aliases=()) == (0, 1)
    assert judge(monkeypatch, fixed=["13.0.1"]) == (1, 0)                  # 有修复版本：豁免失效


def test_other_vulnerabilities_and_packages_still_fail(monkeypatch):
    assert judge(monkeypatch, aliases=("CVE-2",)) == (1, 0)
    assert judge(monkeypatch, name="other") == (1, 0)
