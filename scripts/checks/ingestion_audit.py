# -*- coding: utf-8 -*-
"""P0-1 常驻未接入率抽检。

无搜索 API，因此把职责拆成两半：
  * 脚本：从「无相似推荐」的基准中按具体问题类型分层抽样，维护待检索清单
    assets/ingestion_probe.jsonl（status: pending / gap / none / fixed / excluded / threshold），
    计算真实缺口率并做门槛判定；--selftest 做可证伪的扰动验收。
    gap = 检索到同类却完全没接入；threshold = 检索到同类但被宁缺毋滥门槛挡住
    （口径性缺口，单独统计并提示 review，不混进数据缺口率）；excluded = 基准已按剔除口径下线。
  * Agent 侧：对 pending 条目做定向外部检索，把结果写回 status 与 evidence。

用法（工作区根目录）：
    python social-news-radar/scripts/checks/ingestion_audit.py
    python social-news-radar/scripts/checks/ingestion_audit.py --json
    python social-news-radar/scripts/checks/ingestion_audit.py --selftest
"""
import argparse
import copy
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
import build_unified_dashboard as b  # noqa: E402

PAGE = ROOT / "民生热榜观察台.html"
PROBE = SCRIPTS.parent / "assets" / "ingestion_probe.jsonl"
TREND = ROOT / "hot_list_tracking" / "ingestion_trend.jsonl"
SAMPLE = 10
SEED = 20261228
GATE = 0.10


def payload():
    html = PAGE.read_text(encoding="utf-8")
    return json.loads(re.search(r'<script id="payload" type="application/json">(.*?)</script>', html, re.S)[1])


def no_recommendation(d, x, key):
    return not (d["similar"].get(key) or d["external_similar"].get(key) or d["external_low_similar"].get(key))


def build_probe(d):
    """分层抽样：每个具体问题类型最多 1 条，补到 SAMPLE 条。"""
    N = d["news"]
    by_stratum = {}
    for j, x in enumerate(N):
        if not no_recommendation(d, x, str(j)):
            continue
        ps = sorted(b.problem_set(x))
        by_stratum.setdefault(ps[0] if ps else "(无类型)", []).append(j)
    keys = sorted(by_stratum)
    picked, seen = [], set()
    for k in keys:
        cand = by_stratum[k]
        random.Random(SEED + len(picked)).shuffle(cand)
        if cand and cand[0] not in seen:
            picked.append((k, cand[0]))
            seen.add(cand[0])
    if len(picked) < SAMPLE:
        pool = [j for k in keys for j in by_stratum[k] if j not in seen]
        random.Random(SEED).shuffle(pool)
        picked += [("(补充)", j) for j in pool[:SAMPLE - len(picked)]]
    return [{"id": "probe-%03d" % (i + 1), "base_url": N[j]["url"],
             "base_title": N[j]["title"], "stratum": k,
             "status": "pending", "evidence": [], "note": ""}
            for i, (k, j) in enumerate(picked[:SAMPLE])]


def load_probe(d):
    if PROBE.exists():
        rows = [json.loads(l) for l in PROBE.read_text(encoding="utf-8").splitlines() if l.strip()]
    else:
        rows = []
    known = {r["base_url"] for r in rows}
    fresh = [r for r in build_probe(d) if r["base_url"] not in known]
    rows += fresh
    PROBE.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                     encoding="utf-8", newline="\n")
    return rows


def metrics(rows, d):
    N = d["news"]
    by_url = {x["url"]: j for j, x in enumerate(N)}
    probed, gaps, fixed, threshold = 0, 0, 0, 0
    for r in rows:
        j = by_url.get(r["base_url"])
        now_has = j is not None and not no_recommendation(d, N[j], str(j))
        if r["status"] == "fixed" or (r["status"] == "gap" and now_has) or (r["status"] == "threshold" and now_has):
            fixed += 1
        if r["status"] == "pending":
            continue
        probed += 1
        if r["status"] == "gap" and not now_has:
            gaps += 1
        if r["status"] == "threshold" and not now_has:
            threshold += 1
    return {"sample": len(rows), "probed": probed, "pending": sum(1 for r in rows if r["status"] == "pending"),
            "gaps": gaps, "fixed": fixed, "threshold": threshold,
            "gap_rate": round(gaps / probed, 3) if probed else None,
            "threshold_rate": round(threshold / probed, 3) if probed else None,
            "gate": "ok" if probed and gaps / probed <= GATE else ("insufficient" if not probed else "block"),
            "threshold_gate": "review" if threshold else "ok"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    d = payload()
    rows = load_probe(d)
    m = metrics(rows, d)
    ok = True
    detail = []
    if a.selftest:
        # 扰动 1：全部标成 gap 且未接入 → 门槛必须报警
        bad = copy.deepcopy(rows)
        for r in bad:
            r["status"] = "gap"
        d2 = copy.deepcopy(d)
        for key in ("similar", "external_similar", "external_low_similar"):
            for r in bad:
                j = next((q for q, x in enumerate(d2["news"]) if x["url"] == r["base_url"]), None)
                if j is not None:
                    d2[key][str(j)] = []
        mb = metrics(bad, d2)
        ok &= mb["gate"] == "block" and mb["gap_rate"] == 1.0
        detail.append("扰动：全 gap → {}".format(mb["gate"]))
        # 扰动 2：全部标成 none → 门槛 ok
        none_rows = copy.deepcopy(rows)
        for r in none_rows:
            r["status"] = "none"
        mn = metrics(none_rows, d)
        ok &= mn["gate"] == "ok"
        detail.append("扰动：全 none → {}".format(mn["gate"]))
        # 扰动 3：全部标成 threshold → 必须被单独统计并提示 review，不能静默消失
        th_rows = copy.deepcopy(rows)
        for r in th_rows:
            r["status"] = "threshold"
        mt = metrics(th_rows, d)
        # 已获得推荐的条目会被记为 fixed，不计入仍存在的口径性缺口
        ok &= (mt["threshold"] == mt["probed"] - mt["fixed"] and mt["threshold"] > 0
               and mt["threshold_gate"] == "review" and mt["gaps"] == 0)
        detail.append("扰动：全 threshold → {} / 计数 {}".format(mt["threshold_gate"], mt["threshold"]))
    report = {"ok": ok, "metrics": m, "strata": dict(Counter(r["stratum"] for r in rows)),
              "selftest": detail, "probe_path": str(PROBE)}
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("未接入率抽检 | 样本 {} | 已复核 {} | 待检索 {} | 缺口 {} | 口径性缺口 {} | 已修 {} | gap_rate {} | 门槛 {} / {}".format(
            m["sample"], m["probed"], m["pending"], m["gaps"], m["threshold"], m["fixed"],
            m["gap_rate"], m["gate"], m["threshold_gate"]))
        for x in detail:
            print("  " + x)
        print("验收：{}".format("通过" if ok else "失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
