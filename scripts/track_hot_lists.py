# -*- coding: utf-8 -*-
"""
热榜下撤跟踪器（social-news-radar 配套）

轮询百度 / 微博 / 抖音 / 知乎四个平台的公开热榜，记录每条词条的在榜时间序列，
找出「冲上热搜不到两个小时就下撤」的短命热搜。

用法（在工作区根目录运行）：
    python social-news-radar/scripts/track_hot_lists.py --once      # 抓一次并生成报告
    python social-news-radar/scripts/track_hot_lists.py --poll      # 只抓一次（供定时任务调用）
    python social-news-radar/scripts/track_hot_lists.py --report    # 只从历史生成报告
    python social-news-radar/scripts/track_hot_lists.py --loop 600  # 自身循环，每 600 秒一轮

产出（默认 hot_list_tracking/，报告写到工作区根目录）：
    snapshots.jsonl        每轮 4 个平台的榜单快照
    state.json             当前在榜词条的首次/末次出现与峰值排名
    episodes.jsonl         检测到的短命热搜事件
    热榜下撤观察.html       单文件离线报告看板

判定口径：轮询只能观测到「最后一次在榜」与「下一次发现已下榜」，因此
    在榜时长 ∈ [last_seen - first_seen, detected_at - first_seen]
用**上界** `detected_at - first_seen < 120 分钟` 判定「不到两小时就下撤」；
轮询间隔越短，上界越接近真实时长。某平台抓取失败时跳过该平台的状态更新，
避免把「没抓到」误判成「集体下撤」。

合规：仅访问公开榜单页/接口，单线程低频请求，不使用 Cookie、session 或登录态。
"""
import argparse
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "close",
}
SHORT_MINUTES = 120
PLATFORMS = ("百度", "微博", "抖音", "知乎")

