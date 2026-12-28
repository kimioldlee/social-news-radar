# -*- coding: utf-8 -*-
"""
中国社会民生新闻采集 + 可视化看板（WorkBuddy Skill: social-news-radar）

用法：
    python scripts/collect_news.py --out <输出目录>              抓取并重建看板与 CSV
    python scripts/collect_news.py --out <目录> --no-fetch       只重建，不联网
    python scripts/collect_news.py --out <目录> --init           用模板重置数据文件

产出（全部写入 --out 目录，不污染技能包内部）：
    news_data.json               单一数据源（示例样本 + 实时抓取 + 源/关键词/渠道配置）
    社会民生新闻样本.csv          UTF-8 BOM，Excel 可直接打开
    社会民生新闻抓取看板.html     单文件离线看板，双击即可浏览

依赖：仅 Python 标准库。源与关键词配置在 assets/news_data.template.json，
各站点解析规则见 references/sources.md。

说明：
    - 采集走各站公开的栏目页 / RSS，带完整浏览器头、单线程限速（每源间隔 1.2 秒）。
    - 失败源自动跳过并在控制台提示，不影响其它源。
    - 遵守目标站点的 robots 协议与版权声明，仅用于选题浏览与合规的低频采集。
"""
import argparse
import csv
import difflib
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.request
import shutil
from urllib.parse import urlparse
from datetime import datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_FILE = os.path.join(SKILL_DIR, "assets", "news_data.template.json")
# 搜索式召回真值清单：Agent 定向检索得到的可靠直链，落盘后可复现、可审计
SEARCH_TARGETS_FILE = os.path.join(SKILL_DIR, "assets", "search_targets.jsonl")

# 输出目录默认当前工作目录，可用 --out 覆盖；绝不把结果写进技能包内部
DATA_FILE, CSV_FILE, HTML_FILE = "", "", ""


def configure_output(out_dir):
    global DATA_FILE, CSV_FILE, HTML_FILE
    os.makedirs(out_dir, exist_ok=True)
    DATA_FILE = os.path.join(out_dir, "news_data.json")
    CSV_FILE = os.path.join(out_dir, "社会民生新闻样本.csv")
    HTML_FILE = os.path.join(out_dir, "社会民生新闻抓取看板.html")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Connection": "close",
}
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def fetch(url, timeout=15, retry=1):
    for attempt in range(retry + 1):
        try:
            hdr = dict(HEADERS)
            parsed = urlparse(url)
            hdr["Referer"] = "{}://{}/".format(parsed.scheme, parsed.netloc)
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
                raw = resp.read()
            for enc in ("utf-8", "gb18030"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "ignore")
        except Exception as exc:
            if attempt >= retry:
                print("  ! 抓取失败 {} ({})".format(url, str(exc)[:60]))
                return ""
            time.sleep(1.5)
    return ""


def clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


TODAY = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

# 列表页常把「来源 + 日期 + 阅读量」塞在同一个 <a> 里，统一从这些元信息处截断
META_RE = re.compile(
    r"\s+(?:封面新闻|沸点|极目新闻|上游新闻|九派新闻|新华社|人民日报|央视新闻|央视网|大皖新闻|潮新闻)?\s*"
    r"(?:\d{4}-\d{2}-\d{2}|\d{2}-\d{2}|\d+(?:\.\d+)?万|\d+(?:天|小时|分钟)前|\d+图|昨天|前天|今天).*$"
)


def clean_title(inner):
    """把 <a> 内部文本还原成干净标题，剥离尾部来源/时间/阅读量等噪音。"""
    text = html.unescape(re.sub(r"<[^>]+>", " ", inner or ""))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    m = META_RE.search(text)
    if m:
        text = text[:m.start()]
    # 列表页常在标题后直接跟转载来源，形如「… 澎湃新闻、河南财经政法大学」
    text = re.sub(
        r"\s+[\u4e00-\u9fa5]{2,10}(?:[、，,][\u4e00-\u9fa5]{2,12}){1,3}\s*$", "", text
    )
    text = re.sub(
        r"\s+(?:法治|新闻|沸点|热点|评论|世相|封面新闻|上游新闻|极目新闻|九派新闻|"
        r"央视新闻客户端|央视新闻|新华社|人民日报|澎湃新闻|扬子晚报|经视直播|"
        r"大皖新闻|潮新闻|荔枝新闻|封面深镜|1818黄金眼|封面新闻|沸点)\s*$",
        "", text,
    )
    return text.strip()


# 社会民生聚焦：排除政务通知 / 政策发布 / 会议部署 / 机构宣传类稿件。
# HARD 命中即排除；SOFT 命中但标题里没有任何具体人物时才排除（避免误删人物报道）。
FOCUS_HARD = (
    "习近平", "总书记", "中全会", "学习贯彻", "重要讲话", "会见", "致电", "复信",
    "政治局", "国务院", "发文", "印发", "出台", "条例", "草案", "常务会议",
    "召开会议", "工作专班", "挂牌督办", "举一反三", "宣传周", "拉开帷幕", "启动仪式",
    "亮相", "获授", "授予", "送达", "开幕", "揭牌", "表彰", "评选", "逝世", "秋招",
    "正式落地", "专项计划", "专项规划", "征求意见", "集中整治", "排查隐患", "部署",
    "联合发文", "新图景", "正式实施", "典型案例", "公布一批", "新规", "施行", "立法",
    "南极", "COP31", "气候承诺", "能源转型", "遣返", "国家版权局", "扫黄打非",
    "分享经验", "执法案例", "粉尘涉爆", "南极考察", "这些新规", "自2027年",
    "辟谣工作室", "鱼鳞云", "地震云", "气象部门",
    "G20", "泽连斯基", "自卫队", "右倾化", "弹道导弹", "领导人峰会",
    # 药企 / 产品获批类商业稿（常伪装成「惠及患者」的民生新闻）
    "正式纳入", "纳入新版医保目录", "惠及中重度", "原研创新成果", "加速惠及",
    "注射液）",
)
FOCUS_SOFT = ("活动", "会议", "发布", "通知", "方案", "规划", "措施", "政策", "走进校园", "开展")
FOCUS_PEOPLE = (
    "男子", "女子", "老人", "学生", "家长", "患者", "家属", "消费者", "商家", "商户",
    "骑手", "教师", "患儿", "小伙", "大爷", "婆婆", "硕士", "大学生", "工人",
    "农民工", "受害者", "嫌疑人", "孩子", "市民", "村民", "护士", "医生", "民警",
    "司机", "摊主", "游客", "乘客", "博主", "网友", "毕业生", "主播", "班主任",
    "当事人", "住户", "居民", "孕妇", "学子", "老板", "工人", "员工",
    "顾客", "游客", "会员", "司机", "家属",
)
# 暖闻 / 校园趣闻 / 健康科普：都是软内容，不属于「社会民生强相关事件报道」。
# 只作用于 form=栏目更新 的兜底稿，避免误伤深度调查 / 舆论监督等正式报道。
FOCUS_FLUFF = (
    # 暖闻、机构宣传、表彰
    "暖侬心", "生命通道", "护送", "平安就医", "风华正茂", "青春之力", "守护每一颗心",
    "以热血之名", "见义勇为", "暖心事", "致敬", "好人好事", "千里驰援",
    # 校园趣闻、校园软新闻
    "花样游泳", "零基础学", "拿下4枚金牌", "吐火术", "非遗登台", "惊艳全场",
    "苦练千次", "国旗下", "滑翔班", "思政课", "校史", "推迟上学时间",
    "让孩子多睡会", "美人鱼", "健身学舞", "为演好",
    "出圈", "义卖", "市集", "社团", "文创", "英雄馆", "一门课", "课程展示", "纹样",
    "遗嘱", "市盈率", "打新", "涨停", "股息率", "保研成功", "秘籍", "复合增长",
    # 健康科普、养生警示
    "专家提醒", "刷短视频超", "注意力被反复重塑", "课业拖延", "隔夜菜", "肝脏抽出",
    "脓液", "医生谈", "久坐加班", "血栓风险", "肺栓塞", "血脂高", "自己开药",
    "险丧命", "肝功能", "科普",
    # 政务动态 / 国际 / 广告软文 / 医疗宣传 / 暖闻（2026-11-11 定向检索后补充）
    "康复师提醒", "医生：", "紧急提醒", "脑梗", "偏瘫", "透析", "急性肾衰",
    "前列腺", "微创", "角膜溃疡", "泪囊炎", "致盲", "腿痛", "中医透压", "肩膀痛",
    "床旁肾替代", "化解顽疾", "独自进藏", "AI答不出", "流利英文", "获关注",
    "用行动回答", "归还", "失主", "自我感动", "圆老母亲", "心愿", "手搓",
    "体验卡", "刑法课", "进博会", "警情", "融媒问政", "世界地质遗产",
    "新能源汽车销量", "国台办", "两岸同胞", "中期选举", "共和党", "快速升温",
    "雨雪天气", "高标准农田", "丰收根基", "运-20", "人民空军", "机长",
    "微短剧", "离岸信托", "征税", "草原火", "边境线", "智造局", "游戏工坊",
    "新赛季", "冠名", "跨界", "携手共创", "同心共赢", "三十而立", "新变革",
    "售卖机制", "赛事", "有何奥秘",
    # 医疗宣传 / 健康奇观 / 社区活动 / 户外救援
    "医生提醒", "交感神经", "顽固失眠", "口腔癌", "菜花样肿物", "槟榔",
    "飞虫钻进", "滴油", "夜不能寐", "医学禁区", "豆腐心", "W术式", "首创",
    "世界性难题", "网脱", "老花", "抢回光明", "多学科联手", "高反", "支帐篷",
    "驴友", "职工技能竞赛", "邻里街坊", "手艺好不好", "家门口",
    # 11-13 新抓到的医疗奇观 / 财经咨询 / 校园宣传 / 科普辟谣
    "自体肾移植", "肾动脉", "子宫托", "保守治疗解难题", "腿痒脚麻", "高血糖",
    "生吞", "蛇胆", "寄生虫", "扎针", "血直往外喷", "静脉曲张", "皮肤病",
    "罕见病男孩", "解难题", "黄金又跌", "短线投资者", "长线看好", "专家：",
    "全国一等奖", "国宝", "小IP", "辟谣工作室", "鱼鳞云", "地震云", "气象部门",
    # 11-17 新抓到的政务动态 / 校园宣传 / 医疗暖闻 / 财经咨询
    "八项规定", "网络调查问卷", "获奖励", "机关食堂", "联合国糖尿病日",
    "专家呼吁", "研究证实", "脑白质", "供电局", "学术年会", "研学",
    "暖心盲盒", "盲盒", "数说", "留学生用镜头", "技能节", "练身手",
    "多彩校园生活", "中医实操课", "圈粉", "班主任岗", "金牌木艺", "毫厘之争",
    "回忆录", "病逝患者", "丧亲之痛", "生日惊喜", "命悬一线", "脱险",
    "煮茶", "灭炭", "小情侣", "排尿异常", "尿潴留", "坚韧人生",
    "金价", "银价", "囤黄金",
    # 极目·健康栏目的病例宣传稿
    "未查眼底", "视力降至", "红斑丘疹", "奇痒难耐", "元凶竟是", "白肺",
    "血氧", "灌满", "罕见肺病", "CT特殊纹理", "青光眼", "小发作",
    "险失明", "七旬婆婆", "耽误三年", "秋冬高发",
    # 11-18 新抓到的医疗宣传 / 健康警示 / 校园软闻 / 景区营销
    "飞秒激光", "三焦点晶体", "重拾清晰", "助力重拾", "视物模糊",
    "肉毒中毒", "真空包装", "安全袋", "查冰箱", "网购鸡翅",
    "人人有赛道", "田径苗子", "从全体学生", "不愿交心", "当面说一句",
    "大学的社交", "社交真的很难", "与猴合影", "常驻打卡点", "悟空遇猴孙",
    "怕辐射", "拖到肺癌", "呈年轻化",
    "误食后如何急救", "引发中毒", "打把小伞", "堵住心脏漏洞",
    "频繁头晕", "泰康医疗",
    # 11-25 联网抓取后的政务/人物宣传、健康提醒与趣闻
    "感谢信", "致广大市民", "盛情礼迎", "护航学生出行", "未佩戴头盔",
    "麻疹疫情反弹", "中疾控", "保持警惕", "举报破坏鸟类", "最高奖励",
    "飞天之路", "奔赴星辰", "斩获一金一铜", "奔赴新疆莎车", "站得很稳",
    "实战大考", "急救队伍", "产教融合基地", "银杏叶", "做时装",
    "韩国AI作弊", "高考作弊举报悬赏", "分你一半", "割一半肝",
    # 11-19 新抓到的暖闻 / 机构宣传 / 校园软闻 / 健康奇观 / 萌宠趣闻
    "合力救援", "公益活动", "心系骑手", "小针刀", "中医针刀",
    "俱乐部改革", "一站式学生社区", "中文说唱", "文化桥", "知翰奖",
    "十佳优秀教师", "数理知识改造校园", "胃石", "吃柿子",
    "被当成流浪猫", "做了绝育",
    "穿袜子睡觉", "入睡快", "多睡32分钟", "医生建议最近",
    "分期晶体植入", "摘镜难", "双眼度数相差", "育人阵地",
    "搬进宿舍楼", "五育组合拳",
    # 12-16 更新后的暖闻 / 机构宣传 / 健康科普 / 政务成果 / 国际与军队宣传
    "金盾网络纠纷调解中心", "防滑利器", "冰爪卖爆", "切勿心存侥幸",
    "财产全留给邻居", "护士上门", "上门为特殊患者", "防跌倒趣味训练",
    "志愿守护暖人心", "保障患者就医之路", "绿色通道", "停课不停学",
    "快检课堂", "泪洒展厅", "温暖短信", "搀扶老人", "帮老人抬推车",
    "泥巴、冰渣", "原研新药", "胰腺癌", "防患未", "警惕这些行为", "晕碳",
    "夯实责任", "守好出行", "穿透表象", "定性问题探析", "通胀升温",
    "购房意愿", "耶路撒冷", "专家解读", "压实生产经营单位", "湾区社保通",
    "调查失业率", "拧紧工业水污染", "中国式现代化之道", "镶钻假肢",
    "改进调研作风", "练兵提", "AI考官", "坚实屏障", "带500份餐食",
    "全覆盖排查", "名寄宿学生无伤亡",
    # 12-28 抽检发现：景区/商家优惠营销稿，因「游客」被 FOCUS_KEEP 放行
    "福利来袭", "第一波福利", "元素优惠", "将推出", "免票", "免费游玩",
    "专属优惠", "限时折扣", "属羊游客免费", "免费领",
)

