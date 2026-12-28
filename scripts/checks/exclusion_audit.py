# -*- coding: utf-8 -*-
"""P0-3 剔除口径常驻验收：负面案例必须被剔除，正面案例不能被误伤。

负例来自 assets/exclusion_cases.jsonl（抽检 / 截图复盘沉淀的真实漏网稿），
脚本复跑 collect_news 的准入函数，检查三类新增规则（统计发布 / 营销 / 截断碎片）
确实生效且没有扩散到正常民生稿；--selftest 用合成变体检验规则的结构泛化能力。

用法（工作区根目录）：
    python social-news-radar/scripts/checks/exclusion_audit.py
    python social-news-radar/scripts/checks/exclusion_audit.py --json
    python social-news-radar/scripts/checks/exclusion_audit.py --selftest
"""
import argparse
import copy
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
import collect_news as c  # noqa: E402

PAGE = ROOT / "民生热榜观察台.html"
DATA = ROOT / "news_data.json"
CASES = SCRIPTS.parent / "assets" / "exclusion_cases.jsonl"
TARGETS = SCRIPTS.parent / "assets" / "search_targets.jsonl"

# 不该被误伤的正常稿：定向检索召回的 3 条 + 抽检中确认应保留的 2 条
KEEP_TITLES = (
    "“清退8万辆网约车”？上海市交通委最新回应",
    "四川一医院给护士发10万元年终奖，卫健委回应：不违规",
)
# 合成变体：验证规则是结构判定，不是把 8 条标题硬编码进词表
GENERALIZATION = (
    ({"title": "前3季度医保基金收入同比增长4.2%", "form": "政策服务"}, "stats"),
    ({"title": "双十一福利来袭：多地景区免票迎客", "form": "栏目更新"}, "promo"),
    ({"title": "某地通报违规排污查处进展...", "form": "栏目更新"}, "truncated"),
)


def norm(s):
    return "".join(str(s).split())


def payload():
    html = PAGE.read_text(encoding="utf-8")
    return json.loads(re.search(r'<script id="payload" type="application/json">(.*?)</script>', html, re.S)[1])


def enrich(case):
    """清单只写标题与规则，形态交给生产函数归类，避免验收用手工标注自证。"""
    x = dict(case)
    x.setdefault("form", c.classify_form(x.get("title", "")))
    return x


def rule_hit(x, rule):
    t = x.get("title", "")
    if rule == "stats":
        return c.is_stats_release(x)
    if rule == "promo":
        return x.get("form") == "栏目更新" and any(k in t for k in c.FOCUS_FLUFF)
    if rule == "truncated":
        return t.rstrip().endswith(("...", "…", "，...")) and len(t) < 60
    return False


def evaluate(cases, d, keep, c_keywords):
    c.KEYWORDS = c_keywords
    c.FOCUS_ENABLED = True
    items = [enrich(x) for x in cases]
    titles = {norm(x.get("title", "")) for x in d.get("news", [])}
    checks = []
    bad = [x["title"] for x in items if not rule_hit(x, x["rule"]) or c.is_social_focus(x)]
    checks.append({"name": "rules", "ok": not bad, "detail": bad})
    leaked = [x["title"] for x in items if norm(x["title"]) in titles]
    checks.append({"name": "landing", "ok": not leaked, "detail": leaked})
    killed = [t for t in keep if not c.is_social_focus({"title": t, "form": c.classify_form(t)})]
    checks.append({"name": "no_overkill", "ok": not killed, "detail": killed})
    return {"ok": all(x["ok"] for x in checks), "checks": checks,
            "cases": len(cases), "keep": len(keep),
            "gate": "ok" if all(x["ok"] for x in checks) else "block"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    cases = [json.loads(l) for l in CASES.read_text(encoding="utf-8").splitlines() if l.strip()]
    targets = [json.loads(l) for l in TARGETS.read_text(encoding="utf-8").splitlines() if l.strip()]
    keep = list(KEEP_TITLES) + [t["title"] for t in targets if t.get("role") == "target"]
    data = json.loads(DATA.read_text(encoding="utf-8"))
    d = payload()
    rep = evaluate(cases, d, keep, data.get("keywords", {}))
    ok, detail = rep["ok"], []
    if a.selftest:
        # 扰动 A：把一条负例塞进页面 → landing 必须报警
        d2 = copy.deepcopy(d)
        d2["news"].append({"title": cases[0]["title"], "url": "https://example.invalid/leak",
                           "date": "2026-12-28", "media": "示例网"})
        ra = evaluate(cases, d2, keep, data.get("keywords", {}))
        hit_a = any(x["name"] == "landing" and not x["ok"] for x in ra["checks"])
        ok &= (not ra["ok"] and hit_a)
        detail.append("扰动A 负例混入页面 → landing {}".format("捕获" if hit_a else "漏过"))
        # 扰动 B：合成变体必须被同一规则捕获（结构泛化，不是背标题）
        gen_cases = [{"title": x["title"], "rule": rule} for x, rule in GENERALIZATION]
        rb = evaluate(gen_cases, d, keep, data.get("keywords", {}))
        ok &= rb["ok"]
        detail.append("扰动B 3 条合成变体 → {}".format("全捕获" if rb["ok"] else "有漏过 {}".format(rb["checks"][0]["detail"])))
    rep.update({"ok": ok, "selftest": detail, "cases_path": str(CASES)})
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print("剔除口径验收 | 负例 {} | 保留正例 {} | 门槛 {}".format(rep["cases"], rep["keep"], rep["gate"]))
        for x in rep["checks"]:
            print("  {} {}".format("PASS" if x["ok"] else "FAIL", x["name"]))
            if not x["ok"]:
                print("      ", str(x["detail"])[:300])
        for x in detail:
            print("  " + x)
        print("验收：{}".format("通过" if ok else "失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