# 娱乐新闻剔除：娱乐圈/明星/影视综艺/演出代言/粉丝文化类词条不属于观察目标。
# 配「社会问题信号豁免」，避免把「AI演员被罚」「艺人被处置」等争议报道误删。
ENT_MARKERS = (
    "明星", "艺人", "演员", "歌手", "偶像", "综艺", "选秀", "影视", "电影", "电视剧",
    "票房", "演唱会", "音乐节", "粉丝", "爱豆", "出道", "通告", "八卦", "恋情",
    "官宣", "分手", "红毯", "颁奖礼", "影帝", "影后", "导演", "制片", "剧组",
    "杀青", "定档", "上映", "新专辑", "单曲", "春晚", "跨年", "晚会", "剧照",
    "花絮", "片场", "客串", "代言人", "热播", "收视", "角色", "CP", "应援",
    "打榜", "超话", "星光大赏", "品牌之夜", "VIP之星", "乐享会", "银幕", "短剧",
    "春季赛大名单", "全球品牌代言", "共赴", "年度好物", "可可妆", "冬日主角", "村驴",
    # 影视剧综、电竞/游戏/二次元、品牌营销与玩梗投稿（热榜报告里的泛娱乐内容）
    "复联", "X战警", "名场面翻拍", "口碑崩", "有人夸有人懵", "新剧", "剧集",
    "大结局", "集彻底疯狂", "开播", "收官", "台长回应", "湖南台", "后会友期",
    "《潜伏》", "云初令", "此刻的生活", "带你回顾2026", "花少北复播", "联赛杯",
    "TEC训练赛", "零杀", "枪法", "青稚", "剑出鞘", "恩怨了谁笑",
    "提瓦特", "天理的神圣规划", "天钉", "白小纯", "变菜了", "唱首失控",
    "总有享法", "想吹空调找海尔", "服务代办", "好食光", "暖fufu",
    "承包整个冬天", "原创设计回来了", "轻享", "共赴智界", "品牌之夜",
    "突然觉得大家", "送礼物好实用", "开发不足1%", "街巷新景", "还能这么玩",
    "初体验", "喷到想逃离地球", "香晕了", "烟火气藏不住", "刺激感拉满",
    "把我拍成", "师从村驴", "有手就行", "申请加入年度", "感叹青稚",
    "银幕记忆", "播放量短剧", "全红婵是最省心", "保证：今晚一定早睡",
    # 电竞 / 游戏 / 二次元游戏话题
    "原神", "AG春季赛", "首发阵容", "做成游戏", "春季赛", "秋季赛",
    "电竞", "联赛", "KPL", "LPL", "王者荣耀", "英雄联盟", "崩铁",
    "绝区零", "抽卡", "段位", "上分", "开黑", "对局", "战队",
    # 娱乐补充：影视周边、剧集话题、玩梗投稿
    "复仇者联盟", "周边大赏", "云初楚翊", "幸福结算", "压轴出场",
    "帕梅拉",
    # 产品营销 / 商业发布：新车售价、产品新功能与亮相、企业宣传话题
    "问界新M7", "万元起", "售价28.98", "公布新功能", "首次亮相",
    "纯血豆包汽车", "猜手机密码", "用松花江真冰", "视频生成token",
    "称字节视频生成",
    # 体育赛事与文体人物采访/访谈
    "马刺", "骑士", "险胜", "客场", "主场", "NBA", "CBA", "比分",
    "绝杀", "加时", "点球", "积分榜", "夺冠", "决赛", "半决赛",
    "晋级", "淘汰赛", "球星", "球队", "球员", "奥运", "世界杯",
    "英超", "西甲", "中超", "体操", "跳水", "乒乓", "羽毛球",
    "滑雪", "运动员", "球迷", "赛后",
    "鲁豫", "张家齐", "专访", "访谈", "说哭了", "说笑了", "人物志",
    # 12-17 隔夜新上榜：汽车营销 / 明星软文 / 体育赛事 / 科技产品发布
    "极氪", "一汽大众", "荣威", "秦PLUS", "埃安", "纯电轿车", "超级纯电",
    "顶流云集", "松弛感", "拉满", "好通透", "水光修", "敷尔佳", "和成毅",
    "朱珠的", "蓝盈盈", "利物浦", "伯恩茅斯", "浓眉", "库里", "勇士", "老鹰",
    "猛龙", "陈梦", "孙颖莎", "浙BA", "刺激杯", "回归赛场", "潜在下家",
    "Seedance", "Gemini", "智能体", "杀死了比赛吗", "挡不住GPT",
    # 体育人物/赛事（防止「学生/工资」等民生词误保留体育八卦）
    "全红婵", "孙颖莎", "陈梦", "林高远", "赵心童", "C罗", "库里", "浓眉", "湖人",
    "勇士", "猛龙", "利物浦", "伯恩茅斯", "NBA", "CBA", "全锦赛", "季后赛", "常规赛",
    "夺冠", "争冠", "半决赛", "决赛", "进球", "绝杀", "点球", "助攻", "赛季",
    "球员", "球队", "球星", "教练称", "肘部受伤",
)
# 类别模式层：新品牌 / 新人名 / 新比分不必逐个枚举
ENT_PATTERNS = (
    r"\d+(?:\.\d+)?万起",          # 售价
    r"\d+比\d+",                  # 比分
    r"今日上市|正式上市|上市\d|全新上市",
    r"纯电轿车|超级纯电|新车型|车型上市",
    r"松弛感|氛围感|拉满|好通透|通透|顶流云集|开启.{0,6}time|水光修",
    r"赛事|赛场|缺阵|下家|止步.{0,6}赛|回归赛场|瞄准.{0,6}赛事|\bvs\b|\bVS\b",
    r"发布新版|正式发布|发布.{0,4}智能体|杀死了比赛吗|挡不住GPT|挡不住AI",
    r"光辉.{0,4}云集|品牌之夜.{0,4}云集",
)
ENT_EXEMPT = re.compile(
    r"(事故|纠纷|维权|调查|曝光|通报|回应|判决|获刑|刑拘|立案|遇难|身亡|死亡|失联|"
    r"诈骗|造假|违规|违法|投诉|举报|退款|赔偿|拒赔|虐待|欺凌|猥亵|走私|欠薪|讨薪|"
    r"争议|质疑|叫停|查处|处罚|整改|被指|涉嫌|反转|困境|网暴|偷拍|黑产|乱象|"
    r"猫腻|被坑|被骂|起诉|索赔|开庭|罚款|侵权|盗图|抄袭|退货|下架|禁言|封号|"
    r"道歉|致歉|被罚|威胁|处置|带货|虚假广告|套路|家暴|诉离婚|非亲生|赡养|"
    r"赠与|重伤|持刀|判刑|溺亡|发声|抢劫|劫匪|溺亡|成绩单|经济|试飞|暴雪|预警)"
)
# 明确属于娱乐产业的词不受「回应」等豁免词影响
ENT_FORCE = ("台长回应", "后会友期", "星光大赏", "品牌之夜")


