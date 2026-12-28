# -*- coding: utf-8 -*-
"""P1-6 一键流水线：采集 → 重建 → 验收 → 快照 →（可选）推送。

用法（工作区根目录）：
    python social-news-radar/scripts/pipeline.py --no-fetch
    python social-news-radar/scripts/pipeline.py            # 含联网采集
    python social-news-radar/scripts/pipeline.py --push    # 末尾 git 提交推送
    python social-news-radar/scripts/pipeline.py --json

任一步失败立即停止并返回非零；--no-fetch 只重建（不联网）。
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SNAPSHOTS = [
    ("民生热榜观察台.html", "民生热榜观察台.html"),
    ("news_data.json", "news_data.json"),
    ("社会民生新闻样本.csv", "社会民生新闻样本.csv"),
    ("similar_external.jsonl", "similar_external.jsonl"),
    ("hot_list_tracking/episodes.jsonl", "hot_episodes.jsonl"),
]


def run(name, cmd):
    r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=600)
    tail = (r.stdout or "").strip().splitlines()[-2:]
    return {"step": name, "ok": r.returncode == 0, "exit": r.returncode,
            "out": " | ".join(tail)[:400]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--push", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    py = sys.executable
    steps = []
    if not a.no_fetch:
        steps.append(run("collect", [py, str(HERE / "collect_news.py"), "--out", ".", "--window", "30", "--days", "30"]))
    else:
        steps.append(run("collect(no-fetch)", [py, str(HERE / "collect_news.py"),
                                              "--out", ".", "--window", "30", "--days", "30", "--no-fetch"]))
    steps.append(run("rebuild", [py, str(HERE / "track_hot_lists.py"), "--report"]))
    steps.append(run("checks", [py, str(HERE / "run_checks.py"), "--json"]))
    ok = all(s["ok"] for s in steps)
    if ok:
        dest = ROOT / "social-news-radar" / "dashboards"
        for src, name in SNAPSHOTS:
            f = ROOT / src
            if f.exists():
                shutil.copyfile(f, dest / name)
        steps.append({"step": "snapshots", "ok": True, "exit": 0, "out": "%d files" % len(SNAPSHOTS)})
        if a.push:
            steps.append(run("commit", ["git", "-C", str(ROOT / "social-news-radar"),
                                        "-c", "user.name=kimioldlee", "-c", "user.email=kimioldlee@users.noreply.github.com",
                                        "commit", "-am", "chore: 一键流水线刷新"]))
            steps.append(run("push", ["git", "-C", str(ROOT / "social-news-radar"), "push", "origin", "main"]))
    report = {"passed": all(s["ok"] for s in steps), "steps": steps}
    if a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for s in steps:
            print("  {} {}".format("PASS" if s["ok"] else "FAIL", s["step"]))
            if not s["ok"]:
                print("     ", s["out"][:300])
        print("流水线：{}".format("完成" if report["passed"] else "中止"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
