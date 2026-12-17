# -*- coding: utf-8 -*-
"""
融合看板生成器：把「社会民生新闻」与「热榜下撤观察」合成一个单文件离线网页。

用法（在工作区根目录）：
    python social-news-radar/scripts/build_unified_dashboard.py
可选：
    --news news_data.json
    --hot-dir hot_list_tracking
    --out 民生热榜观察台.html
    --threshold 0.30        事件关联阈值

设计：
  * 两个数据流各自沿用既有剔除口径（正面报道 / 娱乐新闻 / 区县级媒体），生成器只做统一展示
  * 「事件关联视图」是融合的价值点：短命热搜词条 ↔ 新闻稿标题，中文 bigram 重叠系数匹配
  * 单文件离线：数据内嵌 payload，双击可看；同源 http 下「刷新数据」会比对服务端快照自动重载
"""
import argparse
import html as html_lib
import importlib.util
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import collect_news as cn  # noqa: E402
import track_hot_lists as hl  # noqa: E402

TZ = timezone(timedelta(hours=8))
LINK_THRESHOLD = 0.30
EXTERNAL_YEARS = 5  # 库外相似候选的时间范围（近 5 年）
MIN_BIGRAM_HITS = 4


def esc(s):
    return html_lib.escape(str(s if s is not None else ""))


def read_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return rows


def bigrams(s):
    s = re.sub(r"[\s#＃【】\[\]“”\"'：:·・,，。.!！?？|/\\、（）()\-]", "", str(s)).lower()
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def similarity(a, b):
    A, B = bigrams(a), bigrams(b)
    if not A or not B:
        return 0.0, 0
    inter = A & B
    return len(inter) / min(len(A), len(B)), len(inter)


def build_links(episodes, news, threshold):
    """短命热搜词条 ↔ 新闻稿标题：取每词得分最高的一条报道。"""
    prepared = [(e, bigrams(e["title"])) for e in episodes if not hl.is_entertainment(e["title"])]
    news_b = [(i, n, bigrams(n["title"])) for i, n in enumerate(news)]
    links = []
    for e, A in prepared:
        best, best_score, best_hits, best_i = None, 0.0, 0, -1
        for ni, n, B in news_b:
            if not A or not B:
                continue
            inter = A & B
            hits = len(inter)
            score = hits / min(len(A), len(B))
            if score > best_score:
                best, best_score, best_hits, best_i = n, score, hits, ni
        if best and best_score >= threshold and best_hits >= MIN_BIGRAM_HITS:
            links.append({
                "hot_title": e["title"], "platform": e["platform"],
                "detected_at": e["detected_at"], "duration_upper_min": e["duration_upper_min"],
                "peak_rank": e["peak_rank"], "peak_hot": e["peak_hot"],
                "hot_url": e.get("url", ""),
                "news_title": best["title"], "news_date": best["date"],
                "news_media": best["media"], "news_form": best["form"],
                "news_url": best["url"], "news_topics": best.get("topics", []), "news_i": best_i,
                "news_media_level": best.get("media_level", ""),
                "score": round(best_score, 2), "hits": best_hits,
            })
    return sorted(links, key=lambda x: (-x["score"], x["detected_at"]), reverse=False)


# 概念词典：把同义/近义线索归并，解决「薪资延迟」与「欠薪」互不相交的问题
CLUE_CONCEPTS = {
    "薪资拖欠": ("欠薪", "被欠薪", "发不出工资", "薪资延迟", "克扣工资", "加班费",
             "讨薪", "拖欠工资", "延期发放", "工资没发", "结清", "加班工资"),
    "经营危机": ("拖欠货款", "供应商欠款", "闭店", "关店", "经营危机", "资金链",
             "破产重整", "庭外债务重组", "被指跑路", "老板跑路", "疑似跑路", "门店跑路", "跑路后", "倒闭", "储值卡", "歇业", "收缩", "融资"),
    "消费纠纷": ("退款", "拒赔", "仅退款", "押金", "定损", "买断条款", "退货",
             "预付卡", "会员", "赔偿", "虚假宣传", "违规宣传", "诱导充值", "空包裹"),
    "公共安全": ("事故", "遇难", "身亡", "火灾", "坍塌", "中毒", "坠楼", "车祸",
             "溺水", "井喷", "起火", "隐患", "伤亡", "调查报告"),
    "司法争议": ("开庭", "判决", "获刑", "起诉", "立案", "上诉", "改判", "无罪",
             "抗诉", "错案", "羁押", "索赔", "再审", "一审", "二审"),
    "劳动权益": ("裁员", "降薪", "调岗", "工伤", "社保", "软裁员", "劳动争议", "超龄", "赡养"),
    "教育负担": ("校服", "学生", "教师", "校园", "升学", "作业", "幼儿园", "补课", "收费"),
    "平台治理": ("热搜", "撤搜", "控评", "限流", "删帖", "禁言", "封号", "下架", "词条", "舆情"),
    "住房物业": ("物业", "业主", "违建", "扰民", "噪音", "拆迁", "补偿", "公租房", "烂尾"),
    "诈骗黑产": ("诈骗", "碰瓷", "催款律师函", "电信网络诈骗", "投资骗局", "黑产", "偷拍",
             "职业打假", "传销", "薅羊毛", "骗保", "杀猪盘", "虚假律师函", "冒充"),
    "弱势救助": ("低保", "失能", "寻人", "摆摊", "八旬", "残疾人", "因病致贫", "五保", "孤寡"),
    "食药安全": ("食品安全", "药品", "过期", "添加剂", "保健品", "召回", "抽检", "诺如",
             "病死猪", "临期", "不合格"),
    "交通出行": ("公交车", "地铁", "高铁", "出租车", "网约车", "客车", "骑行", "电动车",
             "拼客", "宰客", "交通"),
}
CONCEPT_OF = {w: c for c, ws in CLUE_CONCEPTS.items() for w in ws}


def clue_set(title, keyword_groups):
    """返回 (命中的关键词, 归并后的概念集合)。"""
    words = {w for ws in keyword_groups.values() for w in ws if len(w) >= 2 and w in title}
    concepts = {CONCEPT_OF[w] for w in words if w in CONCEPT_OF}
    for w, c in CONCEPT_OF.items():
        if w in title:
            concepts.add(c)
    return words, concepts


