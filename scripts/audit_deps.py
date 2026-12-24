"""用 pip-audit 查锁定清单里的已知漏洞：python scripts/audit_deps.py requirements.txt [pip-audit 的其他参数]

有漏洞就失败，下面写明理由的除外。豁免只在还没有修复版本时有效：漏洞库登记了修复版本就重新失败，提醒升级并删掉豁免。"""
import json
import subprocess
import sys

PIP_AUDIT = "pip-audit@2.10.1"
EXEMPT = {  # 漏洞编号: (包名, 不受影响的理由)
    "CVE-2026-137940": ("pillow", "只影响 ImageMath 的整数除法和取模，doctrans、MinerU 和它们的依赖都不调用"),
}


def judge(report):
    """返回 (要处理的漏洞, 豁免的漏洞)，每条是一行说明。"""
    bad, exempt = [], []
    for dep in report["dependencies"]:
        for vuln in dep.get("vulns", []):
            ids = {vuln["id"], *vuln.get("aliases", [])}
            line = f"{dep['name']} {dep['version']}  {' / '.join(sorted(ids))}"
            package, reason = next((EXEMPT[i] for i in sorted(ids) if i in EXEMPT), (None, ""))
            fixed = "、".join(vuln.get("fix_versions") or [])
            if package != dep["name"].lower():
                bad.append(f"{line}  修复版本：{fixed or '还没有'}")
            elif fixed:
                bad.append(f"{line}  已有修复版本 {fixed}：升级，并删掉 scripts/audit_deps.py 里的豁免")
            else:
                exempt.append(f"{line}  还没有修复版本，豁免：{reason}")
    return bad, exempt


def main(args):
    out = subprocess.run(["uvx", PIP_AUDIT, "-f", "json", "-r", *args], stdout=subprocess.PIPE, text=True)
    try:
        report = json.loads(out.stdout)
    except ValueError:  # 没查成（网络、清单格式）也算失败，不能当成没有漏洞
        sys.exit(f"pip-audit 没有给出结果（退出码 {out.returncode}）")
    if not report.get("dependencies"):
        sys.exit("pip-audit 没有查到任何包")
    bad, exempt = judge(report)
    print("\n".join([f"查了 {len(report['dependencies'])} 个包，{len(bad)} 个漏洞要处理", *bad, *exempt]))
    sys.exit(bool(bad))


if __name__ == "__main__":
    main(sys.argv[1:])
