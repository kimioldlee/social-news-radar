# -*- coding: utf-8 -*-
"""相似新闻「结论正确性」常驻校验。

与既有验收（语法 / Node 渲染 / 指标一致性）互补：本脚本用人工标注的黄金集，
检查「显示无推荐」是否真的没有同类报道，而不是只验证代码按设计运行。

用法（工作区根目录）：
    python social-news-radar/scripts/validate_similar.py
    python social-news-radar/scripts/validate_similar.py --json
    python social-news-radar/scripts/validate_similar.py --page <html> --golden <jsonl>

黄金集每行：
    {"id","base_title","base_url","expected","evidence":[...],"note","verified_on"}
expected：
    has_similar     应有「不同事件、同属性」的相似推荐（库内 / 库外主 / 低置信任一）
    no_similar      应确实没有合格推荐
    same_event_only 应只有同题报道折叠区，不应出现相似推荐
    unverified      未做外部检索，不计入分母

退出码：存在 FAIL 时返回 1（便于 CI / 定时任务报警），全部通过返回 0。
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_payload(page):
    s = Path(page).read_text(encoding="utf-8")
    m = re.search(r'<script id="payload" type="application/json">(.*?)</script>', s, re.S)
    if not m:
        raise SystemExit("未找到 payload: " + str(page))
    return json.loads(m.group(1))


def shown_urls(d, i):
    """该基准实际展示的全部推荐 URL（库内 + 库外主 + 低置信）。"""
    k, N, E = str(i), d.get("news", []), d.get("external", [])
    out = set()
    for r in d.get("similar", {}).get(k, []) or []:
        if r["i"] < len(N): out.add(N[r["i"]].get("url", ""))
    for key in ("external_similar", "external_low_similar"):
        for r in d.get(key, {}).get(k, []) or []:
            j = r["i"] - len(N)
            if 0 <= j < len(E): out.add(E[j].get("url", ""))
    return {u for u in out if u}


def shown_titles(d, i, include_folded=True):
    """展示的推荐/同题折叠标题（用于 URL 不同但同一稿件的证据匹配）。"""
    k, N, E = str(i), d.get("news", []), d.get("external", [])
    out = []
    for r in d.get("similar", {}).get(k, []) or []:
        if r["i"] < len(N): out.append(N[r["i"]].get("title", ""))
    for key in ("external_similar", "external_low_similar"):
        for r in d.get(key, {}).get(k, []) or []:
            j = r["i"] - len(N)
            if 0 <= j < len(E): out.append(E[j].get("title", ""))
    if include_folded:
        out += [e.get("title", "") for e in d.get("same_event_reports", {}).get(k, []) or []]
    return {"".join(str(t).split()) for t in out if t}


def state_of(d, i):
    k = str(i)
    return {
        "internal": len(d.get("similar", {}).get(k, [])),
        "external": len(d.get("external_similar", {}).get(k, [])),
        "low": len(d.get("external_low_similar", {}).get(k, [])),
        "same_event": len(d.get("same_event_reports", {}).get(k, [])),
    }


def check(d, golden):
    N = d.get("news", [])
    by_url = {x.get("url", ""): i for i, x in enumerate(N)}
    by_title = {"".join(str(x.get("title", "")).split()): i for i, x in enumerate(N)}
    results = []
    for g in golden:
        i = by_url.get(g.get("base_url", ""))
        if i is None:
            i = by_title.get("".join(str(g.get("base_title", "")).split()))
        if i is None:
            results.append({"id": g.get("id"), "expected": g.get("expected"),
                            "status": "SKIP", "reason": "基准不在当前新闻库（可能已被时间窗清理）",
                            "state": {}, "base": g.get("base_title", "")[:48]})
            continue
        st = state_of(d, i)
        has_any = st["internal"] + st["external"] + st["low"] > 0
        exp = g.get("expected")
        if exp == "unverified":
            status, reason = "SKIP", "未做外部检索"
        elif exp == "has_similar":
            status = "PASS" if has_any else "FAIL"
            reason = "" if has_any else "未接入：存在同类报道但页面无任何推荐"
        elif exp == "no_similar":
            status = "PASS" if not has_any else "FAIL"
            reason = "" if not has_any else "误放：标注为真无同类却出现推荐"
        elif exp == "consistency":
            k = str(i)
            recs = (d.get("similar", {}).get(k, []) or [])
            for key in ("external_similar", "external_low_similar"):
                recs += d.get(key, {}).get(k, []) or []
            # 分层一致性：该基准应有推荐，且推荐共享至少一个具体问题类型
            ok = bool(recs) and any(r.get("p") for r in recs)
            status = "PASS" if ok else "FAIL"
            reason = "" if ok else "分层一致性失败：该类型基准缺少带问题类型的推荐"
        elif exp == "reject_pair":
            rec_u, rec_t = shown_urls(d, i), shown_titles(d, i, include_folded=False)
            bad = (rec_u & set(g.get("reject_urls") or [])) or (
                rec_t & {"".join(str(t).split()) for t in g.get("reject_titles") or []})
            status = "FAIL" if bad else "PASS"
            reason = "误放：标注为不该出现的配对仍在推荐中" if bad else ""
        elif exp == "same_event_only":
            ok = st["same_event"] > 0 and not has_any
            status = "PASS" if ok else "FAIL"
            reason = "" if ok else ("同题转载也未接入" if st["same_event"] == 0 else "出现了相似推荐")
        else:
            status, reason = "SKIP", "未知 expected"
        ev_urls = {e.get("url", "") for e in g.get("evidence", []) if e.get("url")}
        folded = {e.get("url", "") for e in d.get("same_event_reports", {}).get(str(i), []) or []}
        ev_titles = {"".join(str(e.get("title", "")).split()) for e in g.get("evidence", []) if e.get("title")}
        hit = ((shown_urls(d, i) | folded) & ev_urls) if ev_urls else set()
        # 同一稿件常有多个 URL；标题归一化后再匹配一次，避免 URL 粒度误报
        title_hit = shown_titles(d, i) & ev_titles
        results.append({"id": g.get("id"), "expected": exp, "status": status,
                        "reason": reason, "state": st, "base": g.get("base_title", "")[:48],
                        "evidence": [e.get("title", "")[:40] for e in g.get("evidence", [])[:2]]
                        + [t[:40] for t in g.get("reject_titles", [])[:1]],
                        "evidence_total": len(ev_urls), "evidence_hit": len(hit),
                        "evidence_title_hit": len(title_hit),
                        "evidence_ok": (bool(hit) or bool(title_hit)) if (ev_urls or ev_titles) else None})
    return results


def main():
    ap = argparse.ArgumentParser(description="相似新闻黄金集校验")
    ap.add_argument("--page", default="民生热榜观察台.html")
    ap.add_argument("--golden", default=str(HERE.parent / "assets" / "similar_golden.jsonl"))
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    ap.add_argument("--strict", action="store_true", help="证据未命中也判 FAIL（内容正确性）")
    a = ap.parse_args()
    d = load_payload(a.page)
    golden = [json.loads(l) for l in Path(a.golden).read_text(encoding="utf-8").splitlines() if l.strip()]
    res = check(d, golden)
    judged = [r for r in res if r["status"] in ("PASS", "FAIL")]
    passed = [r for r in judged if r["status"] == "PASS"]
    failed = [r for r in judged if r["status"] == "FAIL"]
    hs = [r for r in judged if r["expected"] == "has_similar"]
    missing = [r for r in hs if r["status"] == "FAIL"]
    ev_cases = [r for r in res if r.get("evidence_total")]
    ev_ok = [r for r in ev_cases if r.get("evidence_ok")]
    # 精度代理指标：只共享 1 个高频问题类型的推荐对占比（需可选依赖 build_unified_dashboard）
    risky_rate = None
    try:
        sys.path.insert(0, str(HERE))
        import build_unified_dashboard as _b
        _probs = [_b.problem_set(x) for x in d.get("news", [])]
        from collections import Counter as _C
        _pdf = _C(p for ps in _probs for p in ps)
        _wide = {p for p, n in _pdf.items() if n > 15}
        _pairs = [r for v in d.get("similar", {}).values() for r in v]
        _pairs += [r for key in ("external_similar", "external_low_similar")
                   for v in d.get(key, {}).values() for r in v]
        _risky = [r for r in _pairs if len(r.get("p", [])) == 1 and r["p"][0] in _wide]
        risky_rate = round(len(_risky) / len(_pairs), 3) if _pairs else None
        _single = [r for r in _pairs if len(r.get("p", [])) == 1]
        report_extra = {"recommendation_pairs": len(_pairs), "risky_pairs": len(_risky),
                        "single_type_rate": round(len(_single) / len(_pairs), 3) if _pairs else None}
    except Exception:
        report_extra = {}
    if a.strict:
        for r in res:
            if r["status"] == "PASS" and r.get("evidence_total") and not r.get("evidence_ok"):
                r["status"] = "FAIL"
                r["reason"] = "证据未命中：展示的推荐与人工核实的同类报道不一致（--strict）"
        judged = [r for r in res if r["status"] in ("PASS", "FAIL")]
        passed = [r for r in judged if r["status"] == "PASS"]
        failed = [r for r in judged if r["status"] == "FAIL"]
    precision_gate = "block" if (risky_rate is not None and risky_rate > 0.02) else "ok"
    if a.strict and precision_gate == "block":
        res.append({"id": "precision-rate", "expected": "gate", "status": "FAIL",
                    "reason": "精度回归：仅共享 1 个高频类型的风险对占比 {} 超过严格门槛 0.02".format(risky_rate),
                    "state": {}, "base": "", "evidence": []})
        judged = [r for r in res if r["status"] in ("PASS", "FAIL")]
        passed = [r for r in judged if r["status"] == "PASS"]
        failed = [r for r in judged if r["status"] == "FAIL"]
    report = {
        "precision_gate": precision_gate, "page": a.page, "golden": a.golden, "golden_total": len(golden),
        "coverage": round(len(golden) / len(d.get("news", [])), 4) if d.get("news") else 0,
        "evidence_cases": len(ev_cases), "evidence_hit": len(ev_ok),
        "evidence_hit_rate": round(len(ev_ok) / len(ev_cases), 3) if ev_cases else 0,
        "risky_rate": risky_rate, **report_extra,
        "judged": len(judged), "passed": len(passed), "failed": len(failed),
        "pass_rate": round(len(passed) / len(judged), 3) if judged else 0,
        "has_similar_total": len(hs), "not_ingested": len(missing),
        "not_ingested_rate": round(len(missing) / len(hs), 3) if hs else 0,
        "results": res,
    }
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("黄金集校验 | 标注 {} 条，判定 {} 条，通过 {} 条，失败 {} 条（通过率 {:.1%}）".format(
            len(golden), len(judged), len(passed), len(failed), report["pass_rate"]))
        print("应有同类 {} 条，其中未接入 {} 条 → 未接入率 {:.1%}".format(
            len(hs), len(missing), report["not_ingested_rate"]))
        print("标注覆盖 {:.1%}｜证据命中 {} / {}（{:.1%}）｜精度代理：高频单类型 {} / 全部单类型 {}｜门槛 {}".format(
            report["coverage"], report["evidence_hit"], report["evidence_cases"],
            report["evidence_hit_rate"], report["risky_rate"],
            report.get("single_type_rate"), report["precision_gate"]))
        for r in failed:
            print("  FAIL {} [{}] {}".format(r["id"], r["expected"], r["base"]))
            print("       {} | 状态 {} | 证据 {}".format(r["reason"], r["state"], r.get("evidence")))
        for r in res:
            if r["status"] == "SKIP":
                print("  SKIP {} {}".format(r["id"], r["reason"]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