# 具体事件实体词：库内新闻没有 event_id，用共享实体补上同题判定
EVENT_ALIASES = (
    ("酸奶界爱马仕", "Blueglass", "网红酸奶品牌", "高端网红酸奶"),
    ("快来掌柜", "年销10亿的知名平台"),
    ("虎头局", "万物有样"),
    ("钟薛高", "雪糕刺客"),
    ("熊猫不走",),
    ("易燃减肥训练营",),
    ("沁扬普拉提", "知予健身会馆"),
    ("湖畔天下", "奥林匹克物业"),
    ("灵川县", "城关第二小学"),
    ("金城江区", "逸夫小学"),
    ("溆浦县",),
    ("天目西",),
    ("宁波蓝堡",),
    ("山姆苹果干",),
    ("麻酱米线",),
)
POWER_BANK_EVENT = "power-bank-flight-standard-202612"


def event_key(item):
    if item.get("event_id"):
        return item["event_id"]
    t = item.get("title", "")
    # 同一轮乘机标准讨论。不把单独出现的产品名、品牌召回等归到这一事件。
    if (str(item.get("date", "")).startswith("2026-12") and "充电宝" in t
            and (any(w in t for w in ("上飞机新规", "乘机新规"))
                 or ("新国标" in t and any(w in t for w in ("机场", "民航局", "登机")))
                 or ("年抛" in t and "乘客" in t and "转嫁" in t))):
        return POWER_BANK_EVENT
    return None


def same_event(a, b, A, B):
    """优先使用明确的事件键；缺少键时使用既有别名和标题重合启发式。"""
    ea, eb = event_key(a), event_key(b)
    if ea and eb:
        return ea == eb
    ta, tb = a.get("title", ""), b.get("title", "")
    if any(any(x in ta for x in g) and any(y in tb for y in g) for g in EVENT_ALIASES):
        return True
    return (len(A & B) / min(len(A), len(B))) >= 0.28 if A and B else False


# 事件/问题类型：相关性判定最关键的维度（比「教育负担」这类大类细得多）
PROBLEM_TYPES = {
    "信息倒卖泄露": ("学生信息", "个人信息", "信息被", "信息倒卖", "倒卖", "泄露", "数据泄露",
               "贩卖信息", "隐私", "上千万条", "爬虫", "非法获取", "侵犯公民个人信息"),
    "薪资拖欠": ("欠薪", "被欠薪", "发不出工资", "薪资延迟", "克扣工资", "加班费", "讨薪",
             "拖欠工资", "工资没发", "国庆三薪", "工资未发"),
    "经营危机闭店": ("关店", "闭店", "歇业", "收缩", "资金链", "破产重整", "庭外债务重组",
               "被执行人", "拖欠货款", "供应商欠款", "储值卡", "被指跑路", "老板跑路", "门店跑路", "跑路后"),
    "预付退款纠纷": ("预付卡", "预付式", "退款", "退费", "会员卡", "储值卡", "货不对版",
               "优惠券", "空包裹", "拒赔", "押金", "仅退款", "退货", "赔付"),
    "诈骗黑产": ("诈骗", "骗局", "碰瓷", "传销", "薅羊毛", "骗保", "杀猪盘",
             "虚假律师函", "冒充", "职业打假", "偷拍", "黑产"),
    "校园欺凌": ("欺凌", "霸凌", "起侮辱", "索要财物", "殴打同学"),
    "教师性骚扰": ("骚扰学生", "猥亵", "性侵", "教师涉嫌", "停课处理"),
    "学业负担": ("只上半天学", "升学竞速", "作业需", "在校15个小时", "补课", "学业负担", "每天在校"),
    "校服采购": ("校服采购", "校服", "校服款", "供应商备案", "教辅征订"),
    "食品安全异物": ("食品异物", "嵌毛发", "黑色异物", "保质期内变质", "诺如", "病死猪",
               "临期", "添加剂", "窜稀", "腹泻", "过期", "抽检", "不合格"),
    "事故灾害": ("地震", "火灾", "坍塌", "中毒", "坠楼", "车祸", "溺水", "井喷", "起火",
             "事故调查报告", "遇难", "身亡", "隐患", "伤亡"),
    "物业违建": ("物业", "业主", "违建", "防盗门", "楼道", "业委会", "维修资金", "门禁", "扰民", "噪音"),
    "交通出行": ("公交车", "地铁", "高铁", "出租车", "网约车", "客车", "骑行", "电动车", "拼客", "宰客"),
    "司法错案": ("错案", "抗诉", "改判无罪", "羁押", "再审", "无罪", "受贿案", "获刑", "一审", "二审"),
    "劳动工伤": ("工伤", "社保", "裁员", "降薪", "调岗", "超龄", "劳动争议", "赡养"),
    "家庭赡养纠纷": ("非亲生", "赡养", "抚养费", "骨灰房", "过户房屋"),
    "平台热搜治理": ("热搜", "撤搜", "控评", "限流", "删帖", "禁言", "封号", "词条", "下架", "舆情"),
    "医疗医患": ("医院", "医生", "患者", "医保", "手术", "误诊", "急救", "儿科"),
    "住房退房": ("烂尾", "断供", "退房", "公租房", "拆迁", "补偿"),
    "消费欺诈宣传": ("虚假宣传", "违规宣传", "诱导充值", "智商税", "分量不足", "剥不出", "两杯奶茶钱"),
    "弱势救助": ("低保", "失能", "寻人", "摆摊", "八旬", "残疾人", "因病致贫", "五保"),
    "环境气象": ("暴雪", "降雪", "气象", "预警", "污染", "生态环境", "65年来同期"),
    "金融债务": ("货款", "债务重组", "被执行人", "融资", "欠款", "取空", "存款", "价格全线上涨"),
}
STANDARD_TRANSITION = "新标准落地：旧产品过渡与换购负担"


def problem_set(item):
    """从标题抽取具体问题类型；外部候选可用 problems 显式补充。"""
    t = item.get("title", "")
    got = {k for k, ws in PROBLEM_TYPES.items() if any(w in t for w in ws)}
    standard = any(w in t for w in ("新国标", "新标准", "新规", "强制性标准"))
    existing = any(w in t for w in ("旧国标", "旧车", "旧产品", "存量", "已购", "已上牌", "原有合规"))
    transition = any(w in t for w in ("继续使用", "继续上路", "还能用", "还能不能用", "强制淘汰", "换购", "以旧换新", "过渡期"))
    burden = any(w in t for w in ("换购成本", "换新成本", "成本转嫁", "换购负担"))
    if event_key(item) == POWER_BANK_EVENT or (standard and ((existing and transition) or burden)):
        got.add(STANDARD_TRANSITION)
    got.update(item.get("problems") or ())
    return got