# 「栏目更新」兜底稿的正向准入特征：没有具体人物、事件或结构性问题的稿一律不要
FOCUS_KEEP = (
    "男子", "女子", "老人", "学生被", "学生遭", "学生家长", "学生投诉", "学生受伤", "家长", "患者", "家属", "消费者", "商家",
    "商户", "骑手", "教师", "患儿", "小伙", "大爷", "婆婆", "硕士", "大学生",
    "工人", "农民工", "受害者", "嫌疑人", "孩子", "市民", "村民", "护士",
    "医生", "民警", "司机", "摊主", "游客", "乘客", "博主", "网友", "毕业生",
    "主播", "班主任", "当事人", "住户", "居民", "孕妇", "老板",
    "员工", "顾客", "会员", "父子", "兄妹", "遇难", "死亡", "受伤", "致死",
    "致残", "遭", "被骗", "退款", "维权", "索赔", "失联", "被困", "暗访",
    "曝光", "起底", "诈骗", "跑路", "中毒", "火灾", "事故", "纠纷", "投诉",
    "举报", "调查", "追踪", "判刑", "获刑", "被判", "查处", "立案", "骚扰",
    "抢救", "送医", "坠", "撞", "拖欠", "讨薪", "退费", "过期", "污染",
    "虚假", "伤残", "失踪", "被抓", "起诉", "判决", "赔偿", "遇害", "猝死",
    "损毁", "伤人", "调包", "退差价", "骗保", "薅羊毛", "灰色", "监管",
    "乱象", "套路", "困境", "难题", "折射", "追问", "问责", "缺位", "漏洞",
    "争议", "叫停", "被罚", "违规", "违法", "刑责", "追责", "埋尸", "警惕",
    "违规宣传", "罚款", "伪造",
    # 公共空间占用 / 消防隐患类结构性问题：无具体人物但确属民生治理争议，
    # 「栏目更新」兜底稿需放行（定向检索落地「楼道堆物屡禁不止」时发现漏接）
    "堆物", "屡禁不止", "消防通道", "疏散通道", "占道", "堵塞",
    "专项巡察", "安全隐患", "联合执法", "拒不清理",
    # 平台处置/热搜相关争议稿：避免「栏目更新」兜底时被正向白名单误删
    "热搜", "撤热搜", "撤搜", "词条", "删帖", "控评", "限流", "屏蔽",
    "禁言", "话题被撤", "平台通报", "舆情", "下架",
)
# 「典型案例 / 公布一批 / 执法案例」既用于政务宣传，也用于监管通报。仅当标题同时
# 含下面这些具体违法事实词时才放行，避免为了接住监督稿而把宣传稿整体放进 FOCUS_HARD。
REGULATORY_CASE_MARKERS = (
    "违法广告", "违法违规", "罚没", "查处", "行政处罚", "被罚", "通报批评",
    "弄虚作假", "篡改原始", "伪造记录", "虚假检测", "出具虚假", "数据造假",
    "超标排放", "偷排", "立案调查", "责令整改", "停业整顿",
)
FOCUS_ENABLED = True
FRESH_MODE = False  # --fresh 时丢弃历史 crawled，仅保留本次抓取结果

# 网信办《互联网新闻信息服务单位许可信息》中央互联网站名单（193 家）
# 作为「中央级」判定的权威依据；区县级媒体名称特征由 news_data.json 的 media_policy 配置。
REGISTRY_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets", "cac_media_registry.json",
)


def _load_central_registry():
    names, domains = set(), set()
    try:
        with open(REGISTRY_FILE, encoding="utf-8") as f:
            for row in json.load(f).get("central_websites", []):
                if row.get("name"):
                    names.add(row["name"])
                for d in row.get("domains", []):
                    domains.add(re.sub(r"^www\.", "", d.lower()))
    except (OSError, ValueError):
        pass
    return names, domains


CENTRAL_NAMES, CENTRAL_DOMAINS = _load_central_registry()


def _load_other_platforms():
    """国家网信办许可的「其他互联网新闻信息服务单位」互联网站（27 家）。"""
    names = set()
    try:
        with open(REGISTRY_FILE, encoding="utf-8") as f:
            block = json.load(f).get("other_websites", {})
        for row in block.get("items", []):
            if row.get("name"):
                names.add(row["name"])
    except (OSError, ValueError):
        pass
    return names


OTHER_PLATFORM_NAMES = _load_other_platforms()
DEFAULT_COUNTY_MARKERS = ("融媒体中心", "融媒", "新闻网", "广播电视台", "传媒中心",
                          "发布", "政府网", "广电", "日报", "视听", "在线")
# 网信办 193 家名单记的是「网站/服务名称」，稿件里的媒体名常是机构名或栏目名，
# 需用别名子串补齐，否则「工人日报」「央视《焦点访谈》」「中国记协」会被判成省级。
DEFAULT_CENTRAL_ALIASES = ("人民日报", "新华社", "新华网", "人民网", "央视",
                           "央视网", "中央广播电视总台", "中国之声", "焦点访谈",
                           "每周质量报告", "工人日报", "中工网", "中国网",
                           "中国新闻网", "中国记协", "光明网", "中国新闻周刊",
                           "国际在线", "中国日报网", "中国青年网", "中国经济网",
                           "环球网", "中国网信网", "央广网", "求是网", "中国军网")
DEFAULT_PROVINCIAL_MARKERS = ("人民日报", "新华社", "新华网", "央视", "中国新闻",
                              "工人日报", "中工网", "中国网", "中国记协", "日报",
                              "晚报", "晨报", "商报", "新闻网", "广播电视台", "卫视",
                              "澎湃", "封面", "上游", "极目", "九派", "界面",
                              "新京报", "红星", "大象", "海报", "南方", "光明网",
                              "中国新闻周刊", "周刊", "杂志")


def media_level(name, url="", policy=None):
    """按网信办许可名单 + 名称特征判定媒体级别：中央 / 省级 / 地市级 / 区县级 / 其他。"""
    p = policy or {}
    n, u = name or "", (url or "").lower()
    county = p.get("county_markers") or DEFAULT_COUNTY_MARKERS
    provincial = p.get("provincial_markers") or DEFAULT_PROVINCIAL_MARKERS
    aliases = p.get("central_aliases") or DEFAULT_CENTRAL_ALIASES
    if (n in CENTRAL_NAMES or any(d in u for d in CENTRAL_DOMAINS)
            or any(a in n for a in aliases)):
        return "中央"
    # 国家网信办许可、申请主体非中央新闻单位的平台（新浪、腾讯网、今日头条、知乎等）
    # 只按媒体名称判定，不看转载 URL，避免把省级媒体转载到这些平台的稿改判级别
    if any(plat in n for plat in OTHER_PLATFORM_NAMES):
        return "国家许可平台"
    # 各省许可名单里大量「XX市融媒体中心」其实是县级市（如万宁市、琼海市、东方市），
    # 名称不含「区/县」。所有融媒体中心统一按区县级处理，避免这类基层融媒漏过过滤。
    if ("融媒体中心" in n or "融媒" in n) or (
        re.search(r"[区县]", n) and any(k in n for k in county)
    ):
        return "区县级"
    if "市" in n and any(k in n for k in provincial):
        return "地市级"
    if any(k in n for k in provincial):
        return "省级"
    return "其他"


def is_allowed_media(x, policy=None):
    """区县级媒体默认不纳入（filter_county_level=false 可关闭）。"""
    p = policy or {}
    if not p.get("filter_county_level", True):
        return True
    return media_level(x.get("media", ""), x.get("url", ""), p) != "区县级"


# 正面报道剔除：表彰/成果/宣传/暖闻/政策成效类稿件不是目标。
# 用「问题信号豁免」保护「看似正面实为争议」的报道（如含报警、造谣、骗局、追讨等）。
POSITIVE_MARKERS = (
    "惠及", "点赞", "获赞", "致敬", "暖心", "温情", "温暖", "善举", "见义勇为",
    "表彰", "荣获", "获评", "先进典型", "示范", "经验做法", "带来的启示", "成功转型",
    "成效显著", "圆满", "顺利", "护航", "守护", "助力", "赋能", "好评如潮",
    "感谢信", "感动", "挺身而出", "伸出援手", "送温暖", "励志", "圆梦", "点灯",
    "站上讲台", "全覆盖", "零事故", "总体稳定", "稳中向好", "创新高", "走深走实",
    "夯实", "深化新时代", "爱心接力", "关爱进行到底", "安全平稳", "连增",
    "范围不断扩大", "有望逐步扩大", "协同是改革关键", "释放哪些信号",
    "看好创新药", "持续拓展", "人民时评", "治理精度", "精细治理", "牵头制定",
    "一签多行", "参保人数", "基金预付", "预付927", "将关爱进行到底",
    "赞不绝口", "意向书100%", "投票“说了算”", "8分钟救2命", "成功告破",
    "打通医保", "医保商保", "罕见病用药进医保", "医保医疗协同",
    "打通进销存", "全链条可溯",
)
POSITIVE_EXEMPT = re.compile(
    r"(事故|纠纷|维权|调查|曝光|通报|回应|判决|获刑|刑拘|立案|遇难|身亡|死亡|失联|"
    r"诈骗|骗局|造假|违规|违法|污染|隐患|投诉|举报|退款|赔偿|拒赔|虐待|欺凌|猥亵|"
    r"走私|拖欠|欠薪|讨薪|争议|质疑|叫停|查处|处罚|整改|责令|查封|停课|停产|召回|"
    r"过期|中毒|坠楼|车祸|火灾|坍塌|溺水|性侵|拐卖|家暴|被指|涉嫌|反转|困境|"
    r"被坑|被骂|网暴|偷拍|黑产|乱象|猫腻|内幕|真相|被淹|被诉|被撞|被罚|被查|"
    r"被拘|被判|起诉|索赔|开庭|上诉|改判|无罪|罚款|驱赶|清退|扰民|违建|涨价|"
    r"断供|烂尾|退房|井喷|起火|溢流|工伤|赡养|抚养|退费|押金|定损|骚扰|搜救|"
    r"伤亡|受伤|受损|泄漏|失信|限高|破产|倒闭|跑路|侵占|克扣|截留|挪用|歧视|"
    r"不公|推诿|求助|造谣|报警|发回重审|追讨|免试|合同无效|打掉|被抓|跳河|"
    r"自责|别让|谨防|争论|降薪|提案|每天在校|升学竞速|不能成为|透支|谨防)"
)


def is_positive_report(x):
    """正面/成果/宣传/暖闻类报道：命中正面特征且无问题信号时返回 True。"""
    t = x.get("title", "")
    return any(k in t for k in POSITIVE_MARKERS) and not POSITIVE_EXEMPT.search(t)


