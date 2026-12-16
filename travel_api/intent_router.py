# -*- coding: utf-8 -*-
"""意图识别与敏感拦截：规则优先（关键词 + 正则），未命中走 RAG 兜底。"""

import re

# ==================== 敏感消息拦截（辱骂 / 威胁投诉）====================
# L3 = 人身攻击/辱骂        -> 划边界，不接脏话
# L2 = 威胁投诉/曝光/监管   -> 引导走官方渠道
# 正则沿用原 wechat_public_bot.py；原话术是电商售后语境，这里已改为旅游客服语境。
# L2 中「举报」「媒体」「曝光」单独出现易误伤正常提问（如「举报乱收费」「媒体报道的景点」），
# 收窄为组合词匹配。
_SENSITIVE_L3 = [
    r"傻[逼比屄bB]", r"煞笔", r"沙比", r"脑残", r"弱智", r"智障", r"废物",
    r"[去滚]你[妈马]", r"[操草艹]你", r"他妈的?", r"滚[开蛋]", r"神经病",
    r"狗[日东西]", r"贱[人货]", r"死全家", r"你妈", r"妈逼", r"tmd", r"nmsl",
    r"有病吧", r"闭嘴", r"去死", r"少废话",
]
_SENSITIVE_L2 = [
    r"媒体曝光", r"曝光你们", r"曝光到", r"找媒体", r"12315", r"315投诉",
    r"消协", r"工商局", r"市场监督", r"起诉", r"律师函", r"报警", r"上热搜",
    r"举报到", r"举报你们", r"举报投诉",
]

_REPLY_L3 = (
    "请文明用语哦～我可以帮您解答桂林旅游问题，但不接受人身攻击。"
    "有具体的景点、行程、美食等问题可以直接问我。"
)
_REPLY_L2 = (
    "如果旅途中遇到问题，建议保留凭证并通过景区或官方渠道反馈处理；"
    "也可以告诉我具体情况，我帮您看看怎么安排更合适。"
)


def detect_sensitive(text):
    """返回 0（正常）/ 2（威胁投诉）/ 3（人身辱骂）。"""
    t = re.sub(r"[\s\W_]+", "", str(text or "")).lower()
    for p in _SENSITIVE_L3:
        if re.search(p, t):
            return 3
    for p in _SENSITIVE_L2:
        if re.search(p, t):
            return 2
    return 0


def blocked_reply(level):
    """敏感命中时的固定话术（旅游客服语境，不调模型）。"""
    return _REPLY_L3 if level == 3 else _REPLY_L2


# ==================== 事实类问题（结构化直答）====================
_FACT_QUERY_RE = re.compile(
    r"(开放时间|几点开门|几点关门|营业时间|门票|票价|多少钱|价格|"
    r"怎么去|怎么到|怎么坐车|地址|在哪里|在哪)"
)


def is_fact_query(text):
    """判断是否在问开放时间/票价/位置这类可查 travel_facts 的事实问题。"""
    return bool(_FACT_QUERY_RE.search(str(text or "")))


_TRANSPORT_ASK_RE = re.compile(
    r"(怎么去|怎么到|怎么走|怎么坐车|如何前往|怎么前往|怎样去|如何去|如何到)"
)


def asks_transport_direction(text):
    """是否在问「怎么去/怎么到/如何前往」类路线问题（直答时优先匹配交通事实）。"""
    return bool(_TRANSPORT_ASK_RE.search(str(text or "")))


# ==================== 意图关键词（按优先级匹配）====================
_ITINERARY_RE = re.compile(
    r"(行程|攻略|路线|规划|怎么玩|怎么安排|如何安排|怎么规划|几日游|\d+\s*日游|"
    r"\d+\s*天|[一二两三四五六七]\s*天.*(怎么|安排|玩|游)|玩几天|安排几天)"
)
_FOOD_RE = re.compile(
    r"(美食|好吃|吃什么|吃点啥|米粉|啤酒鱼|油茶|桂花糕|马蹄糕|小吃|特产|餐厅|饭店|夜市)"
)
_TRANSPORT_RE = re.compile(
    r"(交通|怎么去|怎么到|怎么走|怎么坐车|机场|高铁|火车|动车|大巴|汽车站|公交|打车|"
    r"租车|包车|码头|轮渡|桂林站|桂林北站|桂林西站)"
)
_HOTEL_RE = re.compile(r"(住宿|酒店|宾馆|民宿|客栈|住哪|住哪里|住在|住一晚|住几天)")
_BUDGET_RE = re.compile(r"(预算|多少钱|花费|费用|花多少|人均|贵不贵|省钱|价格|开销|消费)")
_SPOTS_RE = re.compile(
    r"(景点|好玩|哪里玩|去哪玩|去哪儿玩|景区|必去|打卡|门票|开放时间|几点开门|"
    r"推荐去哪|值得去|玩什么|逛什么)"
)


def route_intent(text):
    """返回 intent：spots|food|transport|hotel|budget|itinerary|chat。"""
    t = str(text or "")
    if _ITINERARY_RE.search(t):
        return "itinerary"
    if _FOOD_RE.search(t):
        return "food"
    if _TRANSPORT_RE.search(t):
        return "transport"
    if _HOTEL_RE.search(t):
        return "hotel"
    if _BUDGET_RE.search(t):
        return "budget"
    if _SPOTS_RE.search(t):
        return "spots"
    return "chat"


# ==================== 行程天数解析 ====================
_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}


def parse_days(text, default=2):
    """从问题中解析行程天数（1–7 天，解析不到默认 2 天）。"""
    t = str(text or "")
    m = re.search(r"(\d+)\s*(?:天|日游)", t)
    if m:
        days = int(m.group(1))
    else:
        m = re.search(r"([一二两三四五六七])\s*(?:天|日游)", t)
        days = _CN_NUM[m.group(1)] if m else default
    return max(1, min(7, days))