# ── 白名单口径（v3 重构）：枚举黑名单追不上隔夜新词（成毅爆剧/赵心童零封/C罗千球/林高远全锦赛…），
#    改为「只有命中社会民生问题信号才保留」，其余一律剔除 ──
LIVELIHOOD_KEEP = (
    # 消费维权与欺诈
    "投诉", "维权", "退款", "赔偿", "拒赔", "索赔", "诈骗", "被骗", "骗局", "陷阱", "虚假",
    "造假", "超标", "不合格", "抽检", "过期", "变质", "异物", "假货", "退费", "押金", "预付",
    "跑路", "失联", "道歉", "网购", "免广告", "开机广告", "退货", "充电宝",
    # 劳动权益
    "欠薪", "发不出工资", "讨薪", "拖欠", "工资", "月薪", "社保", "加班", "裁员", "降薪",
    "工伤", "被罚", "罚款", "处罚", "处分",
    # 公共安全 / 事故 / 灾害
    "事故", "遇难", "身亡", "死亡", "溺亡", "坠亡", "坠楼", "火灾", "起火", "爆炸", "坍塌",
    "中毒", "伤亡", "受伤", "车祸", "溺水", "被埋", "获救", "救援", "地震", "灾情", "受灾", "预警",
    # 司法 / 问责
    "获刑", "判刑", "判决", "被判", "立案", "刑拘", "拘留", "起诉", "开庭", "庭审", "调查",
    "通报", "问责", "追责", "查处", "被查",
    # 医疗 / 健康风险（非科普）
    "医院", "医生", "患者", "护士", "新生儿", "疫苗", "医保", "药价", "误诊", "药品", "虐待", "护工",
    # 教育 / 校园
    "学校", "学生", "教师", "老师", "校园", "幼儿园", "校服", "学费", "家委会", "论文",
    # 住房 / 物业
    "物业", "业主", "小区", "违建", "拆迁", "强拆", "烂尾", "房租", "租房",
    # 食品 / 餐饮
    "猪肉", "红肠", "病猪", "抗生素", "添加剂", "外卖", "餐厅", "火锅", "卫生",
    # 价格 / 民生成本
    "涨价", "上涨", "收费", "养老金",
    # 弱势群体
    "老人", "低保", "残疾", "养老", "留守儿童", "农民工", "骑手", "外卖员",
    # 治理 / 制度
    "新规", "新国标", "监管", "整治", "整改", "叫停", "辟谣", "谣言",
)
# 强信号：命中即可保留，不受问句过滤影响
STRONG_KEEP = ("欠薪", "发不出工资", "讨薪", "月薪", "工资", "社保", "裁员", "降薪", "工伤",
               "维权", "投诉", "索赔", "获刑", "判刑", "身亡", "溺亡", "遇难", "死亡", "强拆",
               "虐待", "超标", "造假", "诈骗", "被骗", "陷阱", "地震", "事故", "火灾")
# 即便命中民生词也要剔除的噪声：科普建议、谣言求证、科技产品发布、财经行情、国际时政
NOISE_PATTERNS = (
    r"(医生|专家|营养师|院士|教授)(建议|推荐|提醒|支持|称|表示)",
    r"建议.{0,8}(多吃|少吃|别吃|每周|每天|睡前|洗澡|喝水|早睡)",
    r"谣言|辟谣|是真的吗|能信吗|科学吗",
    r"发布|上线|推出|首销|开售|销量|估值|股价|指数|收盘|涨幅|财报|融资|芯片|模型|"
    r"GPT|DeepSeek|OpenAI|Gemini|Sora|大模型|智能体|AI",
    r"关税|出口|制裁|峰会|G20|外交部|国防部|白宫|特朗普|普京|拜登|泽连斯基|以色列|伊朗|俄乌|乌克兰",
    r"香晕|馋哭|好吃到|太好吃|下饭|探店|美食测评|短剧|播放量|手搓",
)
DISCUSSION_RE = re.compile(
    r"[？?]|^(为什么|为何|如何|怎么|怎样|有哪些|你觉得|你怎么看|如何看待|能不能|会不会|是不是|如果|假如|哪个|什么)|"
    r"(是什么体验|什么感觉|值得吗|合理吗|过分吗|算不算|有用吗|有区别吗|是什么原理)"
)