# 娱乐新闻剔除：演艺圈/明星/影视综艺/粉丝文化类不是目标；
# 社会问题信号豁免层保护「AI演员被罚」「艺人被处置」「家暴诉离婚」等争议稿。
ENTERTAINMENT_MARKERS = (
    "明星", "艺人", "演员", "歌手", "偶像", "综艺", "选秀", "影视", "电影", "电视剧",
    "票房", "演唱会", "音乐节", "粉丝", "爱豆", "出道", "通告", "八卦", "恋情",
    "官宣", "分手", "红毯", "颁奖礼", "影帝", "影后", "导演", "制片", "剧组",
    "杀青", "定档", "上映", "新专辑", "单曲", "春晚", "跨年", "晚会", "剧照",
    "花絮", "片场", "客串", "代言人", "热播", "收视", "角色", "应援", "打榜",
    "超话", "星光大赏", "品牌之夜", "乐享会", "银幕", "短剧",
    "旧照曝光", "隔代遗传", "配置曝光", "机模曝光", "父子旧照",
)
ENTERTAINMENT_EXEMPT = re.compile(
    r"(事故|纠纷|维权|调查|曝光|通报|回应|判决|获刑|刑拘|立案|遇难|身亡|死亡|失联|"
    r"诈骗|造假|违规|违法|投诉|举报|退款|赔偿|拒赔|虐待|欺凌|猥亵|走私|欠薪|讨薪|"
    r"争议|质疑|叫停|查处|处罚|整改|被指|涉嫌|反转|困境|网暴|偷拍|黑产|乱象|"
    r"猫腻|起诉|索赔|开庭|罚款|侵权|盗图|抄袭|退货|下架|禁言|封号|道歉|致歉|"
    r"被罚|威胁|处置|带货|虚假广告|套路|家暴|诉离婚|非亲生|赡养|赠与|重伤|持刀|"
    r"判刑|溺亡|发声|抢劫|劫匪|国台办|陆委会)"
)


ENT_FORCE = ("旧照曝光", "隔代遗传", "配置曝光", "机模曝光", "父子旧照", "近况曝光",
             "生图曝光", "被偶遇", "现身机场")


# 产品/车型发布稿：以「官图/谍照/配置/上市」等发布结构词识别，不再逐词追新车型
PRODUCT_PROMO_MARKERS = ("官图", "量产版", "官宣图", "谍照", "实拍图", "申报图", "机模曝光",
                         "配置曝光", "车型曝光", "万元起", "正式上市", "开启预售", "首发亮相",
                         "售价公布", "新车上市", "发布会亮相")
PRODUCT_PROMO_EXEMPT = ("事故", "召回", "处罚", "投诉", "维权", "调查", "违规", "违法", "虚假",
                        "争议", "质疑", "涨价", "收费", "回应", "通报", "网友", "记者", "实测",
                        "患者", "落地", "治理", "查处", "立案", "诈骗", "起火", "自燃", "缺陷")


def is_product_promo(x):
    t = x.get("title", "")
    return any(k in t for k in PRODUCT_PROMO_MARKERS) and not any(k in t for k in PRODUCT_PROMO_EXEMPT)


# 纯统计数据发布稿（「前11月职工医保缴费收入增长6.9%」）不是事件报道：
# 只有数字与同比，没有具体人物、事件或争议。用结构判定而非逐词枚举，
# 并复用 POSITIVE_EXEMPT 的问题信号豁免，保护「基金被挪用」「缴费纠纷」等真监督稿。
STATS_RELEASE_RE = re.compile(
    r"(?:前\d+月|前\d+季度|上半年|全年|同比|累计).{0,24}"
    r"(?:缴费收入|基金收入|参保人数|参保规模|收支|结余|总量).{0,12}(?:增长|下降|达|为)\s*\d"
    r"|(?:缴费收入|基金收入|参保人数|参保规模).{0,12}(?:增长|同比|达)\s*\d"
    r"|增长\d+(?:\.\d+)?%"
)


def is_stats_release(x):
    t = x.get("title", "")
    return bool(STATS_RELEASE_RE.search(t)) and not POSITIVE_EXEMPT.search(t)


def is_entertainment_news(x):
    t = x.get("title", "")
    # 强娱乐/营销词不受「曝光」等通用豁免词保护，否则八卦与机型曝光会绕过剔除
    if any(k in t for k in ENT_FORCE):
        return True
    return any(k in t for k in ENTERTAINMENT_MARKERS) and not ENTERTAINMENT_EXEMPT.search(t)


# 「新规」本身是政策发布词，但带回应/争议/具体人群的「新规」稿是民生制度落地报道（如「民航局回应：充电宝上飞机新规将留合理过渡期」）
FOCUS_HARD_EXEMPT = ("回应", "答问", "争议", "质疑", "吐槽", "投诉", "维权", "过渡期",
                     "追问", "困境", "难题", "遇难", "身亡", "事故")


def is_social_focus(x):
    """判定是否为社会民生强相关的事件报道；政务通知、正面报道、娱乐新闻与软内容返回 False。"""
    if not FOCUS_ENABLED:
        return True
    t = x.get("title", "")
    if len(t.strip()) < 8 or t.strip().startswith("-->"):
        return False  # 列表页残留的导航/栏目碎片，不是稿件标题
    # 列表页标题被截断的碎片（如「违规交易电力！波及五大发电集团，...」）不是完整稿件
    if t.rstrip().endswith(("...", "…", "，...")) and len(t) < 60:
        return False
    if is_positive_report(x):
        return False
    if is_stats_release(x):
        return False
    if is_entertainment_news(x):
        return False
    if is_product_promo(x):
        return False
    if any(k in t for k in FOCUS_HARD):
        # 「典型案例 / 公布一批」也用于政务宣传，但监管通报类（违法广告、处罚、罚没、查处）
        # 属民生监督报道，应放行；其余仍按原口径排除。
        case_exempt = any(k in t for k in REGULATORY_CASE_MARKERS)
        if not case_exempt and not ("新规" in t and (any(k in t for k in FOCUS_HARD_EXEMPT) or any(k in t for k in FOCUS_PEOPLE))):
            return False
    if any(k in t for k in FOCUS_SOFT) and not any(k in t for k in FOCUS_PEOPLE):
        return False
    if x.get("form") == "栏目更新":
        if any(k in t for k in FOCUS_FLUFF):
            return False
        # 兜底稿必须带具体人物、事件或结构性问题，否则只是资讯/宣传/软文
        if not any(k in t for k in FOCUS_KEEP):
            return False
    return True


# 报道形态自动归类：按标题特征顺序匹配，越具体的规则越靠前
FORM_RULES = [
    ("评论", ("马上评", "锐评", "时评", "社论", "零度时评", "言短意长", "评丨", "评｜",
              "热点快评", "封面评论", "极目锐评", "评论员", "岂能明目张胆")),
    ("舆论监督", ("暗访", "起底", "曝光", "乱象", "黑产", "揭秘", "卧底", "彻查", "查处",
                "涉嫌", "记者调查", "调查丨", "调查｜", "调查|", "围猎", "猫腻", "被查实",
                "诈骗", "跑路", "白干", "甩客", "提级调查", "被查扣")),
    ("深度调查", ("深度", "追踪", "调查报告", "纪实", "记者手记", "弦外", "探访", "对话",
                "回访", "复盘", "访谈", "背后的", "疑云")),
    ("通报回应", ("通报", "回应", "情况说明", "致歉", "辟谣", "澄清", "公告", "声明",
                "发布", "被抓获", "已被依法控制")),
    ("个案维权", ("维权", "索赔", "退款", "获刑", "判刑", "判决", "赔偿", "被判", "起诉",
                "申诉", "立案", "刑拘", "拘留", "处罚", "调查组", "投诉", "封禁",
                "预存", "讨薪", "救助", "开庭", "二审开庭", "上诉", "改判",
                "无罪", "发回重审", "争议焦点")),
    ("政策服务", ("政策", "规划", "部署", "出台", "措施", "通知", "医保", "补贴", "发文",
                "条例", "办法", "方案", "印发", "六部门", "卫健委", "草案", "专项计划",
                "常务会议", "排查隐患", "正式落地", "征求意见", "草案拟二审")),
]


def classify_form(title):
    """按标题关键词给实时抓取稿打形态标签；无命中时落到「栏目更新」兜底。"""
    for form, keywords in FORM_RULES:
        if any(k in title for k in keywords):
            return form
    return "栏目更新"


def date_from_relative(text):
    """把「N天前 / N小时前 / 昨天 / MM-DD / YYYY-MM-DD」换算成发布日期。

    各站列表页常用相对时间；无法判断时返回空，由调用方回退到抓取日。
    """
    text = text or ""
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    m = re.search(r"(\d+)\s*天前", text)
    if m:
        return (datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=int(m.group(1)))).strftime("%Y-%m-%d")
    if "昨天" in text or "昨日" in text:
        return (datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    if re.search(r"\d+\s*(?:小时|分钟)前|今天", text):
        return TODAY
    m = re.search(r"(?<!\d)(\d{2})-(\d{2})(?!\d)", text)
    if m:
        mm, dd = int(m.group(1)), int(m.group(2))
        year = int(TODAY[:4])
        if mm > int(TODAY[5:7]):
            year -= 1
        try:
            return datetime(year, mm, dd).strftime("%Y-%m-%d")
        except ValueError:
            return ""
    return ""


def make_item(source, title, url, date="", note=""):
    """统一构造一条抓取结果，供各站点 parser 复用。"""
    title = clean_title(title)
    if not title or len(title) < 8 or not re.search(r"[\u4e00-\u9fa5]", title):
        return None
    if len(title) > 88:
        title = title[:88] + "…"
    return {
        "date": date or TODAY,
        "date_source": "published" if date else "fetch_day",
        "media": source.get("media", source.get("name", "")),
        "type": source.get("media_type", "融媒"),
        "column": source.get("column", ""),
        "title": title,
        "form": classify_form(title),
        "topics": match_topics(title),
        "url": url,
        "note": note or ("实时抓取自 " + source.get("name", "")),
        "bucket": "实时抓取",
        "source": source.get("name", ""),
    }


def parse_thepaper(body, source):
    """澎湃栏目页为服务端渲染，标题与 newsDetail 链接可直接提取。

    页面内嵌 JSON-LD ListItem，含每篇稿的 datePublished；优先用它做真实发布日期，
    不再用抓取当天冒充发布时间（否则同一篇稿每次重跑日期都会滚动）。
    """
    date_map = {}
    for block in re.findall(r'\{"@type":"ListItem".*?\}', body, re.S):
        u = re.search(r'"url"\s*:\s*"([^"]+newsDetail_forward_\d+)"', block)
        dp = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})', block)
        if u and dp:
            date_map[u.group(1)] = dp.group(1)
    items = []
    pairs = re.findall(
        r'href="(/newsDetail_forward_\d+)"[^>]*>\s*(?:<[^>]+>\s*)*([^<]{6,120})',
        body,
    )
    seen = set()
    for path, title in pairs:
        title = clean(title)
        url = "https://www.thepaper.cn" + path
        if not title or url in seen:
            continue
        seen.add(url)
        published = date_map.get(url, "")
        items.append({
            "date": published or TODAY,
            "date_source": "published" if published else "fetch_day",
            "media": "澎湃新闻",
            "type": "融媒",
            "column": source.get("column", ""),
            "title": title,
            "form": "栏目更新",
            "topics": match_topics(title),
            "url": url,
            "note": "实时抓取自 " + source.get("name", ""),
            "bucket": "实时抓取",
            "source": source.get("name", ""),
        })
    return items


def parse_rss(body, source):
    items = []
    for block in re.findall(r"<item>(.*?)</item>", body, re.S):
        def tag(name):
            m = re.search(r"<" + name + r"[^>]*>(.*?)</" + name + r">", block, re.S)
            if not m:
                return ""
            v = m.group(1).strip()
            if v.startswith("<![CDATA[") and v.endswith("]]>"):
                v = v[9:-3]
            return clean(v)
        title, link, pub = tag("title"), tag("link"), tag("pubDate")
        if not title or not link:
            continue
        date = pub[:10] if re.match(r"\d{4}-\d{2}-\d{2}", pub) else ""
        items.append({
            "date": date,
            "media": "人民网",
            "type": "官媒",
            "column": source.get("column", ""),
            "title": title,
            "form": "栏目更新",
            "topics": match_topics(title),
            "url": link,
            "note": "RSS 抓取自 " + source.get("name", ""),
            "bucket": "实时抓取",
            "source": source.get("name", ""),
        })
    return items


def parse_homepage(body, source):
    """通用兜底：提取页面中的中文长标题链接。规则宽松，结果仅供浏览。"""
    items = []
    pairs = re.findall(r'href="(https?://[^"]+)"[^>]*>\s*([^<]{12,80})\s*<', body)
    seen = set()
    for url, title in pairs:
        title = clean(title)
        if url in seen or not re.search(r"[\u4e00-\u9fa5]{8,}", title):
            continue
        seen.add(url)
        items.append({
            "date": datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d"),
            "media": source.get("name", ""),
            "type": "融媒",
            "column": source.get("column", ""),
            "title": title,
            "form": "栏目更新",
            "topics": match_topics(title),
            "url": url,
            "note": "首页链接抓取，需人工复核",
            "bucket": "实时抓取",
            "source": source.get("name", ""),
        })
    return items[:25]


def parse_thecover(body, source):
    """封面新闻：首页与 getSubjectById 专题页均为服务端渲染，稿件链接 /news/<加密ID>。

    注意 ID 内可能含 / + %2B == 等字符，必须原样拼接，不能 urlencode 或去斜杠。
    """
    items, seen = [], set()
    pat = r'href="(/news/[^"]+)"[^>]*>(.*?)</a>'
    for path, inner in re.findall(pat, body, re.S):
        if path.startswith("/news//"):
            path = "/news/" + path[7:]   # 部分专题页 ID 前多了一个斜杠
        url = "https://www.thecover.cn" + path
        if url in seen:
            continue
        # 专题页把「封面新闻 26天前 9.3万」「封面新闻 08-31 8.8万」塞在同一个 <a> 里
        published = date_from_relative(inner)
        it = make_item(source, inner, url, date=published)
        if it:
            seen.add(url)
            items.append(it)
    return items


