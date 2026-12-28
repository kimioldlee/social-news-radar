# -*- coding: utf-8 -*-
"""常驻回归：一次跑完编译、黄金集、DOM 桩与 diff 检查。

用法（工作区根目录）：
    python social-news-radar/scripts/run_checks.py
    python social-news-radar/scripts/run_checks.py --json

退出码：任一检查失败返回 1；全部通过返回 0。报告可写 JSON 存档做趋势对比。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
PAGE = ROOT / "民生热榜观察台.html"


def run(cmd, name):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=180)
    return {
        "name": name, "ok": r.returncode == 0,
        "exit": r.returncode,
        "stdout": (r.stdout or "").strip()[-1200:],
        "stderr": (r.stderr or "").strip()[-600:],
    }


def main():
    ap = argparse.ArgumentParser(description="常驻回归检查")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    checks = []
    checks.append(run([sys.executable, "-m", "py_compile",
                       str(HERE / "collect_news.py"), str(HERE / "build_unified_dashboard.py"),
                       str(HERE / "track_hot_lists.py"), str(HERE / "validate_similar.py")], "py_compile"))
    checks.append(run([sys.executable, str(HERE / "validate_similar.py"), "--strict", "--json",
                       "--page", str(PAGE)], "golden_strict"))
    checks.append(run(["node", str(HERE / "checks" / "dom_smoke.js"), str(PAGE)], "dom_smoke"))
    checks.append(run(["git", "-C", str(ROOT / "social-news-radar"), "diff", "--check"], "diff_check"))
    checks.append(run([sys.executable, str(HERE / "checks" / "mutation_audit.py")], "mutation_audit"))
    checks.append(run([sys.executable, str(HERE / "checks" / "audit_suite.py")], "audit_suite"))
    checks.append(run([sys.executable, str(HERE / "checks" / "ingestion_audit.py"), "--selftest"], "ingestion_audit"))
    checks.append(run([sys.executable, str(HERE / "checks" / "search_recall_audit.py"), "--selftest"], "search_recall_audit"))
    checks.append(run([sys.executable, str(HERE / "checks" / "exclusion_audit.py"), "--selftest"], "exclusion_audit"))
    report = {"passed": all(c["ok"] for c in checks), "checks": checks,
              "page": str(PAGE)}
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for c in checks:
            print("  {} {}".format("PASS" if c["ok"] else "FAIL", c["name"]))
            if not c["ok"]:
                print("     ", (c["stderr"] or c["stdout"])[:400])
        print("常驻回归：{}".format("全部通过" if report["passed"] else "存在失败"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