def is_entertainment(title):
    """白名单口径：只有命中社会民生问题信号、且不是科普/科技/时政/问句的词条才保留。

    返回 True 表示「应剔除」。函数名保留以兼容既有调用点。
    """
    if any(k in title for k in ENT_FORCE):
        return True
    if any(re.search(p, title) for p in NOISE_PATTERNS):
        return True
    if any(k in title for k in ENT_MARKERS) or any(re.search(p, title) for p in ENT_PATTERNS):
        return True
    if any(k in title for k in STRONG_KEEP):
        return False
    if DISCUSSION_RE.search(title):
        return True
    return not any(k in title for k in LIVELIHOOD_KEEP)


def now():
    return datetime.now(TZ)


def iso(dt):
    return dt.isoformat(timespec="seconds")


def fetch(url, referer=None, timeout=10):
    h = dict(HEADERS)
    if referer:
        h["Referer"] = referer
    with urllib.request.urlopen(urllib.request.Request(url, headers=h),
                                timeout=timeout, context=CTX) as r:
        return r.read(600000).decode("utf-8", "ignore")


def clean(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", s)).strip()


def num(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def norm(title):
    """归一化词条，避免标点/话题标记差异造成同一词条被算成两条。"""
    return re.sub(r"[\s#＃【】\[\]“”\"'：:·・,，。.!！?？|/\\-]", "", title).lower()


def parse_baidu():
    s = fetch("https://top.baidu.com/board?tab=realtime")
    m = re.search(r"<!--s-data:(.*?)-->", s, re.S)
    if not m:
        raise RuntimeError("百度榜单未找到 s-data")
    j = json.loads(m.group(1))
    cards = j.get("data", {}).get("cards", [])
    rows = []
    for card in cards:
        for it in (card.get("content") or []) + (card.get("topContent") or []):
            w = it.get("word") or it.get("query") or ""
            if w:
                rows.append((len(rows) + 1, clean(w), num(it.get("hotScore")),
                             it.get("url") or it.get("appUrl") or ""))
    return rows[:50]


def parse_weibo():
    j = json.loads(fetch("https://weibo.com/ajax/side/hotSearch",
                         referer="https://weibo.com/"))
    if j.get("ok") != 1:
        raise RuntimeError("微博接口 ok != 1")
    rows = []
    for it in j.get("data", {}).get("realtime", []):
        w = it.get("note") or (it.get("word_scheme") or "").strip("#")
        if w:
            rows.append((len(rows) + 1, clean(w), num(it.get("num")),
                         "https://s.weibo.com/weibo?q=" + urllib.parse.quote(str(w))))
    return rows[:50]


def parse_douyin():
    j = json.loads(fetch("https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/"))
    rows = []
    for it in j.get("word_list", []):
        w = it.get("word") or ""
        if w:
            rows.append((len(rows) + 1, clean(w), num(it.get("hot_value")),
                         "https://www.douyin.com/search/" + urllib.parse.quote(str(w))))
    return rows[:50]


def parse_zhihu():
    # 知乎官方热榜 API 需授权，改用 tophub.today 的「知乎热榜」公开节点
    s = fetch("https://tophub.today/n/mproPpoq6O")
    body = s[s.find("<tbody"):]
    rows = []
    for m in re.finditer(
            r'<a[^>]+href="(https://www\.zhihu\.com/question/[^"]+)"[^>]*itemid="\d+"[^>]*>(.*?)</a>',
            body, re.S):
        w = clean(m.group(2))
        if w and norm(w) not in {norm(r[1]) for r in rows}:
            rows.append((len(rows) + 1, w, 0, m.group(1)))
    return rows[:50]


PARSERS = {"百度": parse_baidu, "微博": parse_weibo,
           "抖音": parse_douyin, "知乎": parse_zhihu}


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def append_jsonl(path, rows):
    with open(path, "a", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


REENTRY_GRACE_MIN = 60  # 同词条 60 分钟内重新上榜视为连续在榜，不另计一次


def _minutes(a, b):
    from datetime import datetime as _dt
    return (_dt.fromisoformat(b) - _dt.fromisoformat(a)).total_seconds() / 60


def merge_episodes(episodes, gap_min=REENTRY_GRACE_MIN, short_minutes=SHORT_MINUTES):
    """按「平台 + 词条」合并，输出一个词条一行。

    榜单只取前 50 条，词条在 50 名附近抖动会掉出再回来；原样展示会出现同一词条的
    重复行，并把连续在榜拆成多次「短命热搜」。这里先按 60 分钟间隔切成在榜段，
    再合并成一条记录：times = 在榜几次（含中途掉出后回来），
    duration_upper_min = 单次最短的在榜上界，duration_max_min = 单次最长。
    """
    groups = {}
    for e in episodes:
        groups.setdefault((e["platform"], e["title"]), []).append(e)
    out = []
    for (platform, title), rows in groups.items():
        rows.sort(key=lambda x: x["first_seen"])
        stints = []
        for r in rows:
            if stints and _minutes(stints[-1]["detected_at"], r["first_seen"]) <= gap_min:
                cur = stints[-1]
                cur["last_seen"] = max(cur["last_seen"], r["last_seen"])
                cur["detected_at"] = max(cur["detected_at"], r["detected_at"])
                cur["peak_rank"] = min(cur["peak_rank"], r["peak_rank"])
                cur["peak_hot"] = max(cur["peak_hot"] or 0, r["peak_hot"] or 0)
            else:
                stints.append({"first_seen": r["first_seen"], "last_seen": r["last_seen"],
                               "detected_at": r["detected_at"], "peak_rank": r["peak_rank"],
                               "peak_hot": r["peak_hot"], "url": r.get("url", "")})
        for st in stints:
            st["duration_upper_min"] = round(_minutes(st["first_seen"], st["detected_at"]), 1)
            st["duration_lower_min"] = round(_minutes(st["first_seen"], st["last_seen"]), 1)
        if not any(st["duration_upper_min"] < short_minutes for st in stints):
            continue  # 每次都在榜超过阈值，不算短命热搜
        out.append({
            "platform": platform, "title": title, "times": len(stints),
            "first_seen": min(st["first_seen"] for st in stints),
            "last_seen": max(st["last_seen"] for st in stints),
            "detected_at": max(st["detected_at"] for st in stints),
            "duration_upper_min": min(st["duration_upper_min"] for st in stints),
            "duration_max_min": max(st["duration_upper_min"] for st in stints),
            "duration_lower_min": min(st["duration_lower_min"] for st in stints),
            "peak_rank": min(st["peak_rank"] for st in stints),
            "peak_hot": max((st["peak_hot"] or 0) for st in stints),
            "url": next((st["url"] for st in stints if st["url"]), ""),
            "stints": stints,
        })
    return sorted(out, key=lambda x: (x["duration_upper_min"], x["detected_at"]))


def poll(out):
    ts = now()
    snapshots, ok = [], {}
    for p in PLATFORMS:
        try:
            items = PARSERS[p]()
            if not items:
                raise RuntimeError("空榜单")
            ok[p] = True
            snapshots.append({
                "ts": iso(ts), "platform": p, "status": "ok", "count": len(items),
                "items": [{"rank": r, "title": t, "hot": h, "url": u}
                          for r, t, h, u in items],
            })
            print("  {} {:>2} 条".format(p, len(items)))
        except Exception as e:
            ok[p] = False
            snapshots.append({"ts": iso(ts), "platform": p, "status": "error",
                              "error": type(e).__name__ + ": " + str(e)[:100]})
            print("  {} 抓取失败：{}".format(p, str(e)[:80]))
        time.sleep(0.8)
    append_jsonl(out / "snapshots.jsonl", snapshots)

    state = load_json(out / "state.json", {})
    existing = set()
    episodes = []
    for snap in snapshots:
        if snap["status"] != "ok":
            continue  # 失败平台不做状态对比，避免误判集体下撤
        p = snap["platform"]
        for it in snap["items"]:
            key = p + "|" + norm(it["title"])
            existing.add(key)
            cur = state.get(key)
            if not cur:
                state[key] = {
                    "platform": p, "title": it["title"],
                    "first_seen": snap["ts"], "last_seen": snap["ts"],
                    "peak_rank": it["rank"], "peak_hot": it["hot"], "url": it["url"],
                }
            else:
                cur["last_seen"] = snap["ts"]
                cur["peak_rank"] = min(cur["peak_rank"], it["rank"])
                cur["peak_hot"] = max(cur["peak_hot"] or 0, it["hot"] or 0)
                cur["title"] = it["title"]
    # 消失判定（仅限本轮抓取成功的平台）
    okp = {s["platform"] for s in snapshots if s["status"] == "ok"}
    for key in list(state.keys()):
        if key in existing:
            continue
        cur = state.pop(key)
        if cur["platform"] not in okp:
            continue
        first = datetime.fromisoformat(cur["first_seen"])
        last = datetime.fromisoformat(cur["last_seen"])
        upper = (ts - first).total_seconds() / 60
        lower = (last - first).total_seconds() / 60
        if upper < SHORT_MINUTES:
            episodes.append({
                "platform": cur["platform"], "title": cur["title"],
                "first_seen": cur["first_seen"], "last_seen": cur["last_seen"],
                "detected_at": iso(ts), "duration_upper_min": round(upper, 1),
                "duration_lower_min": round(lower, 1),
                "peak_rank": cur["peak_rank"], "peak_hot": cur["peak_hot"],
                "url": cur.get("url", ""),
            })
    if episodes:
        append_jsonl(out / "episodes.jsonl", episodes)
    with open(out / "state.json", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    print("本轮 {} | 当前在榜 {} 条 | 新检出短命热搜 {} 条".format(
        iso(ts), len(state), len(episodes)))
    return snapshots, state, episodes


def read_jsonl(path):
    rows = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
    except OSError:
        pass
    return rows


def report(out, html_path, include_ent=False):
    snaps = read_jsonl(out / "snapshots.jsonl")
    all_episodes = read_jsonl(out / "episodes.jsonl")
    ent_removed = sum(1 for e in all_episodes if is_entertainment(e["title"]))
    episodes = all_episodes if include_ent else [
        e for e in all_episodes if not is_entertainment(e["title"])]
    raw_count = len(episodes)
    episodes = merge_episodes(episodes)
    state = load_json(out / "state.json", {})
    last = {}
    for s in snaps:
        last[s["platform"]] = s
    polls = len({s["ts"] for s in snaps})
    tss = sorted({s["ts"] for s in snaps})
    span = (tss[0][:16].replace("T", " ") + " ~ " + tss[-1][:16].replace("T", " ")) if tss else "—"
    byp = {}
    for e in episodes:
        byp[e["platform"]] = byp.get(e["platform"], 0) + 1
    ep_sorted = sorted(episodes, key=lambda x: x.get("detected_at", ""), reverse=True)
    rows_html = "\n".join(
        '<tr data-p="{p}"><td>{p}</td><td class="t">{title}</td><td>{fs}</td><td>{ls}</td>'
        '<td>{dt}</td><td class="dur">{du}</td><td>{dl}</td><td>{rk}</td><td>{hot}</td></tr>'.format(
            p=html.escape(e["platform"]),
            title=('<a href="{}" target="_blank" rel="noopener">{}</a>'.format(
                html.escape(e.get("url", "")), html.escape(e["title"]))
                if e.get("url") else html.escape(e["title"])),
            fs=html.escape(e["first_seen"][11:19]), ls=html.escape(e["last_seen"][11:19]),
            dt=html.escape(e["detected_at"][:16].replace("T", " ")),
            du=html.escape(str(e["duration_upper_min"])),
            dl=html.escape(str(e["duration_lower_min"])),
            rk=html.escape(str(e["peak_rank"])),
            hot=html.escape(str(e["peak_hot"] or "—")))
        for e in ep_sorted)
    plat_html = "\n".join(
        '<div class="stat"><b>{}</b><span>{} · {}</span></div>'.format(
            ("OK " + str(last[p]["count"]) if p in last and last[p]["status"] == "ok" else "ERR"),
            p, (last[p].get("ts", "")[:16].replace("T", " ") if p in last else "尚未抓取"))
        for p in PLATFORMS)
    doc = HTML_TEMPLATE
    doc = (doc.replace("__GENERATED__", iso(now()).replace("T", " ")[:19])
              .replace("__POLLS__", str(polls))
              .replace("__SPAN__", html.escape(span))
              .replace("__ONLIST__", str(len(state)))
              .replace("__SHORT__", str(len(episodes)))
              .replace("__ENT__", "0" if include_ent else str(ent_removed))
              .replace("__BYPLAT__", html.escape(" · ".join(
                  "{}={}".format(k, byp.get(k, 0)) for k in PLATFORMS)))
              .replace("__PLATFORM_STATS__", plat_html)
              .replace("__ROWS__", rows_html or
                       '<tr><td colspan="9" class="empty">尚无短命热搜记录，继续轮询后会自动出现</td></tr>'))
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(doc)
    print("报告 →", html_path, "| 轮询", polls, "轮 | 短命热搜", len(episodes), "条（原始记录", raw_count, "）")
    # 同步刷新融合看板（民生新闻 + 热榜下撤），失败不阻断热榜报告
    try:
        import importlib
        # 每轮重建前 reload 依赖模块：改词表 / 改匹配逻辑后无需手动重启轮询
        importlib.reload(importlib.import_module("collect_news"))
        ub = importlib.reload(importlib.import_module("build_unified_dashboard"))
        r = ub.build("news_data.json", out, "民生热榜观察台.html")
        print("  融合页 → {} | 新闻 {} 条".format(r["out"], r["news"]))
    except Exception as e:
        print("  融合页未更新：", str(e)[:80])
    # 每次重建后自动跑黄金集校验并留存趋势，risky_rate 超门槛即提示（不阻断页面）
    try:
        import subprocess
        from pathlib import Path as _P
        val = _P(__file__).resolve().parent / "validate_similar.py"
        r = subprocess.run([sys.executable, str(val), "--json", "--strict"],
                           capture_output=True, text=True, timeout=60)
        m = json.loads(r.stdout)
        risky = m.get("risky_rate")
        gate = "block" if risky is not None and risky > 0.25 else "ok"
        append_jsonl(out / "validation_trend.jsonl", [{
            "ts": iso(now()), "passed": m.get("passed"), "failed": m.get("failed"),
            "coverage": m.get("coverage"), "not_ingested_rate": m.get("not_ingested_rate"),
            "evidence_hit_rate": m.get("evidence_hit_rate"), "risky_rate": risky,
            "recommendation_pairs": m.get("recommendation_pairs"), "gate": gate,
        }])
        if gate == "block":
            print("  验收警告：risky_rate {} 超过发布门槛 0.25".format(risky))
    except Exception as e:
        print("  自动验收未完成：", str(e)[:80])


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>热榜下撤观察 · 短命热搜</title>
<style>
:root{--bg:#f6f8fc;--card:#fff;--line:#e3e9f5;--text:#1e2738;--muted:#7b8798;--blue:#2f5fe0;--red:#d64545;--orange:#e08a2f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 20px 60px}
header h1{font-size:23px;margin:0 0 6px}.sub{color:var(--muted);font-size:12px;margin-bottom:18px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.stat b{display:block;font-size:24px;line-height:1.3;color:var(--blue)}
.stat span{color:var(--muted);font-size:12px}
.kpi{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:16px}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
select,input[type=text]{border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:13px;background:#fff;color:var(--text)}
input[type=text]{flex:1;min-width:220px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--muted);font-size:12px;font-weight:600;background:#fafbfe}
td.t{min-width:260px}td.t a{color:var(--text);text-decoration:none}td.t a:hover{color:var(--blue)}
td.dur{color:var(--red);font-weight:700}
tr:hover{background:#fafbff}.empty{text-align:center;color:var(--muted);padding:30px}
.note{background:#fbfcff;color:var(--muted);font-size:12px;line-height:1.9}
code{background:#eef2fb;border-radius:4px;padding:1px 5px;color:var(--blue)}
</style></head>
<body><div class="wrap">
<header><h1>热榜下撤观察 · 短命热搜</h1>
<div class="sub">跟踪百度 / 微博 / 抖音 / 知乎热榜，找出「冲上热搜不到 2 小时就下撤」的词条｜生成于 __GENERATED__｜观察区间 __SPAN__｜已轮询 __POLLS__ 轮｜平台分布 __BYPLAT__</div></header>
<div class="kpi">
  <div class="stat"><b>__SHORT__</b><span>短命热搜累计（上界 &lt; 120 分钟）</span></div>
  <div class="stat"><b>__ONLIST__</b><span>当前在榜词条（状态表）</span></div>
  <div class="stat"><b>__ENT__</b><span>已剔除非民生词条（累计）</span></div>
  <div class="stat"><b>__POLLS__</b><span>已完成轮询轮次</span></div>
</div>
<div class="stats">__PLATFORM_STATS__</div>
<div class="panel"><div class="toolbar">
  <select id="fPlat"><option value="">全部平台</option><option>百度</option><option>微博</option><option>抖音</option><option>知乎</option></select>
  <input type="text" id="q" placeholder="搜索词条…">
  <span id="count" style="color:var(--muted);font-size:12px"></span>
</div></div>
<div class="panel" style="padding:0;overflow-x:auto">
<table id="tbl"><thead><tr><th>平台</th><th>词条</th><th>首次在榜</th><th>末次在榜</th><th>下撤检测</th><th>在榜上界(分)</th><th>在榜下界(分)</th><th>峰值排名</th><th>峰值热度</th></tr></thead>
<tbody>__ROWS__</tbody></table></div>
<div class="panel note">
<b>剔除口径（白名单）</b>：报告只保留命中社会民生问题信号的词条（消费维权、劳动权益、公共安全、司法问责、医疗、教育、住房、食品、价格、弱势群体、治理制度等），<b>其余一律剔除</b>——娱乐、体育赛事、汽车营销、科技产品发布、时政国际、生活科普与问句讨论都不再依赖逐词枚举，隔夜新出现的人名/品牌/赛事也能覆盖。即便命中民生词，科普建议、谣言求证、科技发布、国际时政与问句也会剔除；命中强信号（欠薪、维权、获刑、溺亡、强拆、造假等）则保留。用 <code>--include-ent</code> 可查看全量。<br>
<b>判定口径</b>：轮询只能观测「最后一次在榜」与「下一次发现已下榜」，故在榜时长落在
[末次在榜 − 首次在榜, 下撤检测 − 首次在榜] 区间内。以<b>上界 &lt; 120 分钟</b>判定「不到两小时下撤」；
轮询间隔越短，上界越接近真实时长。某平台抓取失败时跳过该轮状态对比，避免把「没抓到」误判为集体下撤。<br>
<b>数据来源</b>：百度 <code>top.baidu.com/board?tab=realtime</code>（s-data 内嵌 JSON）、
微博 <code>weibo.com/ajax/side/hotSearch</code>、抖音 <code>iesdouyin.com ... billboard/word</code>、
知乎经 <code>tophub.today</code> 知乎热榜节点（官方 API 需授权）。仅访问公开榜单，单线程低频，不使用 Cookie / session / 登录态。<br>
<b>运行</b>：<code>python social-news-radar/scripts/track_hot_lists.py --once</code> 抓一次并出报告；
<code>--loop 600</code> 每 10 分钟自动轮询；也可用定时任务每 10 分钟调用 <code>--poll</code>，再按需 <code>--report</code>。
</div>
</div>
<script>
const P=document.getElementById('fPlat'),Q=document.getElementById('q');
function render(){
  const p=P.value,q=Q.value.trim().toLowerCase();
  const rows=[...document.querySelectorAll('#tbl tbody tr')];
  let n=0;
  rows.forEach(r=>{
    if(!r.dataset.p){r.style.display=q?'none':'';n+=(!q)?1:0;return;}
    const ok=(!p||r.dataset.p===p)&&(!q||r.textContent.toLowerCase().includes(q));
    r.style.display=ok?'':'none';if(ok)n++;
  });
  document.getElementById('count').textContent='共 '+n+' 条';
}
P.addEventListener('change',render);Q.addEventListener('input',render);render();
</script>
</body></html>
"""


def main():
    ap = argparse.ArgumentParser(description="热榜下撤跟踪器")
    ap.add_argument("--out", default="hot_list_tracking", help="时序数据目录")
    ap.add_argument("--html", default="热榜下撤观察.html", help="报告 HTML 路径")
    ap.add_argument("--once", action="store_true", help="抓一次并生成报告")
    ap.add_argument("--poll", action="store_true", help="只抓一次")
    ap.add_argument("--report", action="store_true", help="只生成报告")
    ap.add_argument("--loop", type=int, default=0, metavar="SECONDS",
                    help="循环轮询间隔秒数，如 600")
    ap.add_argument("--include-ent", action="store_true",
                    help="报告中包含娱乐词条（默认剔除）")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    html_path = Path(args.html)
    if args.loop:
        print("循环模式：每 {} 秒轮询一次，Ctrl+C 结束".format(args.loop))
        while True:
            try:
                poll(out)
                report(out, html_path, args.include_ent)
            except Exception as e:
                print("本轮异常：", str(e)[:100])
            time.sleep(args.loop)
    elif args.report and not args.once:
        report(out, html_path, args.include_ent)
    else:
        poll(out)
        if not args.poll or args.once:
            report(out, html_path, args.include_ent)


if __name__ == "__main__":
    sys.exit(main())