def build_similar(news, keywords, top_n=6, min_score=0.35):
    """先共享具体问题类型且不是同一事件，再按问题、概念、标签和线索打分。"""
    tags = [set(n.get("topics") or []) for n in news]
    df = {}
    for ts in tags:
        for t in ts:
            df[t] = df.get(t, 0) + 1
    def idf(t):
        return 1.0 if df[t] <= 10 else (0.6 if df[t] <= 30 else 0.25)
    def concepts_of(n):
        w, c = clue_set(n["title"], keywords)
        if n.get("concepts"):
            c = c | set(n["concepts"])
        return (w, c)
    clues = [concepts_of(n) for n in news]
    probs = [problem_set(n) for n in news]
    pdf = {}
    for ps in probs:
        for x in ps:
            pdf[x] = pdf.get(x, 0) + 1
    def pidf(x):
        return 1.0 if pdf[x] <= 5 else (0.6 if pdf[x] <= 15 else (0.3 if pdf[x] <= 30 else 0.1))
    cdf = {}
    for ws, cs in clues:
        for c in cs:
            cdf[c] = cdf.get(c, 0) + 1
    def cidf(c):
        return 1.0 if cdf[c] <= 5 else (0.6 if cdf[c] <= 15 else (0.25 if cdf[c] <= 30 else 0.1))
    wide = {c for c, n in cdf.items() if n > 15}
    bgs = [bigrams(n["title"]) for n in news]
    out = {}
    for i, n in enumerate(news):
        cand = []
        for j, m in enumerate(news):
            if i == j:
                continue
            t = tags[i] & tags[j]
            c = clues[i][0] & clues[j][0]
            g = clues[i][1] & clues[j][1]
            pr = probs[i] & probs[j]
            # 必须共享具体问题类型，且不能是同一事件。
            if not pr or same_event(n, m, bgs[i], bgs[j]):
                continue
            ts = min(1.0, sum(idf(x) for x in t) / max(1, min(len(tags[i]), len(tags[j]))))
            # 概念也按文档频率降权：司法争议等宽概念不再轻松拿满分
            gs = sum(cidf(x) for x in g) / max(1, min(len(clues[i][1]), len(clues[j][1]))) if clues[i][1] and clues[j][1] else 0.0
            if not g:
                gs = 0.0
            cs = len(c) / max(1, min(len(clues[i][0]), len(clues[j][0]))) if clues[i][0] and clues[j][0] else 0.0
            pscore = sum(pidf(x) for x in pr) / max(1, min(len(probs[i]), len(probs[j])))
            # bigram 不再作为正向相似度（高重合意味着同题转载），只用于同题排除
            s = 0.45 * pscore + 0.25 * gs + 0.15 * ts + 0.05 * (1 if n.get("form") == m.get("form") else 0) + 0.10 * cs
            # 宁缺毋滥：仅靠一个宽泛大类（司法争议/公共安全）且无具体线索词不算相关
            if len(g) == 1 and next(iter(g)) in wide and not c:
                continue
            if s >= min_score:
                cand.append({"i": j, "s": round(s, 2), "t": sorted(t),
                             "c": sorted(c)[:4], "g": sorted(g), "p": sorted(pr)})
        out[str(i)] = sorted(cand, key=lambda x: -x["s"])[:top_n]
    return out