def parse_cqcb(body, source):
    """上游新闻：/channel/<id>.html 为服务端渲染，稿件 URL 自带 YYYY-MM-DD。"""
    items, seen = [], set()
    pat = r'href="(/news/\d+/(\d{4}-\d{2}-\d{2})/\d+\.html)"[^>]*>(.*?)</a>'
    for path, date, inner in re.findall(pat, body, re.S):
        url = "https://www.cqcb.com" + path
        if url in seen:
            continue
        it = make_item(source, inner, url, date=date)
        if it:
            seen.add(url)
            items.append(it)
    return items


def parse_ctdsb(body, source):
    """极目新闻：/c<id>.html 栏目页为服务端渲染，稿件路径 /c<id>_<YYYYMM>/<id>.html。"""
    items, seen = [], set()
    pat = r'href="(/(?:c\d+_(\d{6})|t\d+)/\d+\.html)"[^>]*>(.*?)</a>'
    for path, ym, inner in re.findall(pat, body, re.S):
        url = "https://www.ctdsb.net" + path
        if url in seen:
            continue
        note = "实时抓取自 " + source.get("name", "")
        if ym:
            note += "（栏目月份 {}；页面未给发布日期，沿用首次抓取日）".format(ym)
        it = make_item(source, inner, url, note=note)
        if it:
            seen.add(url)
            items.append(it)
    return items


def parse_jiupai_sina(body, source):
    """九派新闻：官网 www.jiupainews.com 是 React 内容后台（所有路径返回同一空壳，
    无面向读者的公开列表页），因此改用其官方微博在新浪新闻的聚合页，条目为
    <a class="post-link"> + <div class="post-text"> + <div class="time">。
    """
    items, seen = [], set()
    pat = r'<a class="post-link" href="(/news/detail/\d+\.html)">(.*?)</a>'
    for path, block in re.findall(pat, body, re.S):
        url = "https://sina.cn" + path
        if url in seen:
            continue
        tm = re.search(r'<div class="time">(\d{4}-\d{2}-\d{2})', block)
        date = tm.group(1) if tm else TODAY
        tx = re.search(r'<div class="post-text">(.*?)</div>', block, re.S)
        if not tx:
            continue
        text = re.sub(r"^(?:#[^#]{2,40}#\s*)+", "", clean_title(tx.group(1))).strip()
        if text.startswith("【") and "】" in text:
            head = text[1:text.index("】")].replace("#", "").strip()
            rest = re.sub(
                r"^(?:#[^#]{2,40}#\s*)+", "", text[text.index("】") + 1:].strip()
            ).strip()
            text = head + ("｜" + rest[:38] if rest else "")
        it = make_item(
            source, text, url, date=date,
            note="九派新闻官方微博（新浪新闻聚合页）；官网为 React SPA，无公开列表页",
        )
        if it:
            seen.add(url)
            items.append(it)
    return items


def parse_link_list(body, source):
    """通用列表页 parser：按 url_filter 抽稿件链接，标题交 clean_title 清洗。

    拓展来源时只需在 news_data.json 配置 link_pattern / url_filter / base /
    date_from_url / media / column，不必再写站点专用函数。
    """
    pat = source.get("link_pattern", r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>')
    url_re = re.compile(source.get("url_filter", r".+"))
    title_re = re.compile(source["title_include"]) if source.get("title_include") else None
    title_ban = re.compile(source["title_exclude"]) if source.get("title_exclude") else None
    max_len = source.get("title_max_len", 70)
    base = source.get("base", "")
    date_pat = source.get("date_from_url")
    items, seen = [], set()
    for match in re.finditer(pat, body, re.S):
        href, inner = match.group(1), match.group(2)
        if not url_re.search(href):
            continue
        # 界面 / 新京报把「1天前」「5小时前」放在卡片里 <a> 之后，取邻近文本换算
        tail = re.sub(r"<[^>]+>", " ", body[match.end():match.end() + 260])
        url = href if href.startswith("http") else base + href
        title = clean_title(inner)
        if not title or len(title) < 8:
            continue
        # 部分列表页把「标题 + 摘要 + [全文]」塞进同一个 <a>，只取纯标题
        if re.search(r"\[全文\]|阅读全文|\[详情\]", title) or len(title) > max_len:
            continue
        if title_re and not title_re.search(title):
            continue
        if title_ban and title_ban.search(title):
            continue
        date = ""
        if date_pat:
            m = re.search(date_pat, href)
            if m and len(m.groups()) >= 3:
                # URL 里的数字段未必是日期（栏目/ID 也会形似 /2026-12/57/），必须校验
                try:
                    yy, mm, dd = (int(m.group(i)) for i in (1, 2, 3))
                    datetime(yy, mm, dd)
                    date = "{:04d}-{:02d}-{:02d}".format(yy, mm, dd)
                except (ValueError, TypeError):
                    date = ""
        if not date:
            date = date_from_relative(tail)
        # 名单批量源多从首页取链接，URL/邻近文本常无发布日期；如实标注，避免被当成当日发布
        note = ""
        if source.get("note_suffix") and not date:
            note = "实时抓取自 {}｜{}".format(source.get("name", ""), source["note_suffix"])
        it = make_item(source, title, url, date=date, note=note)
        if it and url not in seen:
            seen.add(url)
            items.append(it)
    return items


PARSERS = {
    "thepaper": parse_thepaper,
    "rss": parse_rss,
    "homepage": parse_homepage,
    "thecover": parse_thecover,
    "cqcb": parse_cqcb,
    "ctdsb": parse_ctdsb,
    "jiupai_sina": parse_jiupai_sina,
    "link_list": parse_link_list,
}


def match_topics(title):
    hits = []
    for group, words in KEYWORDS.items():
        if any(w in title for w in words):
            hits.append(group)
    return hits


def normalize_topics(x):
    """把主题标签统一到 keywords 的类别级分组，消除「用血紧张」这类事件级碎标签。

    精选样本早期是人工自由标（76 种），实时抓取是关键词组名；两套体系混在
    看板标签区会形成只对应一两条稿的孤立标签。统一用「标题 + 原始标签」
    重新匹配 6 大类，原始细标签保留在 tags_raw 便于追溯。
    """
    raw = x.get("topics", [])
    # 类别名本身不能当匹配文本，否则旧标签会自证命中（如组名里的「弱势」）
    fine = [t for t in raw if t not in KEYWORDS]
    text = x.get("title", "") + " " + " ".join(fine) + " " + " ".join(x.get("tags_raw", []))
    return match_topics(text)


WINDOW_DAYS = 30


def window_cutoff(days=None):
    """近 N 天的起始日期（含当天）；days<=0 表示不设时间窗。"""
    n = WINDOW_DAYS if days is None else days
    if not n or n <= 0:
        return ""
    return (datetime.now(timezone(timedelta(hours=8))) - timedelta(days=n)).strftime("%Y-%m-%d")


def within_window(item, cutoff):
    """无日期的条目保留；有日期则必须不早于窗口起点。"""
    return not cutoff or not item.get("date") or item["date"] >= cutoff


def norm_title(title):
    """去掉标点后取前 18 字，用于跨源同题去模糊去重。"""
    return re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", title)[:18]


DEDUP_THRESHOLD = 0.48
ANCHOR_FLOOR = 0.28

# 微博「警情通报」类模板串会让不同事件看起来很像，含这些标记的公共子串不算实体锚点
TEMPLATE_MARKERS = (
    "公安局", "警情通报", "发布警情", "接报辖区", "2026年", "11月", "时许",
    "央视新闻", "新华社客户端",
)


def longest_common_substring(a, b):
    m = difflib.SequenceMatcher(None, a, b).find_longest_match(0, len(a), 0, len(b))
    return a[m.a:m.a + m.size]


def strong_anchor(a, b):
    """两条标题共享的具体实体串（地名 / 机构 / 事件对象），用于低相似度同题判定。"""
    lcs = longest_common_substring(norm_full(a), norm_full(b))
    if len(lcs) < 3 or any(m in lcs for m in TEMPLATE_MARKERS):
        return ""
    return lcs


def norm_full(title):
    return re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9]", "", title or "")


def title_bigrams(title):
    s = norm_full(title)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity_from_grams(A, B):
    """字符 bigram 的 Jaccard 与重叠系数取较大者；重叠系数能抓住「短标题被长标题包住」。"""
    if not A or not B:
        return 0.0
    jaccard = len(A & B) / len(A | B)
    overlap = len(A & B) / min(len(A), len(B))
    return max(jaccard, overlap * 0.85)


def date_gap(a, b):
    try:
        da = datetime.strptime(a.get("date", ""), "%Y-%m-%d")
        db = datetime.strptime(b.get("date", ""), "%Y-%m-%d")
        return abs((da - db).days)
    except (ValueError, TypeError):
        return None


def is_duplicate(a, b, A, B, threshold):
    # 标题完全一致：跨批次、跨日期无条件合并
    if norm_full(a["title"]) == norm_full(b["title"]):
        return True
    gap = date_gap(a, b)
    if gap is not None and gap > 1:
        return False
    score = similarity_from_grams(A, B)
    if score >= threshold:
        return True
    # 中相似度：同一事件的不同侧面（人数进展 / 救治情况 / 追责通报）字面差异很大，
    # 靠共享的具体实体子串兜底；模板串（如「公安局发布警情通报…」）不算锚点
    if score >= ANCHOR_FLOOR and strong_anchor(a["title"], b["title"]):
        return True
    return False


def dedup_items(items, threshold):
    """事件级去重：并查集聚类，每簇保留一条主稿，其余聚合为主稿的同题报道列表。

    保留优先级：精选样本 > 官媒 > 其它；同级取日期更新、标题信息更全的一条。
    """
    if threshold <= 0 or len(items) < 2:
        return items, 0
    grams = [title_bigrams(x["title"]) for x in items]
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if is_duplicate(items[i], items[j], grams[i], grams[j], threshold):
                union(i, j)

    clusters = {}
    for i in range(len(items)):
        clusters.setdefault(find(i), []).append(i)

    kept, removed = [], 0
    for idxs in clusters.values():
        best = max(idxs, key=lambda i: (
            items[i].get("bucket") == "精选样本",
            items[i].get("type") == "官媒",
            items[i].get("date", ""),
            len(re.findall(r"\d+", items[i].get("title", ""))),  # 含数字多的通常是更新、更全的进展稿
            len(items[i].get("title", "")),
        ))
        main = dict(items[best])
        others = [items[i] for i in idxs if i != best]
        if others:
            medias = list(dict.fromkeys(
                x.get("media", "") for x in others if x.get("media")))
            main["dup_count"] = len(others)
            main["dup_media"] = medias
            main["dup_urls"] = [
                {"media": x.get("media", ""), "title": x.get("title", ""), "url": x.get("url", "")}
                for x in others
            ][:6]
            tail = "同题另有 {} 家媒体报道：{}".format(len(others), "、".join(medias[:5]))
            # 累积历史后主稿可能已带旧的同题说明，先剥掉再追加，避免重复堆叠
            base_note = re.sub(r"｜同题另有 \d+ 家媒体报道：.*$", "", main.get("note", "") or "")
            main["note"] = (base_note + "｜" + tail).strip("｜")
        kept.append(main)
        removed += len(others)
    return kept, removed


