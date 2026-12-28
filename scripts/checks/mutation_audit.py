# -*- coding: utf-8 -*-
"""方案扰动审计：故意破坏三类关键性质，检查验收体系能否捕获。

用法（工作区根目录）：
    python social-news-radar/scripts/checks/mutation_audit.py --json

扰动：
  A 清空一条 has_similar 标注的全部推荐 → 应被「未接入」检查抓到
  B 把一个 reject_pair 禁用配对塞回推荐 → 应被误配负例抓到
  C 注入 30 条伪独立信号泛凑 → 应被严格精度门槛抓到

退出码：三类都被捕获返回 0，任一漏检返回 1。
"""
import argparse
import copy
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent.parent
PAGE = ROOT / "民生热榜观察台.html"
VALIDATOR = SCRIPTS / "validate_similar.py"
GOLDEN = SCRIPTS.parent / "assets" / "similar_golden.jsonl"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    html = PAGE.read_text(encoding="utf-8")
    m = re.search(r'(<script id="payload" type="application/json">)(.*?)(</script>)', html, re.S)
    base = json.loads(m.group(2))
    N, E = base["news"], base["external"]
    gold = [json.loads(l) for l in GOLDEN.read_text(encoding="utf-8").splitlines() if l.strip()]

    def mutate(name, fn):
        d = copy.deepcopy(base)
        fn(d)
        blob = json.dumps(d, ensure_ascii=False).replace("<", "\\u003c")
        f = Path(tempfile.gettempdir()) / ("audit_" + name + ".html")
        f.write_text(html[:m.start(2)] + blob + html[m.end(2):], encoding="utf-8")
        r = subprocess.run([sys.executable, str(VALIDATOR), "--page", str(f), "--strict", "--json"],
                           capture_output=True, text=True, timeout=90)
        try:
            rep = json.loads(r.stdout)
        except ValueError:
            rep = {"failed": -1, "results": [], "precision_gate": "error"}
        fails = [x["id"] for x in rep.get("results", []) if x.get("status") == "FAIL"]
        return {"name": name, "exit": r.returncode, "failed": rep.get("failed"),
                "gate": rep.get("precision_gate"), "fails": fails,
                "caught": r.returncode == 1 and len(fails) > 0}

    def a_clear(d):
        g = next(x for x in gold if x["id"] == "gs-017")
        k = str(next(j for j, x in enumerate(N) if x["url"] == g["base_url"]))
        for key in ("similar", "external_similar", "external_low_similar"):
            d[key][k] = []

    def b_inject(d):
        g = next(x for x in gold if x["expected"] == "reject_pair" and x.get("reject_urls"))
        j = next((q for q, x in enumerate(N) if x["url"] in g["reject_urls"]), None)
        i = next(q for q, x in enumerate(N) if x["url"] == g["base_url"])
        if j is not None:
            d["similar"].setdefault(str(i), []).append(
                {"i": j, "s": 0.7, "p": ["金融债务"], "t": [], "g": [], "c": [], "sig": 1})

    def c_flood(d):
        fake = {"s": 0.39, "p": ["诈骗黑产"], "g": ["诈骗黑产"], "t": ["灰色产业链"], "c": ["诈骗"], "sig": 4}
        for z in range(30):
            d["similar"].setdefault(str(z % 10), []).append(dict(fake, i=(z + 100) % len(N)))

    out = [mutate("A_clear_recommendations", a_clear),
           mutate("B_inject_rejected_pair", b_inject),
           mutate("C_flood_pseudo_signals", c_flood)]
    report = {"passed": all(x["caught"] for x in out), "mutations": out}
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for x in out:
            print("  {} {} | fails={} gate={}".format("CAUGHT" if x["caught"] else "MISSED",
                                                      x["name"], x["fails"], x["gate"]))
        print("扰动审计：{}".format("三类异常均被捕获" if report["passed"] else "存在漏检"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
