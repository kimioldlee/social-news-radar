# -*- coding: utf-8 -*-
"""验证完整性审计：分层覆盖、词表歧义、标注独立复核。

用法（工作区根目录）：
    python social-news-radar/scripts/checks/audit_suite.py --json

输出四部分：
  coverage  黄金集按具体问题类型的分层覆盖与「0 标注类型」清单
  vocab     2 字短词嵌入更长中文串的风险提示（不判失败）
  evidence  推荐对中含已确认歧义线索词的数量（提示）
  review    标注证据 URL/标题与 payload 一致性的独立复核

退出码：出现词表裸词回潮或复核不一致 > 1 时返回 1。
"""
import argparse
import json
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
GOLDEN = SCRIPTS.parent / "assets" / "similar_golden.jsonl"
FORBIDDEN = {"业主", "扰民", "电动车", "学生", "曝光", "学子", "保障", "弱势", "野生动物"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true", help="扰动：把歧义裸词塞回概念词表")
    a = ap.parse_args()
    html = PAGE.read_text(encoding="utf-8")
    d = json.loads(re.search(r'<script id="payload" type="application/json">(.*?)</script>', html, re.S)[1])
    N, E = d["news"], d["external"]
    gold = [json.loads(l) for l in GOLDEN.read_text(encoding="utf-8").splitlines() if l.strip()]
    by_url = {x["url"]: x for x in N}

    # 1) 分层覆盖
    strata = Counter()
    for x in N:
        ps = sorted(b.problem_set(x))
        strata[ps[0] if ps else "(无类型)"] += 1
    cov = Counter()
    for g in gold:
        x = by_url.get(g["base_url"])
        if x:
            ps = sorted(b.problem_set(x))
            cov[ps[0] if ps else "(无类型)"] += 1
    uncovered = sorted([k for k, n in strata.items() if n >= 3 and cov[k] == 0])

    # 2) 短词歧义风险（提示）
    short = {w for ws in b.PROBLEM_TYPES.values() for w in ws if len(w) == 2}
    risk = Counter()
    for x in N:
        t = x["title"]
        for w in short:
            for m in re.finditer(re.escape(w), t):
                l, r = m.start() - 1, m.end()
                if (l >= 0 and "\u4e00" <= t[l] <= "\u9fff") or (r < len(t) and "\u4e00" <= t[r] <= "\u9fff"):
                    risk[w] += 1
                    break
    if a.selftest:
        b.CLUE_CONCEPTS["住房物业"] = tuple(b.CLUE_CONCEPTS["住房物业"]) + ("业主",)
    forbidden_back = sorted({w for ws in b.PROBLEM_TYPES.values() for w in ws} & FORBIDDEN)
    concept_back = sorted({w for ws in b.CLUE_CONCEPTS.values() for w in ws} & FORBIDDEN)

    # 3) 推荐对里的歧义线索词（提示）
    pairs = [r for v in d["similar"].values() for r in v]
    for key in ("external_similar", "external_low_similar"):
        pairs += [r for v in d[key].values() for r in v]
    ambig_evidence = sum(1 for r in pairs if set(r.get("c", [])) & b.AMBIGUOUS_WORDS)

    # 4) 标注证据独立复核
    all_titles = {"".join(str(x["title"]).split()) for x in N + E}
    all_urls = {x["url"] for x in N + E}
    mismatch = []
    for g in gold:
        ev = g.get("evidence", [])
        if not ev:
            continue
        ok = any(e.get("url") in all_urls or "".join(str(e.get("title", "")).split()) in all_titles for e in ev)
        if not ok:
            mismatch.append(g["id"])

    report = {
        "ok": not forbidden_back and not concept_back and len(mismatch) <= 1,
        "coverage": {"golden": len(gold), "news": len(N),
                     "rate": round(len(gold) / len(N), 4), "strata": dict(strata),
                     "golden_by_stratum": dict(cov), "uncovered_types": uncovered},
        "vocab": {"short_words": len(short), "embedded_hits": sum(risk.values()),
                  "top_risk": risk.most_common(10), "forbidden_returned": forbidden_back,
                  "concept_returned": concept_back},
        "evidence": {"pairs": len(pairs), "ambiguous_clue_pairs": ambig_evidence},
        "review": {"checked": sum(1 for g in gold if g.get("evidence")),
                   "mismatch": mismatch},
    }
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("分层覆盖 {}/{} ({:.1%}) | 0 标注类型 {} | 问题词/概念词裸词回潮 {} / {}".format(
            len(gold), len(N), report["coverage"]["rate"], len(uncovered), forbidden_back, concept_back))
        print("短词风险命中 {} | 歧义线索推荐对 {} | 复核不一致 {}".format(
            report["vocab"]["embedded_hits"], ambig_evidence, mismatch))
        print("完整性审计：{}".format("通过" if report["ok"] else "存在异常"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