def crawl(data, days, max_per_source):
    fresh = []
    media_policy = data.get("media_policy", {})
    cutoff = (datetime.strptime(TODAY, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    # 页面未提供发布时间时，沿用同一 URL 首次抓取时记录的日期，防止重跑把日期滚动到今天
    old_dates = {x["url"]: x["date"] for x in data.get("crawled", [])
                 if x.get("url") and x.get("date")}
    legacy = {"thepaper_list": "thepaper", "rss": "rss", "homepage": "homepage"}
    for src in data.get("sources", []):
        if not src.get("enabled"):
            continue
        kind = src.get("parser") or legacy.get(src.get("type"), "homepage")
        parser = PARSERS.get(kind, parse_homepage)
        print("→ 抓取 {} [{}]".format(src["name"], kind))
        # 名单批量源是跨域轻量探测，用短超时、不重试，避免个别站点拖慢整轮
        light = bool(src.get("light"))
        url = src["url"].replace("{date}", TODAY).replace("{yesterday}", date_from_relative("1天前"))
        # 按日期归档回溯：archive_days=N 时抓近 N 天的同一栏目页并合并解析，
        # 避免「首页快照 + 当天没抓到就永久错过」的结构性漏接。
        archive_days = int(src.get("archive_days", 0) or 0)
        urls = [url]
        if archive_days > 1 and "{date}" in src["url"]:
            urls = [src["url"].replace("{date}", date_from_relative("{}天前".format(k)))
                    for k in range(archive_days)]
        bodies = []
        for u in urls:
            one = fetch(u, timeout=5 if light else 15, retry=0 if light else 1)
            if one:
                bodies.append(one)
            if len(urls) > 1:
                time.sleep(0.2)
        body = "\n".join(bodies)
        if not body:
            continue
        got = [x for x in parser(body, src) if x]
        # 抓取阶段就按社会民生聚焦标准过滤：标签词表为多维度归类而扩得很宽，
        # 不能拿它当准入条件，否则政务/国际/软内容会大量涌进数据文件
        got = [x for x in got if is_social_focus(x) and is_allowed_media(x, media_policy)]
        if src.get("recent_only", True):
            got = [x for x in got if not x["date"] or x["date"] >= cutoff]
        if src.get("mode", "keyword") == "keyword":
            hit = [x for x in got if x["topics"]]
            got = hit if hit else got[:8]   # 无命中时留少量样本便于浏览
        got = got[:src.get("max_items", max_per_source)]
        print("   {} 条".format(len(got)))
        fresh.extend(got)
        time.sleep(0.25 if src.get("light") else 1.2)
    # 去重：URL 精确去重 + 标题归一化模糊去重（同一事件多家转载只留一条）
    seen_url, seen_title, out = set(), set(), []
    for x in fresh:
        key = norm_title(x["title"])
        if x["url"] in seen_url or (key and key in seen_title):
            continue
        seen_url.add(x["url"])
        if key:
            seen_title.add(key)
        out.append(x)
    for x in out:
        if x.get("date_source") != "published" and x["url"] in old_dates:
            x["date"] = old_dates[x["url"]]
            x["date_source"] = "first_seen"
    wcut = window_cutoff()
    if wcut:
        kept = [x for x in out if within_window(x, wcut)]
        if len(kept) != len(out):
            print("   时间窗过滤：剔除 {} 条早于 {} 的稿件".format(len(out) - len(kept), wcut))
        out = kept
    # 累积历史：新抓取稿与已有 crawled 按 URL 合并（新稿覆盖同 URL 旧稿），
    # 不再整批覆盖丢失。这样每天跑一次，近一个月内各日期都会逐步留存，
    # 日期筛选才有实际可选范围。过期稿仍由时间窗清理。
    if not FRESH_MODE:
        by_url = {}
        for x in data.get("crawled", []):
            y = dict(x)
            for k in ("dup_count", "dup_media", "dup_urls"):
                y.pop(k, None)
            if y.get("url"):
                by_url[y["url"]] = y
        for x in out:
            by_url[x["url"]] = x
        merged = [x for x in by_url.values() if within_window(x, wcut)] if wcut else list(by_url.values())
        print("   历史累积：{} 条（本次抓取 {} 条，沿用 {} 条）".format(
            len(merged), len(out), len(merged) - len(out)))
        out = merged
    return out


def load_search_targets(role="target"):
    """读取定向检索真值清单（纯本地，不联网）。

    清单是「搜索式召回」的可复现载体：Agent 侧用外部检索确认直链与发布日期后写入，
    采集器只负责按统一准入把 role=target 的条目并入新闻流；role=evidence 是同题佐证/
    政务通报原文，不入库，避免同题重复或把非许可单位当成媒体接入。
    """
    if not os.path.exists(SEARCH_TARGETS_FILE):
        return []
    out = []
    with open(SEARCH_TARGETS_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                r = json.loads(line)
                if r.get("role", "target") == role:
                    out.append(r)
    return out


def ingest_search_targets(data):
    """把定向检索真值按与自动抓取完全相同的准入口径 upsert 进 crawled。

    不绕过任何规则：日期合法性、形态归类、标签归一化、社会民生聚焦、媒体准入
    全部复用同一套函数；被拒条目只打印原因，不写库。按 URL 幂等 upsert，
    因此 --no-fetch 重建与每轮联网采集都会把清单条目补回，反爬频道不再永久漏接。
    """
    targets = load_search_targets()
    if not targets:
        return 0, []
    policy = data.get("media_policy", {})
    crawled = data.setdefault("crawled", [])
    by_url = {x["url"]: i for i, x in enumerate(crawled) if x.get("url")}
    added, rejected = 0, []
    for t in targets:
        url = t.get("url", "")
        try:
            datetime.strptime(t["date"], "%Y-%m-%d")
        except (KeyError, ValueError, TypeError):
            rejected.append((url, "日期缺失或非法"))
            continue
        if not url.startswith(("http://", "https://")):
            rejected.append((url, "URL 非法"))
            continue
        item = {
            "date": t["date"], "date_source": "published",
            "media": t.get("media", ""), "type": t.get("type", "官媒"),
            "column": t.get("column", "定向检索"), "title": t.get("title", ""),
            "form": classify_form(t.get("title", "")), "topics": [], "url": url,
            "tags_raw": list(t.get("tags_raw", [])),
            "note": t.get("note", ""), "source": "定向检索",
            "query": t.get("query", ""), "verified_on": t.get("verified_on", ""),
        }
        item["topics"] = normalize_topics(item)
        if not is_social_focus(item):
            rejected.append((url, "未通过社会民生聚焦准入"))
            continue
        if not is_allowed_media(item, policy):
            rejected.append((url, "未通过媒体准入"))
            continue
        item["media_level"] = media_level(item["media"], url, policy)
        if url in by_url:
            crawled[by_url[url]] = item
        else:
            by_url[url] = len(crawled)
            crawled.append(item)
            added += 1
    return added, rejected


def all_items(data, apply_focus=True):
    """生成看板 / CSV 的条目：时间窗 + 可选「只要社会民生事件报道」过滤。

    main() 去重时传 apply_focus=False，保证被聚焦过滤排除的稿仍留在数据文件里，
    关闭 --focus 或调整词表后可随时恢复显示。
    """
    cutoff = window_cutoff()
    curated = []
    for x in data.get("curated", []):
        y = dict(x)
        y["bucket"] = "精选样本"
        y["source"] = x.get("media", "")
        if not y.get("tags_raw"):
            y["tags_raw"] = list(x.get("topics", []))
        y["topics"] = normalize_topics(y)
        curated.append(y)
    crawled = [dict(x, bucket="实时抓取") for x in data.get("crawled", [])]
    for y in crawled:
        y["topics"] = normalize_topics(y)
    # apply_focus=False 用于 main() 去重后拆回写回：curated 是人工核过的样本库，
    # 即使超出展示窗口也必须留在数据文件里；crawled 属于新闻流，过期才物理剔除。
    # 展示层（apply_focus=True）仍对两类条目统一按窗口过滤。
    if apply_focus:
        merged = [x for x in curated + crawled if within_window(x, cutoff)]
    else:
        merged = curated + [x for x in crawled if within_window(x, cutoff)]
    policy = data.get("media_policy", {})
    if apply_focus:
        merged = [x for x in merged
                  if is_social_focus(x) and is_allowed_media(x, policy)]
    for y in merged:
        y["media_level"] = media_level(y.get("media", ""), y.get("url", ""), policy)
    return merged


def safe_write(path, text, encoding="utf-8"):
    """先写临时文件再原子替换；目标被编辑器/预览占用时退化为固定副本，避免文件堆积。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding=encoding, newline="") as f:
            f.write(text)
        os.replace(tmp, path)
        return path
    except PermissionError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        stem, ext = os.path.splitext(path)
        alt = stem + "_最新" + ext
        try:
            with open(alt, "w", encoding=encoding, newline="") as f:
                f.write(text)
        except PermissionError:
            # 同一天多次运行写同一个文件，避免时间戳副本无限堆积
            alt = "{}_{}{}".format(stem, datetime.now().strftime("%Y%m%d"), ext)
            try:
                with open(alt, "w", encoding=encoding, newline="") as f:
                    f.write(text)
            except PermissionError:
                print("! {} 及所有候选副本均被占用，跳过写入".format(os.path.basename(path)))
                return ""
        print("! {} 被占用（可能在面板中打开），已写入副本 {}".format(
            os.path.basename(path), os.path.basename(alt)))
        return alt


def build_csv(data):
    import io
    header = ["数据批次", "日期", "媒体", "媒体级别", "类型", "栏目", "报道形态", "标题", "主题标签", "链接", "备注", "同题报道数"]
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(header)
    for x in all_items(data):
        w.writerow([
            x.get("bucket", ""), x.get("date", ""), x.get("media", ""),
            x.get("media_level", ""), x.get("type", ""), x.get("column", ""), x.get("form", ""),
            x.get("title", ""), " / ".join(x.get("topics", [])),
                x.get("url", ""), x.get("note", ""), x.get("dup_count", 0),
            ])
    out = safe_write(CSV_FILE, buf.getvalue(), "utf-8-sig")
    if out:
        print("✓ CSV  →", out)
    else:
        print("! CSV  未写入（文件被占用）；看板内可导出最新 CSV")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>官媒 & 融媒体社会民生新闻抓取看板</title>
<style>
:root{--bg:#f5f7fa;--card:#fff;--line:#e6e9f0;--text:#1f2430;--muted:#6b7280;--blue:#2f5fe0;--orange:#d9761a;--purple:#7a4fd0;--red:#c0392b;--green:#1f8a5b}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:28px 22px 60px}
header{margin-bottom:22px}
h1{font-size:26px;font-weight:700;margin:0 0 6px;letter-spacing:-.4px}
.sub{color:var(--muted);font-size:13px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:20px 0}
.stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px}
.stat b{display:block;font-size:26px;line-height:1.2;color:var(--blue)}
.stat span{color:var(--muted);font-size:12px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:16px}
.toolbar{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
input[type=text],input[type=date],select{border:1px solid var(--line);border-radius:8px;padding:8px 11px;font-size:13px;color:var(--text);background:#fff;outline:none}
input[type=text]{flex:1;min-width:220px}
input[type=text]:focus,select:focus{border-color:var(--blue)}
button{border:1px solid var(--line);background:#fff;color:var(--text);border-radius:8px;padding:8px 13px;font-size:13px;cursor:pointer}
button:hover{border-color:var(--blue);color:var(--blue)}
button.primary{background:var(--blue);border-color:var(--blue);color:#fff}
button.primary:hover{opacity:.9;color:#fff}
.chips{display:flex;flex-wrap:wrap;gap:7px;margin-top:12px}
.chip{border:1px solid var(--line);background:#fafbfe;color:var(--muted);border-radius:999px;padding:4px 11px;font-size:12px;cursor:pointer}
.chip:hover,.chip.on{background:#eaf0ff;border-color:#b9ccff;color:var(--blue)}
.count{color:var(--muted);font-size:12px;margin:14px 2px 8px}
.refresh-note{color:var(--muted);font-size:12px;margin:0 2px 12px;line-height:1.6}
.auto-chk{display:flex;align-items:center;gap:5px;font-size:12px;color:var(--muted);white-space:nowrap}
.auto-chk input{accent-color:var(--blue)}
.mlevel{display:inline-block;border:1px solid var(--line);border-radius:4px;padding:0 4px;font-size:10px;color:var(--muted);margin-left:3px;vertical-align:middle}
.list{display:grid;gap:10px}
.item{background:var(--card);border:1px solid var(--line);border-radius:11px;padding:14px 16px;display:grid;grid-template-columns:96px 1fr auto;gap:14px;align-items:start}
.item:hover{border-color:#c9d6f5;box-shadow:0 3px 14px rgba(47,95,224,.06)}
.meta{font-size:12px;color:var(--muted);line-height:1.8}
.badge{display:inline-block;border-radius:5px;padding:1px 7px;font-size:11px;font-weight:600;margin-bottom:4px}
.b-官媒{background:#e8f0ff;color:var(--blue)}.b-融媒{background:#fff2e6;color:var(--orange)}.b-榜单{background:#f1ebff;color:var(--purple)}
.t{font-size:15px;font-weight:600;color:var(--text);text-decoration:none;display:block;margin-bottom:5px}
.t:hover{color:var(--blue);text-decoration:underline}
.desc{font-size:12px;color:var(--muted);margin-top:4px}
.tags{display:flex;flex-wrap:wrap;gap:5px;margin-top:7px}
.tag{background:#f2f4f8;color:#5b6472;border-radius:4px;padding:1px 7px;font-size:11px}
.form{border-radius:6px;padding:3px 9px;font-size:11px;white-space:nowrap;font-weight:600}
.f-深度调查,.f-舆论监督{background:#fdecec;color:var(--red)}
.f-政策服务{background:#e9f6ef;color:var(--green)}
.f-个案维权,.f-通报回应{background:#fff4e3;color:var(--orange)}
.f-评论{background:#eeeafd;color:var(--purple)}
.f-栏目更新{background:#eef2fb;color:var(--blue)}
.sec-title{font-size:17px;font-weight:700;margin:26px 0 12px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.channel{margin-bottom:12px}
.channel h4{font-size:13px;margin:0 0 7px;color:var(--blue)}
.links{display:flex;flex-wrap:wrap;gap:7px}
.links a{font-size:12px;color:var(--text);text-decoration:none;background:#fafbfe;border:1px solid var(--line);border-radius:7px;padding:5px 10px}
.links a:hover{color:var(--blue);border-color:#b9ccff}
.prov-panel summary{cursor:pointer;font-weight:600;font-size:14px}
.prov-panel .links a.warn{border-color:#f0c9a0;color:#b06a2c}
.prov-panel .links a.wx{background:#f7f7f9}
.kwgroup{margin-bottom:10px}
.kwgroup b{font-size:12px;color:var(--muted);display:block;margin-bottom:5px;font-weight:600}
.kw{font-size:12px;background:#fafbfe;border:1px solid var(--line);border-radius:6px;padding:3px 8px;margin:0 5px 5px 0;display:inline-block;cursor:pointer}
.kw:hover{color:var(--blue);border-color:#b9ccff}
.note{font-size:12px;color:var(--muted);line-height:1.8}
.empty{text-align:center;color:var(--muted);padding:40px}
footer{margin-top:30px;color:var(--muted);font-size:12px;border-top:1px solid var(--line);padding-top:16px}
@media(max-width:820px){.stats{grid-template-columns:repeat(2,1fr)}.grid2{grid-template-columns:1fr}.item{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>官媒 &amp; 融媒体 · 社会民生新闻抓取看板</h1>
  <div class="sub">范围：网信办许可名单（中央 193 家 + 32 个省级入口）｜重点：民生痛点、深度调查、舆论监督、社会争议｜区县级融媒默认过滤｜看板重建 <span id="updated"></span> · 最近抓取 <span id="lastCrawled"></span>｜数据窗口 <span id="windowLabel"></span></div>
</header>

<div class="stats" id="stats"></div>

<div class="panel">
  <div class="toolbar">
    <input type="text" id="q" placeholder="搜索标题、媒体、栏目、备注…">
    <select id="fType"><option value="">全部类型</option><option>官媒</option><option>融媒</option><option>榜单</option></select>
    <select id="fForm"><option value="">全部形态</option></select>
    <select id="fBucket"><option value="">全部批次</option><option>精选样本</option><option>实时抓取</option></select>
    <select id="fSort" autocomplete="off">
      <option value="time_desc">时间 ↓ 最新优先（全部条目）</option>
      <option value="time_asc">时间 ↑ 最早优先（全部条目）</option>
    </select>
    <select id="fDateRange" autocomplete="off">
      <option value="7">近 7 天</option>
      <option value="30" selected>近 30 天（一个月）</option>
      <option value="90">近 90 天</option>
      <option value="all">全部日期</option>
      <option value="custom">自定义范围</option>
    </select>
    <input type="date" id="dateFrom" style="display:none">
    <input type="date" id="dateTo" style="display:none">
    <select id="fMediaLevel" autocomplete="off">
      <option value="no_county" selected>媒体：排除区县级</option>
      <option value="all">媒体：全部</option>
      <option value="central_provincial">媒体：仅中央/国家许可/省级</option>
    </select>
    <button id="reset">重置</button>
    <button class="primary" id="export">导出 CSV</button>
    <button id="refresh">⟳ 刷新数据</button>
    <label class="auto-chk"><input type="checkbox" id="autoRefresh" checked> 自动检测</label>
  </div>
  <div class="chips" id="topicChips"></div>
</div>

<div class="count" id="count"></div>
<div class="refresh-note" id="refreshNote"></div>
<div class="list" id="list"></div>

<div class="sec-title">持续抓取入口</div>
<div class="panel"><div class="grid2" id="channels"></div></div>

<details class="panel prov-panel" id="provPanel">
  <summary>📋 网信办省级媒体许可名单 <span id="provSummary" style="font-size:12px;font-weight:400;color:var(--muted)"></span></summary>
  <div class="links" id="provLinks" style="margin-top:12px"></div>
  <div class="desc" id="provNote" style="margin-top:10px"></div>
</details>

<details class="panel prov-panel" id="mediaPanel">
  <summary>📡 媒体接入清单 <span id="mediaSummary" style="font-size:12px;font-weight:400;color:var(--muted)"></span></summary>
  <div id="mediaLinks" style="margin-top:12px"></div>
  <div class="desc" id="mediaNote" style="margin-top:10px"></div>
</details>

<div class="sec-title">民生痛点关键词表 <span style="font-size:12px;font-weight:400;color:var(--muted)">（点击填入搜索框）</span></div>
<div class="panel" id="keywords"></div>

<div class="sec-title">抓取链路与用法</div>
<div class="panel note" id="howto"></div>

<footer>数据来自各媒体公开页面与公开检索，链接均指向原文。仅供选题浏览与合规低频采集使用；转载请遵循原媒体版权声明。<br>配套文件：news_data.json（单一数据源）、scripts/collect_news.py（采集与重建）、社会民生新闻样本.csv（表格数据）。</footer>
</div>

<script id="payload" type="application/json">__DATA_JSON__</script>
<script>
const D = JSON.parse(document.getElementById('payload').textContent);
const items = [];
(D.curated||[]).forEach(x=>items.push(Object.assign({},x,{bucket:'精选样本'})));
(D.crawled||[]).forEach(x=>items.push(Object.assign({},x,{bucket:'实时抓取'})));
items.forEach((x,i)=>x._idx=i);
document.getElementById('updated').textContent = D.updated || '';
document.getElementById('lastCrawled').textContent = D.last_crawled || '—';
document.getElementById('windowLabel').textContent = (D.window && D.window.label) ? D.window.label : '不限时间';
// 浏览器可能记住旧的排序值；非法值一律回退到「最新优先」
const sortEl=document.getElementById('fSort');
if(sortEl.value!=='time_desc'&&sortEl.value!=='time_asc') sortEl.value='time_desc';

const forms = [...new Set(items.map(x=>x.form).filter(Boolean))];
const fForm = document.getElementById('fForm');
forms.forEach(f=>{const o=document.createElement('option');o.textContent=f;fForm.appendChild(o);});

const groups = {};
Object.entries(D.keywords||{}).forEach(([g,ws])=>groups[g]=ws);
const allTopics = [...new Set(items.flatMap(x=>x.topics||[]))];
const chipBox = document.getElementById('topicChips');
allTopics.forEach(t=>{const b=document.createElement('span');b.className='chip';b.textContent=t;b.dataset.t=t;b.onclick=()=>{b.classList.toggle('on');render();};chipBox.appendChild(b);});

const kwBox = document.getElementById('keywords');
Object.entries(groups).forEach(([g,ws])=>{
  const d=document.createElement('div');d.className='kwgroup';
  d.innerHTML='<b>'+g+'</b>';
  ws.forEach(w=>{const s=document.createElement('span');s.className='kw';s.textContent=w;s.onclick=()=>{document.getElementById('q').value=w;render();window.scrollTo({top:0,behavior:'smooth'});};d.appendChild(s);});
  kwBox.appendChild(d);
});

const chBox=document.getElementById('channels');
(D.channels||[]).forEach(c=>{
  const d=document.createElement('div');d.className='channel';
  d.innerHTML='<h4>'+c.group+'</h4>';
  const box=document.createElement('div');box.className='links';
  (c.items||[]).forEach(i=>{const a=document.createElement('a');a.href=i.url;a.target='_blank';a.rel='noopener';a.textContent=i.name;box.appendChild(a);});
  d.appendChild(box);chBox.appendChild(d);
});

// 网信办省级媒体许可名单：点击展开，逐个跳转到各省网信办公示页
const provData=D.provincial_registries||{};
const provItems=provData.items||[];
const provBox=document.getElementById('provLinks');
const provOk=provItems.filter(p=>p.status==='200').length;
document.getElementById('provSummary').textContent='（点击展开，'+provItems.length+' 个入口 · '+provOk+' 个可打开 · 状态见悬停提示）';
provItems.forEach(p=>{
  const a=document.createElement('a');
  a.href=p.url;a.target='_blank';a.rel='noopener';
  let label=p.name;
  if(p.status==='browser'){a.className='warn';label+=' ·浏览器';}
  else if(p.status!=='200'){a.className='warn';label+=' ⚠';}
  else if(/mp\.weixin\.qq\.com/.test(p.url)){a.className='wx';label+=' ·微信';}
  a.textContent=label;
  const bits=[p.title||'',p.note||''];
  if(p.status!=='200')bits.push('状态 '+p.status);
  if(p.attachments&&p.attachments!=='0')bits.push('附件 '+p.attachments+' 个');
  bits.push(p.url);
  a.title=bits.filter(Boolean).join(' ｜ ');
  provBox.appendChild(a);
});
document.getElementById('provNote').textContent=provData.note||'';

// 媒体接入清单：国家网信办许可名单里的全部互联网站，点击直达站点
const regSrc=(D.sources||[]).filter(s=>s.registry_level);
const regOn=regSrc.filter(s=>s.enabled).length;
document.getElementById('mediaSummary').textContent='（点击展开，'+regSrc.length+' 家许可媒体 · '+regOn+' 家启用采集 · 区县级融媒已排除）';
const mediaBox=document.getElementById('mediaLinks');
const byLevel={};
regSrc.forEach(s=>{(byLevel[s.registry_level]=byLevel[s.registry_level]||[]).push(s);});
Object.keys(byLevel).forEach(lv=>{
  const g=document.createElement('div');g.className='kwgroup';
  g.innerHTML='<b>'+esc(lv)+'（'+byLevel[lv].length+' 家）</b>';
  const box=document.createElement('div');box.className='links';
  byLevel[lv].forEach(s=>{
    const a=document.createElement('a');a.href=s.url;a.target='_blank';a.rel='noopener';
    a.textContent=s.media;
    if(!s.enabled){a.className='warn';a.textContent+=' ⚠';}
    a.title=s.probe_note||'';
    box.appendChild(a);
  });
  g.appendChild(box);mediaBox.appendChild(g);
});
document.getElementById('mediaNote').textContent='来源：国家网信办许可名单（中央 193 家 + 其他单位 27 家互联网站）。区县级融媒体中心不在该名单内，且由 media_policy 默认过滤；站点不可达或无可用中文列表页的保留登记、不启用采集，橙色标注。';

document.getElementById('howto').innerHTML = [
  '<b>① 内容链路</b>：官媒原发深度稿（央视网《救命血，为何一血难求？》）→ 平台号/融媒体同步（澎湃号·媒体）→ 多家融媒跟进通报与个案。找同类稿要同时盯「原发」和「转载」两端。',
  '<b>② 最高性价比入口</b>：中国记协「我的代表作」每周一更新，集中收录央媒与地方融媒的深度报道、舆论监督稿；澎湃站内搜索 <code>searchResult?id=关键词</code> 的每条结果都标注所属栏目，可反查栏目。',
  '<b>③ 官媒栏目</b>：人民日报「民生一线 / 枝叶关情 / 有所思 / 多棱镜」、央视「焦点访谈 / 每周质量报告 / 央视网评论」、工人日报权益版；多为「个体故事 + 专家释法 + 制度建议」结构。',
  '<b>④ 融媒调查</b>：澎湃「澎湃人物 / 绿政公署 / 一号专案 / 直击现场」、封面新闻「深镜调查组」、界面调查、大象新闻调查组、海报新闻「独立调查」，偏暗访与灰色产业链。',
  '<b>⑤ 四家融媒体解析规则</b>：封面新闻（首页 + 封面深镜专题页，<code>/news/&lt;加密ID&gt;</code>）、上游新闻（<code>/channel/29</code> 调查、<code>/14</code> 法治，URL 自带日期）、极目新闻（<code>/c1716</code> 世相、<code>/c1738</code> 消费、<code>/c1659</code> 健康）、九派新闻（官网为 React 内容后台无公开列表页，改抓其官方微博在新浪新闻的聚合页）。标题统一剥离「来源+时间+阅读量」噪音，跨源同题按标题前 18 字模糊去重。',
  '<b>⑥ 自动化</b>：运行 <code>python scripts/collect_news.py --out &lt;输出目录&gt;</code> 抓取并重建看板与 CSV；<code>--no-fetch</code> 只重建，<code>--days N</code> 控制单源抓取天数，<code>--window N</code> 控制全局保留窗口（默认 30 天，0 为不限，超期稿件会从数据文件物理剔除），<code>--init</code> 重置为模板数据。看板默认按时间倒序，可切换为时间正序；精选样本与实时抓取统一按日期排序，不再按批次分组，避免上周精选稿压住今天的新稿。',
  '<b>⑦ 同题去重</b>：跨媒体、跨批次按事件聚类，标题完全一致无条件合并；其余用字符 bigram 的 Jaccard / 重叠系数判断，相似度达阈值且日期相差不超过 1 天才算同一事件。每簇保留一条主稿（精选样本与官媒优先，同级取更新、信息更全的），其余媒体以「同题 N 家」标签和可点链接挂在主稿下，信息不丢失。<code>--dedup 0.48</code> 可调阈值，<code>--dedup 0</code> 关闭。',
  '<b>⑧ 报道形态</b>：「全部形态」下拉的所有选项由当前数据动态生成，每次重建看板都会同步刷新。精选样本保留人工标注；实时抓取稿按标题关键词自动归入评论 / 舆论监督 / 深度调查 / 通报回应 / 个案维权 / 政策服务，无命中的落到「栏目更新」兜底（多为暖闻、校园活动、健康科普等）。规则表在 <code>scripts/collect_news.py</code> 的 <code>FORM_RULES</code>，可直接增删关键词。',
  '<b>⑨ 社会民生聚焦</b>：默认只显示强相关的<b>事件报道</b>，过滤政务通知、政策发布、会议部署、机构宣传与表彰、时政要闻，以及暖闻、校园趣闻、健康科普等软内容。判定分四级：<code>FOCUS_HARD</code> 命中即排除；<code>FOCUS_SOFT</code> 命中但标题里没有任何具体人物（<code>FOCUS_PEOPLE</code>）才排除，避免误删人物报道；<code>FOCUS_FLUFF</code> 剔除软内容；<code>FOCUS_KEEP</code> 是「栏目更新」兜底稿的正向白名单，无具体人物 / 事件 / 结构性问题的资讯稿一律不要。抓取阶段即用此标准准入，避免宽泛标签词表把噪声带进数据文件。被过滤稿仍完整保存在 news_data.json，用 <code>--focus 0</code> 可查看全量；四个词表可直接增删关键词。',
  '<b>⑩ 社会问题标签</b>：标签分两层：7 个按<b>报道折射出的社会问题</b>命名（公共资源与供需 / 制度落地困境 / 灰色产业链 / 权益侵害与维权 / 公共安全与问责 / 弱势群体与保障 / 基层治理与公平），另加 2 个<b>视角</b>标签：「民间疾苦」标记普通人遭遇的生存困境（欠薪、因病致贫、低保、失能、寻人、摆摊生计等），「社会矛盾」标记劳资、分配公平、基层权力、医患 / 消费 / 平台纠纷、群体性对立等冲突性事件，可一键筛出这两类稿，<b>不以题材命名</b>——「血」只是识别线索，不是标签。《救命血，为何一血难求？》因此同时归入「公共资源与供需」「制度落地困境」「灰色产业链」，与所有折射同类问题的报道一起被筛出。精选样本与实时抓取稿按同一套规则打标，原始细标签保留在 <code>tags_raw</code>。',
  '<b>⑪ 发布日期</b>：显示的是稿件<b>真实发布日期</b>，不是抓取当天。澎湃栏目页 JSON-LD 的 <code>datePublished</code>、上游 URL 自带日期、九派微博时间、封面 / 界面 / 新京报的「N天前」「MM-DD」均已解析；页面确实未给日期的按 URL 沿用<b>首次抓取日</b>，重复运行不会把旧稿日期滚动到今天。每条带 <code>date_source</code>（published / first_seen / fetch_day）可追溯。',
  '<b>⑫ 即时刷新</b>：工具栏「⟳ 刷新数据」可立即比对服务端 HTML 里内嵌的数据快照；打开「自动检测」后每 30 秒检查一次，后台运行 <code>collect_news.py</code> 重建看板，页面会<b>自动发现并重载</b>，无需手动 F5。看板是单文件离线网页，<b>前端无法触发采集</b>——要拿新新闻仍需先跑一次脚本。以 <code>file://</code> 直接打开时 fetch 受限，按钮退化为直接重载页面，状态栏会提示。',
  '<b>⑬ 日期筛选</b>：工具栏日期下拉默认「<b>近 30 天（一个月）</b>」，可切近 7 天 / 近 90 天 / 全部日期 / 自定义起止范围。以<b>数据快照日</b>（<code>D.updated</code>）为基准，例如快照 2026-11-19 时近 30 天即 2026-10-20 起；计数栏会显示当前范围与基准日。筛选同时作用于列表与导出的 CSV，重置按钮回到近 30 天。要看更早的新闻，需先用 <code>--window 0</code> 重新生成数据，页面才有可选条目。',
  '<b>⑭ 历史累积</b>：每次抓取会与已有稿件按 URL 合并留存（同 URL 用新稿覆盖），不再整批覆盖，近一个月内各日期会随每日运行逐步补齐；过期稿仍由时间窗清理。需要「只看本次抓取」时用 <code>--fresh</code>。',
  '<b>⑮ 媒体查询范围</b>：以中国网信网《互联网新闻信息服务单位许可信息》（2026-10-23，截至 2026-09-30 共 3657 家单位）为参考，其中「中央互联网新闻信息服务单位—互联网站」193 家名单已解析为 <code>assets/cac_media_registry.json</code>，作为<b>中央级</b>判定依据。每条稿件按中央 / 省级 / 地市级 / 区县级 / 其他标注级别，卡片显示级别标签；名称含区、县且带融媒体中心、新闻网、广电等标记的<b>区县级媒体默认过滤</b>，可用工具栏「媒体」下拉切换为全部或仅中央/省级，或在 <code>news_data.json</code> 的 <code>media_policy.filter_county_level</code> 关闭。',
  '<b>⑯ 省级名单入口</b>：「持续抓取入口」下方的「📋 网信办省级媒体许可名单」是可折叠面板，点击展开后逐个跳转到 31 省 + 新疆生产建设兵团共 <b>32 个</b>公示页（2026-11-25 复测：<b>31 个返回 200</b>，海南换完整浏览器头后本地可读；宁夏链接有效但站点有 WAF/JS 挑战，点击后需在浏览器内查看；6 个为微信公众号文章，山西与甘肃页面带附件）。海南公示名单含 20 余个区县及<b>县级市</b>融媒体中心，已用于校准区县级过滤规则（所有「融媒体中心」统一按区县级处理）。这些页面只用于人工查阅媒体范围，<b>不自动抓取、不下载全文</b>，也不替代中央 193 家白名单。悬停可看标题、说明、附件数与完整 URL，橙色边框表示需浏览器或探测异常。',
  '<b>⑰ 其他互联网新闻信息服务单位</b>：网信办许可信息除「中央互联网新闻信息服务单位」外，还有「<b>其他互联网新闻信息服务单位</b>」。其互联网站名单（<b>27 个</b>：新浪、网易、搜狐、百度、腾讯网、微博、今日头条、抖音、快手、知乎、观察者网、喜马拉雅等）已解析进 <code>assets/cac_media_registry.json</code> 的 <code>other_websites</code>，命中媒体名标为「国家许可平台」，纳入「仅中央/国家许可/省级」筛选与底部统计；「持续抓取入口」新增三个可点击名单链接（总索引 / 中央 193 / 其他 27）。<b>只按媒体名称判定，不按转载 URL 改判</b>，避免把省级媒体转载到头条、网易的稿件误算成平台稿。应用程序、公众账号等其他服务形式的名单链接已记录，可按需继续扩展。',
  '<b>⑱ 全量媒体接入</b>：国家网信办许可名单里的 <b>220 家互联网站</b>（中央 193 + 其他单位 27）已全部登记为接入媒体，逐个轻量探测后 <b>129 家</b>有可用中文新闻列表页并启用采集（另 91 家因站点不可达或无列表页保留登记、不启用）。「📡 媒体接入清单」面板可点击展开，按中央 / 国家许可平台分组直达站点，橙色表示暂未启用。批量源用严格的社会民生标题准入、单源最多 2 条、短超时且不重试；<b>区县级融媒体中心不在该名单内，且继续由 <code>media_policy</code> 默认过滤</b>。各省网信办名单中的省级/地市级媒体仍需逐省解析，本轮未逐站接入。',
  '<b>⑲ 剔除正面报道</b>：表彰、政策成果、典型经验、人物暖闻、爱心接力、医保成果与政策展望类稿件不属于目标。判定用「正面特征词 + 问题信号豁免」两层：命中正面词且不含事故、纠纷、维权、骗局、造谣、追讨、降薪等问题信号才剔除，避免误删「看似正面实为争议」的报道（如霍邱拆墙反转、智慧校园 App 负担）。规则同时作用于抓取与展示，统计中的「聚焦过滤」计数包含这部分。'
].join('<br><br>');

function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
// 日期筛选：以数据快照日（D.updated）为基准，避免数据与系统日期不一致时算错
function snapshotDate(){return D.updated||new Date().toISOString().slice(0,10);}
function shiftDate(base,days){const dt=new Date(base+'T00:00:00Z');dt.setUTCDate(dt.getUTCDate()+days);return dt.toISOString().slice(0,10);}
function dateBounds(){
  const el=document.getElementById('fDateRange');
  const dr=el.value,base=snapshotDate();
  let lo='',hi='',label='';
  if(dr==='custom'){
    lo=document.getElementById('dateFrom').value||'';
    hi=document.getElementById('dateTo').value||'';
    label=(lo||'不限')+' ~ '+(hi||'不限');
  }else if(dr==='all'){label='全部日期';}
  else{
    lo=shiftDate(base,-parseInt(dr,10));
    label=el.selectedOptions[0].text+'（'+lo+' 起，基准 '+base+'）';
  }
  return {lo:lo,hi:hi,label:label};
}
function filtered(){
  const db=dateBounds();
  const ml=document.getElementById('fMediaLevel').value;
  const q=document.getElementById('q').value.trim().toLowerCase();
  const ty=document.getElementById('fType').value;
  const fo=fForm.value, bu=document.getElementById('fBucket').value;
  const on=[...document.querySelectorAll('.chip.on')].map(x=>x.dataset.t);
  const arr = items.filter(x=>{
    if(ty&&x.type!==ty)return false;
    if(fo&&x.form!==fo)return false;
    if(bu&&x.bucket!==bu)return false;
    if(on.length&&!on.every(t=>(x.topics||[]).includes(t)))return false;
    if(q){const s=[x.title,x.media,x.column,x.note,(x.topics||[]).join(' ')].join(' ').toLowerCase();if(!s.includes(q))return false;}
    if((db.lo||db.hi)&&!x.date)return false;
    if(db.lo&&x.date<db.lo)return false;
    if(db.hi&&x.date>db.hi)return false;
    if(ml==='no_county'&&x.media_level==='区县级')return false;
    if(ml==='central_provincial'&&!['中央','国家许可平台','省级'].includes(x.media_level))return false;
    return true;
  });
  // 精选样本与实时抓取统一按日期排序，不再按批次分组（否则上周精选会压住今天的新稿）
  const sort=document.getElementById('fSort').value;
  if(sort==='time_asc') arr.sort((a,b)=>(a.date||'').localeCompare(b.date||'')||a._idx-b._idx);
  else arr.sort((a,b)=>(b.date||'').localeCompare(a.date||'')||a._idx-b._idx);
  return arr;
}
function render(){
  const arr=filtered();
  document.getElementById('count').textContent='共 '+arr.length+' 条（全部 '+items.length+' 条）｜'+dateBounds().label;
  const box=document.getElementById('list');
  if(!arr.length){box.innerHTML='<div class="empty">没有匹配的稿件，换个关键词试试</div>';return;}
  box.innerHTML=arr.map(x=>{
    const tags=(x.topics||[]).map(t=>'<span class="tag">'+esc(t)+'</span>').join('');
    const dups=x.dup_urls||[];
    const dupTag=dups.length?'<span class="tag" style="background:#eaf0ff;color:var(--blue);border:1px solid #c9d8ff">同题 '+dups.length+' 家</span>':'';
    const dupLine=dups.length?'<div class="desc">同题报道：'+dups.map(d=>'<a href="'+esc(d.url)+'" target="_blank" rel="noopener">'+esc(d.media)+'</a>').join(' · ')+'</div>':'';
    return '<div class="item">'
      +'<div class="meta"><span class="badge b-'+esc(x.type)+'">'+esc(x.type)+'</span><br>'+esc(x.date)+'<br>'+esc(x.media)+(x.media_level?' <span class="mlevel">'+esc(x.media_level)+'</span>':'')+'</div>'
      +'<div><a class="t" href="'+esc(x.url)+'" target="_blank" rel="noopener">'+esc(x.title)+'</a>'
      +'<div class="meta">'+esc(x.column||'')+(x.bucket==='实时抓取'?' · <span style="color:var(--blue)">实时抓取</span>':'')+'</div>'
      +(x.note?'<div class="desc">'+esc(x.note)+'</div>':'')
      +dupLine
      +'<div class="tags">'+tags+dupTag+'</div></div>'
      +'<div><span class="form f-'+esc(x.form)+'">'+esc(x.form)+'</span></div>'
      +'</div>';
  }).join('');
}
function stats(){
  const n=items.length;
  const central=items.filter(x=>x.media_level==='中央').length;
  const local=items.filter(x=>['省级','地市级','其他'].includes(x.media_level)).length;
  const county=items.filter(x=>x.media_level==='区县级').length;
  const centralMedia=new Set(items.filter(x=>x.media_level==='中央').map(x=>x.media)).size;
  const platform=items.filter(x=>x.media_level==='国家许可平台').length;
  const deep=items.filter(x=>['深度调查','舆论监督'].includes(x.form)).length;
  const media=new Set(items.map(x=>x.media)).size;
  const allSrc=(D.sources||[]), srcs=allSrc.filter(s=>s.enabled);
  const allMedia=new Set(allSrc.map(s=>s.media).filter(Boolean)).size;
  const srcMedia=new Set(srcs.map(s=>s.media).filter(Boolean)).size;
  const mp=D.media_policy||{};
  const wl=(mp.central_website_count||0)+(mp.other_platform_count||0);
  const provCount=(D.provincial_registries||{}).count||0;
  const srcInfo='登记 '+allMedia+' 家媒体（'+srcMedia+' 家启用采集 / '+srcs.length+' 个启用源） · 稿件署名 '+media+' 个（含联合署名） · 名单白名单 '+wl+' 家网站（中央 '+(mp.central_website_count||0)+' + 其他单位 '+(mp.other_platform_count||0)+'） · 省级名单入口 '+provCount+' 个';
  const d=[['稿件总数',n],['中央级稿件',central],['省级 / 地市级 / 其他稿件',local],['深度调查 · 舆论监督',deep]];
  const ds=items.map(x=>x.date).filter(Boolean).sort();
  const span=ds.length?(ds[0]+' 至 '+ds[ds.length-1]):'—';
  const win=(D.window&&D.window.label)?D.window.label:'不限时间';
  const ded=(D.dedup&&D.dedup.merged)?' · 同题去重合并 '+D.dedup.merged+' 条 / '+D.dedup.clusters+' 个事件簇（阈值 '+D.dedup.threshold+'）':'';
  const fm=(D.forms)?' · 实时稿形态归类 '+D.forms.classified+' 条（'+D.forms.fallback+' 条兜底）':'';
  const fc=(D.focus&&D.focus.enabled)?' · 社会民生聚焦过滤 '+D.focus.excluded+' 条政务/宣传稿':'';
  const ml=(D.media_policy&&D.media_policy.filter_county_level)?' · 中央级稿件来自 '+centralMedia+' 个署名媒体 · 国家许可平台稿件 '+platform+' 条 · 媒体级别依据网信办许可名单（中央 193 家 + 其他单位 27 家），区县级融媒默认过滤（当前 '+county+' 条）':'';
  document.getElementById('stats').innerHTML=d.map(x=>'<div class="stat"><b>'+x[1]+'</b><span>'+x[0]+'</span></div>').join('')
    +'<div class="stat" style="grid-column:1/-1"><span>'+esc(srcInfo)+' · 时间跨度 '+esc(span)+' · 数据窗口 '+esc(win)+' · 数据批次：精选样本 '+((D.curated||[]).length)+' 条 + 实时抓取 '+((D.crawled||[]).length)+' 条'+esc(ded)+esc(fm)+esc(fc)+esc(ml)+'</span></div>';
}
document.getElementById('export').onclick=()=>{
  const arr=filtered();
  const cols=[['bucket','数据批次'],['date','日期'],['media','媒体'],['media_level','媒体级别'],['type','类型'],['column','栏目'],['form','报道形态'],['title','标题'],['topics','主题标签'],['url','链接'],['note','备注']];
  const lines=[cols.map(c=>'"'+c[1]+'"').join(',')];
  arr.forEach(x=>lines.push(cols.map(c=>{let v=x[c[0]];if(Array.isArray(v))v=v.join(' / ');return '"'+String(v==null?'':v).replace(/"/g,'""')+'"';}).join(',')));
  const blob=new Blob(['\ufeff'+lines.join('\r\n')],{type:'text/csv;charset=utf-8'});
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='社会民生新闻筛选结果.csv';a.click();
};
document.getElementById('reset').onclick=()=>{
  document.getElementById('q').value='';
  document.getElementById('fType').value='';
  fForm.value='';
  document.getElementById('fBucket').value='';
  document.getElementById('fSort').value='time_desc';
  document.getElementById('fDateRange').value='30';
  document.getElementById('fMediaLevel').value='no_county';
  document.getElementById('dateFrom').value='';
  document.getElementById('dateTo').value='';
  document.getElementById('dateFrom').style.display='none';
  document.getElementById('dateTo').style.display='none';
  document.querySelectorAll('.chip.on').forEach(x=>x.classList.remove('on'));
  render();
};
['q','fType','fForm','fBucket','fSort','fDateRange','dateFrom','dateTo','fMediaLevel'].forEach(id=>{
  const el=document.getElementById(id);
  el.addEventListener(id==='q'?'input':'change',()=>{
    if(id==='fDateRange'){
      const c=el.value==='custom';
      const a=document.getElementById('dateFrom'),b=document.getElementById('dateTo');
      a.style.display=c?'':'none';b.style.display=c?'':'none';
      if(c){
        const base=snapshotDate();
        if(!a.value)a.value=shiftDate(base,-30);
        if(!b.value)b.value=base;
      }
    }
    render();
  });
});
// 即时刷新：定时比对服务端 HTML 内嵌的数据快照，脚本重建看板后自动重载
const payloadEl=document.getElementById('payload');
const CURRENT_PAYLOAD=payloadEl.textContent;
const noteEl=document.getElementById('refreshNote');
const autoBox=document.getElementById('autoRefresh');
let autoOn=true,lastCheck='—',busy=false;
try{const v=localStorage.getItem('newsAutoRefresh');if(v!==null)autoOn=(v==='1');}catch(e){}
autoBox.checked=autoOn;
autoBox.addEventListener('change',()=>{
  autoOn=autoBox.checked;
  try{localStorage.setItem('newsAutoRefresh',autoOn?'1':'0');}catch(e){}
  renderNote();
});
function renderNote(msg){
  noteEl.textContent='数据快照 '+(D.updated||'—')+' ｜ 自动检测 '+(autoOn?'开（每 30 秒）':'关')+' ｜ 最近检查 '+lastCheck+(msg?' ｜ '+msg:'');
}
async function checkUpdate(manual){
  if(busy)return;
  busy=true;
  lastCheck=new Date().toLocaleTimeString('zh-CN',{hour12:false});
  let msg='';
  try{
    let res=await fetch(location.pathname+'?_='+Date.now(),{cache:'no-store'});
    if(!res.ok)res=await fetch(location.pathname,{cache:'no-store'});
    const txt=await res.text();
    const m=txt.match(/<script id="payload" type="application\/json">([\s\S]*?)<\/script>/);
    if(!m){msg='未读到数据快照';}
    else if(m[1]!==CURRENT_PAYLOAD){
      noteEl.textContent='发现新数据，正在刷新…';
      location.reload();
      return;
    }else{msg=manual?'已是最新':'';}
  }catch(e){
    msg=manual?'本地文件模式，重载页面':'本地文件模式（fetch 受限）';
    if(manual){location.reload();return;}
  }
  busy=false;
  renderNote(msg);
}
document.getElementById('refresh').onclick=()=>checkUpdate(true);
renderNote();
setInterval(()=>{if(autoOn&&!document.hidden)checkUpdate(false);},30000);

stats();render();
</script>
</body>
</html>
"""


def build_html(data):
    # 看板 payload 只放聚焦过滤后的条目；数据文件本身仍保留全量，--focus 0 可随时恢复
    focused = all_items(data)
    view = dict(data)
    view["curated"] = [x for x in focused if x.get("bucket") == "精选样本"]
    view["crawled"] = [x for x in focused if x.get("bucket") == "实时抓取"]
    payload = json.dumps(view, ensure_ascii=False).replace("<", "\\u003c")
    out = HTML_TEMPLATE.replace("__DATA_JSON__", payload)
    path = safe_write(HTML_FILE, out, "utf-8")
    if path:
        print("✓ HTML →", path)
    else:
        print("! HTML 未写入（文件被占用）")


KEYWORDS = {}


def main():
    global KEYWORDS, WINDOW_DAYS, DEDUP_THRESHOLD, FOCUS_ENABLED, FRESH_MODE
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-fetch", action="store_true", help="跳过采集，只重建看板与 CSV")
    ap.add_argument("--days", type=int, default=30,
                    help="单源抓取保留最近 N 天（默认与全局窗口一致；日期现为真实发布日期）")
    ap.add_argument("--window", type=int, default=30, help="全局只保留近 N 天稿件，0 表示不限（默认 30）")
    ap.add_argument("--dedup", type=float, default=0.48,
                    help="同题去重相似度阈值，0 表示关闭（默认 0.48）")
    ap.add_argument("--focus", type=int, default=None,
                    help="1 只保留社会民生强相关事件报道，0 显示全部（默认 1）")
    ap.add_argument("--fresh", action="store_true",
                    help="丢弃历史 crawled，只用本次抓取结果（默认累积留存近 30 天稿件）")
    ap.add_argument("--max-per-source", type=int, default=20, help="每个源最多保留条数")
    ap.add_argument("--out", default=os.getcwd(), help="输出目录，默认当前工作目录")
    ap.add_argument("--init", action="store_true", help="用模板重新初始化数据文件（覆盖已有数据）")
    args = ap.parse_args()
    WINDOW_DAYS = args.window
    DEDUP_THRESHOLD = args.dedup
    FOCUS_ENABLED = True if args.focus is None else bool(args.focus)
    FRESH_MODE = args.fresh

    configure_output(args.out)
    if args.init or not os.path.exists(DATA_FILE):
        if not os.path.exists(TEMPLATE_FILE):
            raise SystemExit("找不到模板文件：" + TEMPLATE_FILE)
        shutil.copyfile(TEMPLATE_FILE, DATA_FILE)
        print("✓ 初始化数据文件 →", DATA_FILE)

    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    KEYWORDS = data.get("keywords", {})

    # 全局时间窗：精选样本与实时抓取一视同仁，物理剔除超期稿件并写回数据文件
    cutoff = window_cutoff()
    before = len(data.get("curated", [])) + len(data.get("crawled", []))
    if cutoff:
        # 精选样本是人工核过的参照库：只由 all_items() 在时间窗内决定是否展示，
        # 不从数据文件物理删除（否则窗口每天前移会把样本库逐渐清空）。
        # 实时抓取稿属于新闻流，过期即物理剔除。
        data["crawled"] = [x for x in data.get("crawled", []) if within_window(x, cutoff)]
    dropped = before - len(data["curated"]) - len(data["crawled"])
    data["window"] = {
        "days": args.window,
        "cutoff": cutoff,
        "label": "近 {} 天（{} 起）".format(args.window, cutoff) if cutoff else "不限时间",
    }

    previous_updated = data.get("updated", TODAY)
    if not args.no_fetch:
        data["crawled"] = crawl(data, args.days, args.max_per_source)
        data["last_crawled"] = TODAY
    # 搜索式召回落地：本地真值清单，--no-fetch 重建时同样执行，保证可复现
    recalled, rejected = ingest_search_targets(data)
    if recalled or rejected:
        print("✓ 定向检索召回：新增 {} 条，拒绝 {} 条".format(recalled, len(rejected)))
        for u, why in rejected:
            print("   ! {} ({})".format(why, u[:90]))
    # updated = 看板/CSV 落盘时间（每次运行都刷新，含 --no-fetch 重建）；
    # last_crawled = 最近一次真正联网抓取的时间，两者分开避免误以为数据抓过新的
    data.setdefault("last_crawled", previous_updated)
    data["updated"] = TODAY

    # 形态归类：每次运行都重算实时抓取稿，保证筛选分类随数据同步刷新；
    # 精选样本保留人工标注，不被规则覆盖
    for x in data["crawled"]:
        x["form"] = classify_form(x["title"])

    # 同题去重：用不过滤聚焦的全量数据聚类，保证被排除稿仍留在数据文件里可随时恢复
    removed_dup = 0
    if DEDUP_THRESHOLD > 0:
        merged, removed_dup = dedup_items(all_items(data, apply_focus=False), DEDUP_THRESHOLD)
        buckets = [(x.pop("bucket", ""), dict(x)) for x in merged]
        data["curated"] = [x for b, x in buckets if b == "精选样本"]
        data["crawled"] = [x for b, x in buckets if b == "实时抓取"]
    all_kept = data["curated"] + data["crawled"]
    classified = sum(1 for x in data["crawled"] if x.get("form") != "栏目更新")
    data["forms"] = {"classified": classified, "fallback": len(data["crawled"]) - classified}
    excluded = sum(1 for x in all_items(data, apply_focus=False) if not is_social_focus(x))
    data["focus"] = {"enabled": bool(FOCUS_ENABLED), "excluded": excluded}
    data["dedup"] = {
        "threshold": DEDUP_THRESHOLD,
        "removed": removed_dup,
        "merged": sum(x.get("dup_count", 0) for x in all_kept),
        "clusters": sum(1 for x in all_kept if x.get("dup_count")),
    }

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if dropped > 0:
        print("✓ 时间窗清理：剔除 {} 条早于 {} 的稿件".format(dropped, cutoff))
    if removed_dup > 0:
        print("✓ 同题去重：合并 {} 条重复报道（阈值 {}）".format(removed_dup, DEDUP_THRESHOLD))
    print("✓ 形态归类：{} 条实时稿已细分，{} 条保留「栏目更新」兜底".format(
        data["forms"]["classified"], data["forms"]["fallback"]))
    if FOCUS_ENABLED:
        print("✓ 社会民生聚焦：过滤 {} 条政务通知 / 政策发布 / 机构宣传稿（--focus 0 可查看全量）".format(
            data["focus"]["excluded"]))
    print("✓ 数据   →", DATA_FILE, "（精选 {} + 实时 {} 条，窗口 {}）".format(
        len(data["curated"]), len(data["crawled"]), data["window"]["label"]))
    build_csv(data)
    build_html(data)


if __name__ == "__main__":
    main()
