# -*- coding: utf-8 -*-
"""P0-2 搜索式召回常驻验收：清单合规 → 统一准入 → 落地率 → 幂等 → 同题防重。

与「实现一致性」检查不同，本脚本直接复跑生产函数 ingest_search_targets()，
因此能发现「清单被绕过准入库」「清单写了却没落到页面」「同题佐证被当成新闻」。
--selftest 注入三类可证伪扰动，任一扰动未被捕获即判失败。

用法（工作区根目录）：
    python social-news-radar/scripts/checks/search_recall_audit.py
    python social-news-radar/scripts/checks/search_recall_audit.py --json
    python social-news-radar/scripts/checks/search_recall_audit.py --selftest
"""
import argparse
import copy
import json
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
import collect_news as c  # noqa: E402

PAGE = ROOT / "民生热榜观察台.html"
DATA = ROOT / "news_data.json"
TARGETS = SCRIPTS.parent / "assets" / "search_targets.jsonl"

REQUIRED = {
    "target": ("url", "title", "date", "media", "column", "tags_raw", "query", "verified_on"),
    "evidence": ("url", "title", "date", "query", "verified_on"),
}


def norm(s):
    return "".join(str(s).split())


def payload():
    html = PAGE.read_text(encoding="utf-8")
    return json.loads(re.search(r'<script id="payload" type="application/json">(.*?)</script>', html, re.S)[1])


def structure_errors(rows):
    errs, seen = [], set()
    for i, r in enumerate(rows):
        tag = "rows[{}]".format(i)
        role = r.get("role")
        if role not in REQUIRED:
            errs.append("{} role 非法: {}".format(tag, role))
            continue
        for k in REQUIRED[role]:
            if not r.get(k):
                errs.append("{} 缺字段 {}".format(tag, k))
        u = r.get("url", "")
        if not u.startswith(("http://", "https://")):
            errs.append("{} URL 非法".format(tag))
        if u in seen:
            errs.append("{} URL 重复: {}".format(tag, u))
        seen.add(u)
        for k in ("date", "verified_on"):
            try:
                datetime.strptime(r.get(k, ""), "%Y-%m-%d")
            except ValueError:
                errs.append("{} {} 日期非法".format(tag, k))
        if role == "target" and not isinstance(r.get("tags_raw"), list):
            errs.append("{} tags_raw 必须是数组".format(tag))
    return errs


def evaluate(rows, d, data):
    targets = [r for r in rows if r.get("role") == "target"]
    evidence = [r for r in rows if r.get("role") == "evidence"]
    checks = []

    errs = structure_errors(rows)
    checks.append({"name": "schema", "ok": not errs, "detail": errs[:5]})

    # 复跑生产函数：清单绝不能绕过 is_social_focus / is_allowed_media
    c.KEYWORDS = data.get("keywords", {})
    c.FOCUS_ENABLED = True
    orig = c.load_search_targets
    try:
        c.load_search_targets = lambda: targets
        fake = {"crawled": [], "media_policy": data.get("media_policy", {})}
        added, rejected = c.ingest_search_targets(fake)
    finally:
        c.load_search_targets = orig
    checks.append({"name": "admission", "ok": added == len(targets) and not rejected and bool(targets),
                   "detail": {"added": added, "rejected": [w for _, w in rejected]}})

    N = d.get("news", [])
    urls = {x.get("url", "") for x in N}
    titles = {norm(x.get("title", "")) for x in N}
    landed = [t for t in targets if t["url"] in urls or norm(t["title"]) in titles]
    rate = round(len(landed) / len(targets), 3) if targets else 0
    checks.append({"name": "landing", "ok": len(landed) == len(targets) and bool(targets),
                   "detail": {"landed": len(landed), "targets": len(targets),
                              "missing": [t["url"] for t in targets if t["url"] not in urls
                                          and norm(t["title"]) not in titles]}})

    recalled = [x for x in data.get("crawled", []) if x.get("source") == "定向检索"]
    checks.append({"name": "idempotent", "ok": len(recalled) == len(targets)
                   and {x["url"] for x in recalled} == {t["url"] for t in targets},
                   "detail": {"recalled": len(recalled), "targets": len(targets)}})

    db_urls = {x.get("url", "") for x in data.get("curated", []) + data.get("crawled", [])}
    leaked = [e["url"] for e in evidence if e["url"] in db_urls]
    checks.append({"name": "no_evidence_leak", "ok": not leaked, "detail": leaked})

    return {"ok": all(x["ok"] for x in checks), "checks": checks,
            "targets": len(targets), "evidence": len(evidence),
            "landed": len(landed), "landing_rate": rate,
            "gate": "ok" if all(x["ok"] for x in checks) else "block"}


def selftest(rows, d, data):
    """三类扰动必须分别被结构/准入/落地/防重检查捕获。"""
    detail = []
    ok = True
    # 扰动 A：页面删掉全部召回稿 → landing 必须报警
    d2 = copy.deepcopy(d)
    tu = {r["url"] for r in rows if r.get("role") == "target"}
    d2["news"] = [x for x in d2["news"] if x.get("url", "") not in tu]
    ra = evaluate(rows, d2, data)
    hit_a = any(x["name"] == "landing" and not x["ok"] for x in ra["checks"])
    ok &= (not ra["ok"] and hit_a and ra["gate"] == "block")
    detail.append("扰动A 页面删稿 → {} / landing {}".format(ra["gate"], "捕获" if hit_a else "漏过"))
    # 扰动 B：注入一条不合格 target（娱乐宣传稿）→ admission 必须拒绝
    bad = {"role": "target", "url": "https://example.invalid/promo",
           "title": "某明星新专辑正式发布 粉丝点赞暖心应援活动", "date": "2026-12-28",
           "media": "示例网", "column": "娱乐", "tags_raw": ["新专辑"],
           "query": "selftest", "verified_on": "2026-12-28"}
    rb = evaluate(rows + [bad], d, data)
    hit_b = any(x["name"] == "admission" and not x["ok"] for x in rb["checks"])
    ok &= (not rb["ok"] and hit_b)
    detail.append("扰动B 注入宣传稿 → admission {}".format("捕获" if hit_b else "漏过"))
    # 扰动 C：同题佐证被当成独立新闻入库 → no_evidence_leak 必须报警
    data3 = copy.deepcopy(data)
    ev = next((r for r in rows if r.get("role") == "evidence"), None)
    if ev:
        data3["crawled"].append({"url": ev["url"], "title": ev["title"], "date": ev["date"],
                                 "media": "示例网", "source": "selftest"})
        rc = evaluate(rows, d, data3)
        hit_c = any(x["name"] == "no_evidence_leak" and not x["ok"] for x in rc["checks"])
        ok &= (not rc["ok"] and hit_c)
        detail.append("扰动C 佐证混入新闻库 → no_evidence_leak {}".format("捕获" if hit_c else "漏过"))
    return ok, detail


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    rows = [json.loads(l) for l in TARGETS.read_text(encoding="utf-8").splitlines() if l.strip()]
    d = payload()
    data = json.loads(DATA.read_text(encoding="utf-8"))
    rep = evaluate(rows, d, data)
    ok = rep["ok"]
    detail = []
    if a.selftest:
        st_ok, detail = selftest(rows, d, data)
        ok &= st_ok
    rep.update({"ok": ok, "selftest": detail, "targets_path": str(TARGETS)})
    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print("搜索式召回验收 | 目标 {} | 佐证 {} | 落地 {}（{:.0%}）| 门槛 {}".format(
            rep["targets"], rep["evidence"], rep["landed"], rep["landing_rate"], rep["gate"]))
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