def build(news_path, hot_dir, out_path, threshold=LINK_THRESHOLD,
          external_path="similar_external.jsonl", external_years=EXTERNAL_YEARS):
    data = json.loads(Path(news_path).read_text(encoding="utf-8"))
    cn.KEYWORDS = data.get("keywords", {})
    cn.WINDOW_DAYS = (data.get("window") or {}).get("days", 30)
    cn.FOCUS_ENABLED = True
    policy = data.get("media_policy", {})
    items = cn.all_items(data)
    news = [{
        "date": x.get("date", ""), "media": x.get("media", ""), "type": x.get("type", ""),
        "column": x.get("column", ""), "form": x.get("form", ""), "title": x.get("title", ""),
        "topics": x.get("topics", []), "url": x.get("url", ""), "note": x.get("note", ""),
        "bucket": x.get("bucket", ""), "media_level": x.get("media_level", ""),
        "dup_count": x.get("dup_count", 0), "dup_urls": x.get("dup_urls", []),
        "event_id": x.get("event_id"), "problems": x.get("problems", []),
    } for x in items]
    event_members = {}
    for i, n in enumerate(news):
        n["_i"] = i
        key = event_key(n)
        if key:
            event_members.setdefault(key, []).append(i)
    episodes = read_jsonl(hot_dir / "episodes.jsonl")
    snaps = read_jsonl(hot_dir / "snapshots.jsonl")
    state = {}
    try:
        state = json.loads((hot_dir / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    kept = [e for e in episodes if not hl.is_entertainment(e["title"])]
    last = {}
    for s in snaps:
        last[s["platform"]] = s
    links = build_links(episodes, news, threshold)
    raw_external = read_jsonl(Path(external_path))
    # 近 5 年范围（按年份比较，兼容只有年/月的日期）
    min_year = datetime.now(TZ).year - int(external_years) + 1
    external = [e for e in raw_external
                if str(e.get("date", ""))[:4].isdigit() and int(str(e["date"])[:4]) >= min_year]
    external_expired = len(raw_external) - len(external)
    # 库外候选不得与已入库新闻重复（标题归一化后相同或 bigram 高度重合）
    def ntitle(t):
        return "".join(str(t).split())
    in_titles = {ntitle(n["title"]) for n in news}
    in_bgs = [bigrams(n["title"]) for n in news]
    kept_external = []
    for e in external:
        if ntitle(e["title"]) in in_titles:
            continue
        B = bigrams(e["title"])
        if any((len(A & B) / min(len(A), len(B))) >= 0.85 for A in in_bgs if A and B):
            continue
        kept_external.append(e)
    external = kept_external
    # 库外候选：不要求入库，只要内容属性（概念/标签/标题）相似即可
    combined = news + external
    # 库外候选由定向检索产生、数量少且已按概念筛选，阈值略低于库内
    all_sim = build_similar(combined, data.get("keywords", {}), top_n=20, min_score=0.28) if external else {}
    external_similar = {}
    same_event_reports = {}
    for i in range(len(news)):
        seen_ev, picked = set(), []
        for r in all_sim.get(str(i), []):
            if r["i"] < len(news):
                continue
            ev = external[r["i"] - len(news)].get("event_id")
            key = ev or ("idx" + str(r["i"]))
            if key in seen_ev:
                continue
            seen_ev.add(key)
            picked.append(r)
            if len(picked) >= 6:
                break
        external_similar[str(i)] = picked
        base = news[i]
        A = bigrams(base["title"])
        # 已确认的库内同题稿、采集时合并的转载，以及库外同题稿分开于推荐展示。
        related = [news[j] for j in event_members.get(event_key(base), []) if j != i]
        related += base["dup_urls"]
        related += [e for e in external if same_event(base, e, A, bigrams(e["title"]))]
        seen_urls, reports = {base["url"], ""}, []
        for e in related:
            url = e.get("url") or ""
            if url not in seen_urls:
                seen_urls.add(url)
                reports.append({k: e.get(k, "") for k in ("title", "date", "media", "url")})
        if reports:
            same_event_reports[str(i)] = reports
    payload = {
        "generated": datetime.now(TZ).isoformat(timespec="seconds"),
        "news": news,
        "keywords": data.get("keywords", {}),
        "window": data.get("window", {}),
        "updated": data.get("updated", ""),
        "last_crawled": data.get("last_crawled", ""),
        "hot": {
            "episodes": kept,
            "episodes_total": len(episodes),
            "ent_removed": len(episodes) - len(kept),
            "polls": len({s["ts"] for s in snaps}),
            "state_count": len(state),
            "last": last,
            "span": (min((s["ts"] for s in snaps), default="")[:16].replace("T", " ")
                     + " ~ " + max((s["ts"] for s in snaps), default="")[:16].replace("T", " ")),
        },
        "links": links,
        "similar": build_similar(news, data.get("keywords", {})),
        "external": external,
        "external_similar": external_similar,
        "same_event_reports": same_event_reports,
        "external_years": int(external_years),
        "external_expired": external_expired,
        "threshold": threshold,
    }
    blob = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    doc = HTML.replace("__PAYLOAD__", blob).replace("__THRESHOLD__", str(threshold))
    Path(out_path).write_text(doc, encoding="utf-8")
    return {
        "news": len(news), "hot": len(kept), "ent_removed": len(episodes) - len(kept),
        "links": len(links),
        "similar_bases": sum(1 for v in payload["similar"].values() if v),
        "external_count": len(external),
        "external_bases": sum(1 for v in external_similar.values() if v),
        "external_years": int(external_years),
        "external_expired": external_expired,
        "polls": payload["hot"]["polls"], "out": str(out_path),
        "bytes": Path(out_path).stat().st_size,
    }


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>民生热榜观察台</title>
<style>
:root{--bg:#f6f8fc;--card:#fff;--line:#e3e9f5;--text:#1e2738;--muted:#7b8798;--blue:#2f5fe0;--orange:#e08a2f;--red:#d64545;--teal:#1f9a8a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1240px;margin:0 auto;padding:26px 20px 60px}
h1{font-size:23px;margin:0 0 6px}.sub{color:var(--muted);font-size:12px;margin-bottom:16px}
.kpi{display:grid;grid-template-columns:repeat(5,1fr);gap:10px;margin-bottom:14px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.stat b{display:block;font-size:23px;line-height:1.3;color:var(--blue)}
.stat span{color:var(--muted);font-size:11px}
.tabs{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap}
.tab{border:1px solid var(--line);background:#fff;color:var(--text);border-radius:9px;padding:8px 16px;font-size:13px;cursor:pointer}
.tab.on{background:var(--blue);border-color:var(--blue);color:#fff}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:15px 17px;margin-bottom:14px}
.toolbar{display:flex;flex-wrap:wrap;gap:9px;align-items:center}
select,input[type=text],input[type=date]{border:1px solid var(--line);border-radius:8px;padding:7px 10px;font-size:13px;background:#fff;color:var(--text)}
input[type=text]{flex:1;min-width:180px}
button{border:1px solid var(--line);background:#fff;color:var(--text);border-radius:8px;padding:7px 12px;font-size:13px;cursor:pointer}
button:hover{border-color:var(--blue);color:var(--blue)}
button.primary{background:var(--blue);border-color:var(--blue);color:#fff}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.chip{border:1px solid var(--line);background:#fafbfe;color:var(--muted);border-radius:999px;padding:3px 10px;font-size:12px;cursor:pointer}
.chip.on{background:#eaf0ff;border-color:#b9ccff;color:var(--blue)}
.count{color:var(--muted);font-size:12px;margin:12px 2px 8px}
.item{background:var(--card);border:1px solid var(--line);border-radius:11px;padding:12px 15px;display:grid;grid-template-columns:96px 1fr;gap:14px;margin-bottom:9px}
.item:hover{border-color:#c9d6f5}
.meta{font-size:12px;color:var(--muted);line-height:1.8}
.badge{display:inline-block;border-radius:5px;padding:1px 7px;font-size:11px;font-weight:600;margin-bottom:3px}
.b-官媒{background:#e8f0ff;color:var(--blue)}.b-融媒{background:#fff2e6;color:var(--orange)}
.t{font-size:14px;color:var(--text);text-decoration:none;font-weight:600}.t:hover{color:var(--blue)}
.tag{display:inline-block;background:#f1f5ff;color:var(--blue);border:1px solid #dbe5ff;border-radius:5px;padding:1px 7px;font-size:11px;margin:3px 5px 0 0}
.desc{color:var(--muted);font-size:12px;margin-top:3px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--muted);font-size:12px;background:#fafbfe}
td.dur{color:var(--red);font-weight:600}td.t2 a{color:var(--text);text-decoration:none}td.t2 a:hover{color:var(--blue)}
.linkcard{background:var(--card);border:1px solid var(--line);border-left:3px solid var(--teal);border-radius:10px;padding:13px 16px;margin-bottom:10px}
.linkcard .pair{display:grid;grid-template-columns:1fr 30px 1fr;gap:10px;align-items:center}
.linkcard .side{font-size:13px}.linkcard .side a{color:var(--text);text-decoration:none}.linkcard .side a:hover{color:var(--blue)}
.linkcard .lbl{font-size:11px;color:var(--muted);display:block;margin-bottom:3px}
.linkcard .arrow{text-align:center;color:var(--teal);font-size:18px}
.score{display:inline-block;background:#eaf7f5;color:var(--teal);border-radius:5px;padding:1px 7px;font-size:11px;margin-left:6px}
.note{background:#fbfcff;color:var(--muted);font-size:12px;line-height:1.9}
code{background:#eef2fb;border-radius:4px;padding:1px 5px;color:var(--blue)}
.empty{text-align:center;color:var(--muted);padding:26px}
details summary{cursor:pointer;font-weight:600;font-size:14px}
</style></head><body><div class="wrap">
<h1>民生热榜观察台</h1>
<div class="sub" id="sub"></div>
<div class="kpi" id="kpi"></div>
<div class="tabs">
  <button class="tab on" data-v="news">民生新闻</button>
  <button class="tab" data-v="hot">热榜下撤</button>
  <button class="tab" data-v="links">事件关联</button>
  <button class="tab" data-v="similar">相似新闻</button>
</div>
<div class="panel"><div class="toolbar">
  <input type="text" id="q" placeholder="全局搜索：标题 / 媒体 / 词条…">
  <select id="fDate"><option value="all">全部日期</option><option value="7">近 7 天</option><option value="30">近 30 天</option></select>
  <select id="fLevel"><option value="">全部媒体级别</option><option value="中央">中央级</option><option value="国家许可平台">国家许可平台</option><option value="省级">省级</option><option value="地市级">地市级</option><option value="区县级">区县级</option><option value="其他">其他</option></select>
  <select id="fPlat"><option value="">全部平台</option><option>百度</option><option>微博</option><option>抖音</option><option>知乎</option></select>
  <select id="fForm"><option value="">全部形态</option></select>
  <select id="fBase" style="display:none;max-width:340px"><option value="">选择基准新闻…</option></select>
  <select id="fBaseDate" style="display:none"><option value="all">基准·全部日期</option><option value="0">基准·仅最新日</option><option value="7">基准·近 7 天</option><option value="30">基准·近 30 天</option></select>
  <button id="reset">重置</button>
  <button id="refresh">⟳ 刷新数据</button>
  <button class="primary" id="export">导出当前视图</button>
  <label style="font-size:12px;color:var(--muted)"><input type="checkbox" id="auto" checked> 自动检测</label>
</div><div class="chips" id="chips"></div></div>
<div class="count" id="count"></div>
<div id="view"></div>
<details class="panel note"><summary>数据口径与方法</summary><br>
<b>两个数据流</b>：民生新闻来自 <code>news_data.json</code>（由 <code>collect_news.py</code> 生成，含社会民生聚焦、正面报道剔除、娱乐新闻剔除、媒体级别与区县级过滤）；热榜下撤来自 <code>hot_list_tracking/</code>（由 <code>track_hot_lists.py</code> 每 10 分钟轮询百度 / 微博 / 抖音 / 知乎公开榜单，记录词条首次与末次在榜时间）。<br>
<b>融合点</b>：用「事件关联」把短命热搜词条与新闻稿标题做中文 bigram 重叠系数匹配（阈值 <code id="thr"></code>，最少 4 个共同 bigram），找出既快速下热搜、又被媒体跟进报道的同一事件。轮询只能观测在榜时长区间 [末次−首次, 检测−首次]，以<b>上界 &lt; 120 分钟</b>判定「不到两小时下撤」。<br>
<b>相似新闻模块</b>：任何入库民生新闻都可以作基准，不需要上过热搜。相似新闻必须是<b>不同事件，且共享具体问题类型</b>。按问题类型 45%、概念 25%、主题 15%、报道形态 5%、线索词 10% 打分；库内阈值 0.35、库外 0.28。只共享产品名或泛词不算相似；无合格推荐时明确提示。搜索和筛选作用于基准候选；只剩一条时自动选中，多条时可在下拉框选择，也可从民生新闻卡片点「找相似新闻」。<br>
<b>库外候选与同题报道</b>：库外候选来自近 <span id="extYears"></span> 年的定向检索，不改变民生新闻库。从库内、库外匹配的同一事件稿件单列在「同题报道」，不计入推荐。优先按事件标识归组；缺少标识时用别名或标题重合识别。标题重合不增加推荐分。<br>
<b>统一剔除</b>：热榜按白名单口径只保留命中社会民生问题信号的词条（其余娱乐/体育/营销/科普/时政等一律剔除），正面报道、区县级融媒在新闻流过滤，融合页不重复放宽；非民生词条累计剔除数见 KPI。<br>
<b>刷新</b>：数据内嵌本文件；同源 http 下「刷新数据」与自动检测（每 30 秒）会比对服务端快照，重建后自动重载；<code>file://</code> 下降级为直接重载页面。
</details>
</div>
<script id="payload" type="application/json">__PAYLOAD__</script>
<script>
const D=JSON.parse(document.getElementById('payload').textContent);
const N=D.news,H=D.hot.episodes,L=D.links,S=D.similar||{},E=D.external||[],ES=D.external_similar||{},SE=D.same_event_reports||{};
let VIEW='news',BASE='',TOPICS=new Set(),AUTO_BASE=true;
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const today=D.updated||D.generated.slice(0,10);
function shift(days){const d=new Date(today+'T00:00:00Z');d.setUTCDate(d.getUTCDate()-days);return d.toISOString().slice(0,10);}
function dateOK(s,dr){const r=(dr===undefined?$('fDate').value:dr);if(r==='all')return true;return (s||'').slice(0,10)>=shift(parseInt(r,10));}
function common(x){const q=$('q').value.trim().toLowerCase();const lv=$('fLevel').value,pl=$('fPlat').value;
  if(lv&&x.media_level!==lv)return false;
  if(pl&&x.platform!==pl)return false;
  if(q){const s=[x.title,x.media,x.column,x.note,(x.topics||[]).join(' ')].join(' ').toLowerCase();if(!s.includes(q))return false;}
  return true;}
$('sub').textContent='民生新闻 '+N.length+' 条 · 短命热搜 '+H.length+' 条（已剔非民生 '+D.hot.ent_removed+'）· 事件关联 '+L.length+' 组｜生成 '+D.generated.replace('T',' ').slice(0,19)+'｜数据窗口 '+(D.window.label||'');
$('kpi').innerHTML=[['民生新闻',N.length],['短命热搜',H.length],['事件关联',L.length],['已剔非民生词条',D.hot.ent_removed],['热榜轮询轮次',D.hot.polls]].map(x=>'<div class="stat"><b>'+x[1]+'</b><span>'+x[0]+'</span></div>').join('');
$('thr').textContent=D.threshold;$('extYears').textContent=D.external_years||5;
[...new Set(N.map(x=>x.form).filter(Boolean))].forEach(f=>{const o=document.createElement('option');o.textContent=f;$('fForm').appendChild(o);});
Object.keys(D.keywords||{}).forEach(g=>{const c=document.createElement('span');c.className='chip';c.dataset.t=g;c.textContent=g;c.onclick=()=>{c.classList.toggle('on');TOPICS=new Set([...document.querySelectorAll('.chip.on')].map(y=>y.dataset.t));AUTO_BASE=true;render();};$('chips').appendChild(c);});
function baseMatch(x){
  const q=$('q').value.trim().toLowerCase(),lv=$('fLevel').value,fm=$('fForm').value;
  if(!dateOK(x.date))return false;
  if(lv&&x.media_level!==lv)return false;
  if(fm&&x.form!==fm)return false;
  if(TOPICS.size&&![...TOPICS].every(t=>(x.topics||[]).includes(t)))return false;
  if(q){const s=[x.title,x.media,x.column,x.note,(x.topics||[]).join(' ')].join(' ').toLowerCase();if(!s.includes(q))return false;}
  return true;
}
function fillBaseOptions(){
  const dr=$('fBaseDate').value,box=$('fBase'),keep=BASE;
  box.innerHTML='<option value="">选择基准新闻…</option>';
  let idx=[...N.keys()].filter(i=>baseMatch(N[i]));
  if(dr!=='all')idx=idx.filter(i=>dateOK(N[i].date,dr));
  idx.sort((a,b)=>(N[b].date||'').localeCompare(N[a].date||''));
  idx.forEach(i=>{const o=document.createElement('option');o.value=String(i);o.textContent=(N[i].date||'—').slice(0,10)+' · '+N[i].title.slice(0,36);box.appendChild(o);});
  if(idx.some(i=>String(i)===keep)){box.value=keep;}
  else if(AUTO_BASE&&idx.length===1){BASE=String(idx[0]);box.value=BASE;}
  else {BASE='';box.value='';}
  return idx;
}
function selectBase(i){AUTO_BASE=false;BASE=String(i);render();}
fillBaseOptions();
$('fBase').addEventListener('change',()=>selectBase($('fBase').value));
$('fBaseDate').addEventListener('change',()=>{AUTO_BASE=true;render();});
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tab').forEach(y=>y.classList.remove('on'));b.classList.add('on');VIEW=b.dataset.v;$('fBase').style.display=VIEW==='similar'?'':'none';$('fBaseDate').style.display=VIEW==='similar'?'':'none';AUTO_BASE=true;render();});
['q','fDate','fLevel','fPlat','fForm'].forEach(id=>$(id).addEventListener(id==='q'?'input':'change',()=>{AUTO_BASE=true;render();}));
$('reset').onclick=()=>{$('q').value='';$('fDate').value='all';$('fLevel').value='';$('fPlat').value='';$('fForm').value='';BASE='';$('fBase').value='';$('fBaseDate').value='all';TOPICS=new Set();document.querySelectorAll('.chip.on').forEach(c=>c.classList.remove('on'));AUTO_BASE=false;fillBaseOptions();render();};
function goSimilar(i){$('q').value='';$('fDate').value='all';$('fLevel').value='';$('fForm').value='';TOPICS=new Set();document.querySelectorAll('.chip.on').forEach(c=>c.classList.remove('on'));$('fBaseDate').value='all';AUTO_BASE=false;fillBaseOptions();BASE=String(i);$('fBase').value=BASE;$('fBaseDate').style.display='';document.querySelectorAll('.tab').forEach(y=>y.classList.toggle('on',y.dataset.v==='similar'));VIEW='similar';$('fBase').style.display='';render();window.scrollTo({top:0,behavior:'smooth'});}
function newsList(){
  const arr=N.filter(x=>common(x)&&dateOK(x.date)&&(!$('fForm').value||x.form===$('fForm').value)
    &&(TOPICS.size===0||[...TOPICS].every(t=>(x.topics||[]).includes(t))))
    .sort((a,b)=>(b.date||'').localeCompare(a.date||''));
  $('count').textContent='民生新闻 '+arr.length+' 条 / 全部 '+N.length+' 条';
  return arr.map(x=>'<div class="item"><div class="meta"><span class="badge b-'+esc(x.type)+'">'+esc(x.type)+'</span><br>'+esc(x.date)+'<br>'+esc(x.media)+(x.media_level?' <span class="tag">'+esc(x.media_level)+'</span>':'')+'</div><div><a class="t" href="'+esc(x.url)+'" target="_blank" rel="noopener">'+esc(x.title)+'</a><div class="meta">'+esc(x.column||'')+' · '+esc(x.form)+(x.bucket==='实时抓取'?' · 实时抓取':'')+'</div>'+(x.note?'<div class="desc">'+esc(x.note)+'</div>':'')+'<div>'+(x.topics||[]).map(t=>'<span class="tag">'+esc(t)+'</span>').join('')+'</div><button style="font-size:11px;padding:3px 9px;margin-top:6px" onclick="goSimilar('+x._i+')">找相似新闻</button></div></div>').join('')||'<div class="empty">没有匹配的稿件</div>';
}
function hotMatch(x){
  const q=$('q').value.trim().toLowerCase(),pl=$('fPlat').value;
  if(pl&&x.platform!==pl)return false;
  if(q&&!((x.title+' '+x.platform).toLowerCase().includes(q)))return false;
  return dateOK(x.detected_at);
}
function hotList(){
  const arr=H.filter(hotMatch).sort((a,b)=>(b.detected_at||'').localeCompare(a.detected_at||''));
  $('count').textContent='短命热搜 '+arr.length+' 条 / 全部 '+H.length+' 条';
  const rows=arr.map(x=>'<tr><td>'+esc(x.platform)+'</td><td class="t2">'+(x.url?'<a href="'+esc(x.url)+'" target="_blank" rel="noopener">'+esc(x.title)+'</a>':esc(x.title))+'</td><td>'+esc(x.first_seen.slice(11,19))+'</td><td>'+esc(x.last_seen.slice(11,19))+'</td><td>'+esc(x.detected_at.slice(0,16).replace('T',' '))+'</td><td class="dur">'+esc(x.duration_upper_min)+'</td><td>'+esc(x.duration_lower_min)+'</td><td>'+esc(x.peak_rank)+'</td><td>'+esc(x.peak_hot||'—')+'</td></tr>').join('');
  return '<div class="panel" style="padding:0;overflow-x:auto"><table><thead><tr><th>平台</th><th>词条</th><th>首次在榜</th><th>末次在榜</th><th>下撤检测</th><th>在榜上界(分)</th><th>下界(分)</th><th>峰值排名</th><th>峰值热度</th></tr></thead><tbody>'+(rows||'<tr><td colspan="9" class="empty">没有匹配的词条</td></tr>')+'</tbody></table></div>';
}
function linkList(){
  const arr=L.filter(x=>{const q=$('q').value.trim().toLowerCase(),pl=$('fPlat').value,lv=$('fLevel').value;
    if(pl&&x.platform!==pl)return false;if(lv&&x.news_media_level!==lv)return false;
    if(q&&!((x.hot_title+x.news_title+x.news_media+x.platform).toLowerCase().includes(q)))return false;
    return dateOK(x.detected_at);});
  $('count').textContent='事件关联 '+arr.length+' 组 / 全部 '+L.length+' 组（bigram 重叠 ≥ '+D.threshold+'）';
  return arr.map(x=>'<div class="linkcard"><div class="pair"><div class="side"><span class="lbl">短命热搜 · '+esc(x.platform)+' · 峰值第 '+esc(x.peak_rank)+' 位 · 在榜上界 '+esc(x.duration_upper_min)+' 分</span>'+(x.hot_url?'<a href="'+esc(x.hot_url)+'" target="_blank" rel="noopener">'+esc(x.hot_title)+'</a>':esc(x.hot_title))+'</div><div class="arrow">↔</div><div class="side"><span class="lbl">媒体报道 · '+esc(x.news_date)+' · '+esc(x.news_media)+' · '+esc(x.news_form)+'</span><a href="'+esc(x.news_url)+'" target="_blank" rel="noopener">'+esc(x.news_title)+'</a></div></div><div class="desc">相似度 '+esc(x.score)+'（'+esc(x.hits)+' 个共同 bigram）<span class="score">关联</span> '+(x.news_topics||[]).map(t=>'<span class="tag">'+esc(t)+'</span>').join('')+'<button style="font-size:11px;padding:3px 9px;margin-left:8px" onclick="goSimilar('+x.news_i+')">看相似新闻</button></div></div>').join('')||'<div class="empty">暂无关联结果，可放宽阈值或等待更多轮询</div>';
}
function similarList(){
  const candidates=fillBaseOptions(),cand=candidates.length;
  if(BASE===''){
    if(!cand){$('count').textContent='相似新闻 · 基准候选 0 条 / 全部 '+N.length+' 条';return '<div class="empty">没有匹配的基准新闻：请调整搜索词或筛选条件。基准来自民生新闻库，不要求上过热搜。</div>';}
    $('count').textContent='相似新闻 · 基准候选 '+cand+' 条 / 全部 '+N.length+' 条（按日期降序）';
    if($('q').value.trim())return '<div class="panel"><b>选择一条基准新闻</b><div class="desc">下列是搜索命中的基准，不是相似结果。选中后查看不同事件的报道。</div>'+candidates.slice(0,12).map(i=>'<div style="margin-top:8px"><button onclick="selectBase('+i+')">'+esc(N[i].date)+' · '+esc(N[i].title)+'</button></div>').join('')+(cand>12?'<div class="desc">仅列前 12 条；完整结果请用上方下拉框。</div>':'')+'</div>';
    return '<div class="empty">先在上方选择一条基准新闻，或在民生新闻卡片点「找相似新闻」</div>';
  }
  const base=N[parseInt(BASE,10)],recs=S[BASE]||[];
  const arr=recs.slice();
  const ext=((ES[BASE]||[]).map(r=>({r:r,e:E[r.i-N.length]})).filter(x=>x.e));
  const dup=SE[BASE]||[];
  const dupHtml=dup.length?'<details class="panel note" style="margin-top:16px"><summary>同题报道 · '+dup.length+' 篇（同一事件的跟进、评论或转载，不计入相似新闻）</summary>'+dup.map(e=>'<div class="desc" style="margin-top:8px"><a href="'+esc(e.url)+'" target="_blank" rel="noopener">'+esc(e.title)+'</a> · '+esc(e.media)+(e.date?' · '+esc(e.date):'')+'</div>').join('')+'</details>':'';
  const extHtml=ext.length?'<div class="count" style="margin:18px 2px 8px">库外相似新闻 · '+ext.length+' 条（未入库，内容属性相似）</div>'+ext.map(x=>'<div class="item" style="border-left:3px solid var(--orange)"><div class="meta">'+esc(x.r.s)+' 分<br>'+esc(x.e.date)+'<br>'+esc(x.e.media)+'</div><div><a class="t" href="'+esc(x.e.url)+'" target="_blank" rel="noopener">'+esc(x.e.title)+'</a><div class="meta">'+esc(x.e.form||'')+' · <span style="color:var(--orange)">库外候选</span></div>'+(x.e.note?'<div class="desc">'+esc(x.e.note)+'</div>':'')+'<div class="desc">相似依据：'+(x.r.p||[]).map(q=>'<span class="tag" style="background:#fdf1e6;color:var(--orange)">问题·'+esc(q)+'</span>').join('')+(x.r.g||[]).map(g=>'<span class="tag" style="background:#eaf7f5;color:var(--teal)">概念·'+esc(g)+'</span>').join('')+(x.r.t||[]).map(t=>'<span class="tag" style="background:#f2f4f8;color:var(--muted)">'+esc(t)+'</span>').join('')+'</div></div></div>').join(''):'';
  $('count').textContent='相似新闻：库内 '+arr.length+' 条 · 库外 '+ext.length+' 条'+(dup.length?'｜另有同题报道 '+dup.length+' 篇':'');
  const noRel=(arr.length===0&&ext.length===0)?'<div class="panel" style="border-left:3px solid var(--orange)"><b>无相关近似新闻</b><div class="desc">当前未找到共享具体问题的不同事件报道。'+(dup.length?'同一事件的报道可在下方展开查看。':'可换一条基准，或定向补充库外候选。')+'</div></div>':'';
  return '<div class="panel" style="border-left:3px solid var(--teal)"><div class="lbl" style="font-size:11px;color:var(--muted)">基准新闻 · '+esc(base.date)+' · '+esc(base.media)+'</div><a class="t" href="'+esc(base.url)+'" target="_blank" rel="noopener">'+esc(base.title)+'</a><div style="margin-top:6px">'+(base.topics||[]).map(t=>'<span class="tag">'+esc(t)+'</span>').join('')+'</div></div>'+noRel
    +(arr.map(r=>{const n=N[r.i];
      return '<div class="item" style="border-left:3px solid var(--teal)"><div class="meta">'+esc(r.s)+' 分<br>'+esc(n.date)+'<br>'+esc(n.media)+'</div><div><a class="t" href="'+esc(n.url)+'" target="_blank" rel="noopener">'+esc(n.title)+'</a><div class="meta">'+esc(n.form)+' · '+esc(n.column||'')+'</div><div class="desc">相似依据：'+(r.p||[]).map(q=>'<span class="tag" style="background:#fdf1e6;color:var(--orange)">问题·'+esc(q)+'</span>').join('')+(r.g||[]).map(g=>'<span class="tag" style="background:#eaf7f5;color:var(--teal)">概念·'+esc(g)+'</span>').join('')+(r.t||[]).map(t=>'<span class="tag" style="background:#f2f4f8;color:var(--muted)">'+esc(t)+'</span>').join('')+(r.c||[]).map(c=>'<span class="tag" style="background:#f3f0fb;color:var(--teal)">'+esc(c)+'</span>').join('')+'</div><div>'+(n.topics||[]).map(t=>'<span class="tag">'+esc(t)+'</span>').join('')+'</div></div></div>';
    }).join('')||(noRel?'':'<div class="empty">没有达到阈值的库内相似新闻</div>'))+extHtml+dupHtml;
}
function render(){$('view').innerHTML=VIEW==='news'?newsList():VIEW==='hot'?hotList():VIEW==='links'?linkList():similarList();}
function current(){
  if(VIEW==='news')return N.filter(x=>common(x)&&dateOK(x.date)).map(x=>({'数据批次':x.bucket,'日期':x.date,'媒体':x.media,'媒体级别':x.media_level,'类型':x.type,'栏目':x.column,'报道形态':x.form,'标题':x.title,'主题标签':(x.topics||[]).join(' / '),'链接':x.url,'备注':x.note}));
  if(VIEW==='hot')return H.filter(hotMatch).map(x=>({'平台':x.platform,'词条':x.title,'首次在榜':x.first_seen,'末次在榜':x.last_seen,'下撤检测':x.detected_at,'在榜上界分':x.duration_upper_min,'在榜下界分':x.duration_lower_min,'峰值排名':x.peak_rank,'峰值热度':x.peak_hot,'链接':x.url}));
  if(VIEW==='links')return L.filter(x=>{const q=$('q').value.trim().toLowerCase(),pl=$('fPlat').value,lv=$('fLevel').value;if(pl&&x.platform!==pl)return false;if(lv&&x.news_media_level!==lv)return false;if(q&&!((x.hot_title+x.news_title+x.news_media+x.platform).toLowerCase().includes(q)))return false;return dateOK(x.detected_at);}).map(x=>({'热搜词条':x.hot_title,'平台':x.platform,'相似度':x.score,'在榜上界分':x.duration_upper_min,'峰值排名':x.peak_rank,'新闻标题':x.news_title,'新闻媒体':x.news_media,'新闻日期':x.news_date,'新闻链接':x.news_url}));
  if(BASE==='')return [];
  const base=N[parseInt(BASE,10)],rows=[{'类型':'基准新闻','分数':'','日期':base.date,'媒体':base.media,'标题':base.title,'相似依据':'','链接':base.url}];
  const why=r=>[...(r.p||[]).map(q=>'问题·'+q),...(r.g||[]).map(g=>'概念·'+g),...(r.t||[])].join(' / ');
  (S[BASE]||[]).forEach(r=>{const n=N[r.i];if(n)rows.push({'类型':'库内相似','分数':r.s,'日期':n.date,'媒体':n.media,'标题':n.title,'相似依据':why(r),'链接':n.url});});
  (ES[BASE]||[]).forEach(r=>{const e=E[r.i-N.length];if(e)rows.push({'类型':'库外候选','分数':r.s,'日期':e.date,'媒体':e.media,'标题':e.title,'相似依据':why(r),'链接':e.url});});
  (SE[BASE]||[]).forEach(e=>rows.push({'类型':'同题报道','分数':'','日期':e.date,'媒体':e.media,'标题':e.title,'相似依据':'同一事件','链接':e.url}));
  return rows;
}
$('export').onclick=()=>{const rows=current();if(!rows.length)return;const cols=Object.keys(rows[0]);
  const lines=[cols.map(c=>'"'+c+'"').join(',')].concat(rows.map(r=>cols.map(c=>'"'+String(r[c]==null?'':r[c]).replace(/"/g,'""')+'"').join(',')));
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv;charset=utf-8'}));a.download='民生热榜观察台_'+VIEW+'.csv';a.click();};
const RAW=document.getElementById('payload').textContent;
function note(m){$('count').textContent=($('count').textContent||'')+(m?' ｜ '+m:'');}
async function check(manual){try{let r=await fetch(location.pathname+'?_='+Date.now(),{cache:'no-store'});if(!r.ok)r=await fetch(location.pathname,{cache:'no-store'});
  const t=await r.text();const m=t.match(/<script id="payload" type="application\/json">([\s\S]*?)<\/script>/);
  if(m&&m[1]!==RAW){note('发现新数据，正在刷新…');location.reload();return;}
  note(manual?'已是最新':'');}catch(e){note(manual?'本地文件模式，重载页面':'本地文件模式');if(manual)location.reload();}}
$('refresh').onclick=()=>check(true);
setInterval(()=>{if($('auto').checked&&!document.hidden)check(false);},30000);
render();
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser(description="融合看板生成器")
    ap.add_argument("--news", default="news_data.json")
    ap.add_argument("--hot-dir", default="hot_list_tracking")
    ap.add_argument("--out", default="民生热榜观察台.html")
    ap.add_argument("--threshold", type=float, default=LINK_THRESHOLD)
    ap.add_argument("--external", default="similar_external.jsonl",
                    help="库外候选池 JSONL（由定向检索追加，不要求入库）")
    ap.add_argument("--external-years", type=int, default=EXTERNAL_YEARS,
                    help="库外候选时间范围（近 N 年，默认 5）")
    a = ap.parse_args()
    r = build(a.news, Path(a.hot_dir), a.out, a.threshold, a.external, a.external_years)
    print("✓ 融合看板 → {} | 新闻 {} 条 · 短命热搜 {} 条（剔娱乐 {}）· 关联 {} 组 · {} 字节".format(
        r["out"], r["news"], r["hot"], r["ent_removed"], r["links"], r["bytes"]))


if __name__ == "__main__":
    main()
