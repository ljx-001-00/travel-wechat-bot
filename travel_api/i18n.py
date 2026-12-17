# -*- coding: utf-8 -*-
"""多语言支持：语言识别、固定话术（中/英/日/韩）、跨语言检索关键词映射。"""

import re

LANGS = ("zh", "en", "ja", "ko")
DEFAULT_LANG = "zh"

# 提示词里用的语言名称
LANGUAGE_NAMES = {
    "zh": "中文",
    "en": "English",
    "ja": "日本語",
    "ko": "한국어",
}

# 固定话术（键名与 app.py 原常量一一对应）
TEXTS = {
    "zh": {
        "no_kb": "这个我还不太清楚，换个桂林旅游相关的问题问我吧～",
        "chat_fallback": "你好～我是万里须行旅游助手，可以问我全国 200 城的景点、美食、交通、住宿、预算和行程安排～",
        "intro": "你好～我是万里须行旅游助手，可以问我全国 200 城的景点、美食、交通、住宿、预算和行程安排～",
        "continue_hint": "（回复「继续」看后面）",
        "timeout_wechat": "这个问题需要多查一会儿，请稍后再发一次~",
        "timeout_api": "AI 助手暂时开小差了，请稍后再试。",
        "busy": "当前提问的人有点多，请稍后再试~",
        "rate_limit": "问得有点快，稍等一下再试",
        "non_text": "请直接发送文字问题，比如「桂林三天怎么玩」~",
        "fallback": "抱歉，我这边出了点小问题，请稍后再试。",
        "blocked_l3": "请文明用语哦～我可以帮您解答桂林旅游问题，但不接受人身攻击。有具体的景点、行程、美食等问题可以直接问我。",
        "blocked_l2": "如果旅途中遇到问题，建议保留凭证并通过景区或官方渠道反馈处理；也可以告诉我具体情况，我帮您看看怎么安排更合适。",
    },
    "en": {
        "no_kb": "I'm not sure about that yet. Feel free to ask me something else about traveling in Guilin!",
        "chat_fallback": "Hi! I'm 万里须行旅游助手 (Wanli Xuxing Travel Assistant). Ask me about attractions, food, transport, hotels, budgets, or itineraries for 200 cities across China.",
        "intro": "I'm 万里须行旅游助手 (Wanli Xuxing Travel Assistant), your travel guide for 200 cities across China. Ask me about attractions, food, transport, hotels, budgets, or itineraries.",
        "continue_hint": ' (Reply "continue" for the rest)',
        "timeout_wechat": "This one takes a bit longer to check. Please send it again in a moment~",
        "timeout_api": "The AI assistant is temporarily unavailable. Please try again later.",
        "busy": "Quite a few people are asking right now. Please try again shortly~",
        "rate_limit": "You're asking a bit fast. Please wait a moment and try again.",
        "non_text": 'Please send a text question, e.g. "How to plan 3 days in Guilin?"',
        "fallback": "Sorry, something went wrong on my side. Please try again later.",
        "blocked_l3": "Please keep it civil. I'm happy to help with Guilin travel questions, but I don't accept personal attacks. Feel free to ask about attractions, itineraries, or food.",
        "blocked_l2": "If you run into a problem during your trip, please keep your receipts and contact the attraction or official channels. You can also tell me what happened and I'll help you find a better plan.",
    },
    "ja": {
        "no_kb": "すみません、その内容はまだよく分かりません。桂林の観光について別の質問をどうぞ～",
        "chat_fallback": "こんにちは～万里须行旅游助手（ワンリシューシン旅行アシスタント）です。全国 200 都市の観光地、グルメ、交通、宿泊、予算、日程など何でも聞いてください～",
        "intro": "万里须行旅游助手（ワンリシューシン旅行アシスタント）です。全国 200 都市の観光地、グルメ、交通、宿泊、予算、日程の質問にお答えします～",
        "continue_hint": "（「続き」と送ると続きを表示します）",
        "timeout_wechat": "確認に少し時間がかかっています。もう一度送ってください～",
        "timeout_api": "AIアシスタントは一時的に応答できません。しばらくしてからお試しください。",
        "busy": "現在質問が集中しています。しばらくしてからお試しください～",
        "rate_limit": "質問のペースが少し早いです。少し待ってからお試しください。",
        "non_text": "テキストで質問してください。例：「桂林3日間のモデルコースは？」",
        "fallback": "申し訳ありません、こちらで少し問題が発生しました。しばらくしてからお試しください。",
        "blocked_l3": "言葉づかいにご注意ください。桂林旅行の質問には喜んでお答えしますが、人格攻撃は受け付けられません。観光地や日程、グルメなどについてお気軽にどうぞ。",
        "blocked_l2": "旅先で問題が発生した場合は、証憑を保管し、景区または公式窓口にご連絡ください。状況を教えていただければ、より良いプランを一緒に考えます。",
    },
    "ko": {
        "no_kb": "그 내용은 아직 잘 모르겠어요. 구이린 여행에 관한 다른 질문을 해 주세요~",
        "chat_fallback": "안녕하세요~ 万里须行旅游助手(완리쉬싱 여행 도우미)입니다. 전국 200개 도시의 관광지, 음식, 교통, 숙박, 예산, 일정 등 무엇이든 물어보세요~",
        "intro": "万里须行旅游助手(완리쉬싱 여행 도우미)입니다. 전국 200개 도시의 관광지, 음식, 교통, 숙박, 예산, 일정에 대해 물어보세요~",
        "continue_hint": " (「계속」이라고 보내면 이어서 보여드려요)",
        "timeout_wechat": "이 질문은 확인에 조금 시간이 걸려요. 잠시 후 다시 보내 주세요~",
        "timeout_api": "AI 도우미가 일시적으로 응답할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        "busy": "지금 질문이 많은 편이에요. 잠시 후 다시 시도해 주세요~",
        "rate_limit": "질문 속도가 조금 빨라요. 잠시 기다렸다가 다시 시도해 주세요.",
        "non_text": "텍스트로 질문해 주세요. 예: 「구이린 3일 일정 추천」",
        "fallback": "죄송해요, 제 쪽에 잠시 문제가 생겼어요. 잠시 후 다시 시도해 주세요.",
        "blocked_l3": "바른 말을 사용해 주세요. 구이린 여행 질문에는 기꺼이 답해 드리지만 인신공격은 받아들일 수 없어요. 관광지, 일정, 음식 등에 대해 편하게 물어보세요.",
        "blocked_l2": "여행 중 문제가 생기면 증빙을 보관하고 관광지나 공식 채널로 문의해 주세요. 상황을 알려주시면 더 나은 일정을 함께 찾아드릴게요.",
    },
}

_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")

_GREETING_RE = re.compile(
    r"^(你好|您好|hi|hello|hey|在吗|哈喽|嗨|こんにちは|こんばんは|おはよう|안녕|안녕하세요)", re.I
)


def detect_lang(text):
    """识别问题语言：zh / en / ja / ko；识别不到默认 zh。"""
    t = str(text or "")
    if _KANA_RE.search(t):
        return "ja"
    if _HANGUL_RE.search(t):
        return "ko"
    if _HAN_RE.search(t):
        return "zh"
    if _LATIN_RE.search(t):
        return "en"
    return DEFAULT_LANG


def t(key, lang=DEFAULT_LANG):
    """取某语言的固定话术；语言未知时回落中文。"""
    bucket = TEXTS.get(lang) or TEXTS[DEFAULT_LANG]
    return bucket.get(key) or TEXTS[DEFAULT_LANG][key]


def reply_language(lang):
    """提示词里使用的语言名称。"""
    return LANGUAGE_NAMES.get(lang, LANGUAGE_NAMES[DEFAULT_LANG])


def is_greeting(text):
    """是否是打招呼/寒暄类短句（用于无检索结果时的友好兜底）。"""
    return bool(_GREETING_RE.match(str(text or "").strip()))


_SELF_INTRO_RE = re.compile(
    r"(你是谁|你叫什么|你叫啥|你是什么(机器人|助手|ai|东西)?|介绍.{0,4}自己|自我介绍|"
    r"你是(谁|什么|ai|机器人)|你的名字|你有哪些功能|你能做什么|"
    r"who are you|what are you|your name|introduce yourself|"
    r"誰ですか|あなたは誰|何者ですか|自己紹介|"
    r"누구세요|누구야|당신은 누구|자기소개)",
    re.I,
)


def is_self_intro(text):
    """是否在问「你是谁 / 你能做什么」类自我介绍问题。"""
    return bool(_SELF_INTRO_RE.search(str(text or "")))


# 续问短语（去掉空白与标点后整句匹配，避免拦截正常问题）
_CONT_PHRASES = (
    "然后呢", "然后", "继续", "接着说", "接着讲", "接着说呢", "继续说", "往下说",
    "后面呢", "接下来呢", "再然后呢", "还有呢", "继续吧", "继续啊", "接着", "下一个",
    "接着说吧", "继续说吧", "接着说下去", "后面", "接下来", "还有吗", "接着来",
    "whatelse", "goon", "continue", "andthen", "next", "moredetails", "nextone",
    "続き", "続きを見せて", "続きを教えて", "次は", "それで", "もっと", "もっと見せて",
    "그다음", "그다음은", "계속", "다음", "다음은", "또뭐", "더보여줘",
)
_CONT_STRIP_RE = re.compile(r"[\s\?？!！。.,，~～…、:：\"'“”‘’]+")
_CONT_FULL_RE = re.compile(r"^(?:" + "|".join(re.escape(p) for p in _CONT_PHRASES) + r")$", re.I)


def is_continuation(text):
    """是否是「然后呢 / 继续 / 接着说」类短续问（整句匹配）。"""
    cleaned = _CONT_STRIP_RE.sub("", str(text or "")).lower()
    if not cleaned:
        return False
    return bool(_CONT_FULL_RE.match(cleaned))


# ==================== 跨语言检索关键词映射 ====================
# 中文原文里直接出现的地点/关键词（日文汉字有时与中文同形，也能直接命中）
_ZH_TERMS = [
    "桂林", "象鼻山", "芦笛岩", "漓江", "阳朔", "遇龙河", "龙脊梯田", "龙脊",
    "两江四湖", "东西巷", "兴坪", "杨堤", "竹筏", "游船", "门票", "开放时间",
    "住宿", "美食", "小吃", "交通", "行程", "预算", "景点", "好玩", "推荐",
]

# 外语短语 → 中文检索词（英文按词边界匹配，日韩按子串匹配）
_GLOSSARY = [
    # English
    ("elephant trunk hill", "象鼻山"), ("elephant hill", "象鼻山"),
    ("reed flute cave", "芦笛岩"),
    ("li river", "漓江"), ("li jiang", "漓江"),
    ("yulong river", "遇龙河"), ("yulong", "遇龙河"),
    ("longji", "龙脊梯田"),
    ("two rivers and four lakes", "两江四湖"), ("two rivers four lakes", "两江四湖"),
    ("east west street", "东西巷"), ("dongxi", "东西巷"),
    ("west street", "阳朔西街"),
    ("xingping", "兴坪"), ("yangdi", "杨堤"),
    ("yangshuo", "阳朔"), ("guilin", "桂林"),
    ("bamboo raft", "竹筏"), ("raft", "竹筏"), ("cruise", "游船"), ("boat", "游船"),
    ("opening hours", "开放时间"), ("open hours", "开放时间"), ("opening time", "开放时间"),
    ("ticket", "门票"), ("how much", "多少钱"), ("price", "多少钱"), ("cost", "多少钱"),
    ("hotel", "住宿 酒店"), ("hostel", "住宿"), ("where to stay", "住宿"), ("accommodation", "住宿"),
    ("stay", "住宿"), ("sleep", "住宿"),
    ("food", "美食"), ("eat", "美食 好吃"), ("restaurant", "美食 小吃"), ("snack", "小吃"),
    ("sightseeing", "景点"), ("scenic", "景点"), ("visit", "景点"), ("trip", "行程"), ("tour", "行程"),
    ("airport", "机场"), ("train", "高铁"), ("high-speed", "高铁"), ("bus", "大巴"),
    ("transport", "交通"), ("how to get", "怎么去"), ("how to go", "怎么去"), ("how do i get", "怎么去"),
    ("itinerary", "行程 怎么玩"), ("plan", "行程 安排"), ("schedule", "行程"), ("days", "行程 天"),
    ("budget", "预算"), ("attraction", "景点"), ("sight", "景点"), ("spot", "景点"),
    ("recommend", "推荐"),
    # 日本語
    ("陽朔", "阳朔"), ("遇竜河", "遇龙河"), ("遇龍河", "遇龙河"),
    ("龍脊", "龙脊梯田"), ("竜脊", "龙脊梯田"),
    ("両江四湖", "两江四湖"), ("東西巷", "东西巷"), ("漓江クルーズ", "漓江 游船"),
    ("観光", "景点"), ("見どころ", "景点"), ("おすすめ", "推荐"), ("人気", "推荐"),
    ("グルメ", "美食"), ("食べ", "美食 好吃"), ("食事", "美食"), ("料理", "美食"),
    ("ホテル", "住宿 酒店"), ("宿泊", "住宿"), ("泊ま", "住宿"),
    ("交通", "交通"), ("行き方", "怎么去"), ("アクセス", "交通 怎么去"),
    ("空港", "机场"), ("電車", "高铁"), ("バス", "大巴"),
    ("料金", "门票 多少钱"), ("値段", "门票 多少钱"), ("いくら", "多少钱"), ("チケット", "门票"),
    ("営業時間", "开放时间"), ("何時", "开放时间"), ("開園", "开放时间"),
    ("日程", "行程"), ("ルート", "路线 行程"), ("プラン", "行程 安排"), ("旅程", "行程"),
    ("何日", "行程 天"), ("日間", "行程 天"),
    ("予算", "预算"),
    # 한국어
    ("구이린", "桂林"), ("계림", "桂林"),
    ("상비산", "象鼻山"), ("코끼리코", "象鼻山"),
    ("루디암", "芦笛岩"), ("노적암", "芦笛岩"),
    ("리장", "漓江"), ("리 강", "漓江"),
    ("양숴", "阳朔"), ("양삭", "阳朔"),
    ("위룽허", "遇龙河"), ("위룽강", "遇龙河"),
    ("룽지", "龙脊梯田"), ("용척", "龙脊梯田"),
    ("량장쓰후", "两江四湖"), ("두 강 네 호수", "两江四湖"),
    ("시지에", "东西巷"), ("둥시샹", "东西巷"),
    ("웨스트 스트리트", "阳朔西街"),
    ("관광", "景点"), ("명소", "景点"), ("추천", "推荐"),
    ("음식", "美食"), ("먹거리", "美食 好吃"), ("식당", "美食"), ("맛집", "美食 好吃"), ("분식", "小吃"),
    ("호텔", "住宿 酒店"), ("숙소", "住宿"), ("숙박", "住宿"),
    ("교통", "交通"), ("공항", "机场"), ("기차", "高铁"), ("버스", "大巴"),
    ("어떻게 가", "怎么去"), ("가는 법", "怎么去"),
    ("입장료", "门票 多少钱"), ("티켓", "门票"), ("얼마", "多少钱"), ("요금", "多少钱"),
    ("운영시간", "开放时间"), ("몇 시", "开放时间"), ("개장", "开放时间"),
    ("일정", "行程"), ("코스", "行程 路线"), ("며칠", "行程 天"),
    ("예산", "预算"),
]


def _has_term(text_lower, term):
    """英文短语按词边界匹配，中日韩按子串匹配。"""
    if re.search(r"[a-z]", term):
        pattern = r"(?<![a-z])" + re.escape(term) + r"(?![a-z])"
        return re.search(pattern, text_lower) is not None
    return term in text_lower


def localize_query(text, lang=DEFAULT_LANG):
    """把外语问题映射成中文检索关键词串（空格分隔）；无命中返回空串。

    仅用于本地 BM25/向量检索、意图路由和 Dify 检索关键词提示，
    不改变发给模型的原始问题（模型看到的仍是用户原话）。
    """
    raw = str(text or "")
    if lang == "zh":
        return raw
    lower = raw.lower()
    terms = []
    for zh in _ZH_TERMS:
        if zh in raw and zh not in terms:
            terms.append(zh)
    for phrase, zh_terms in _GLOSSARY:
        if _has_term(lower, phrase):
            for zh in zh_terms.split():
                if zh not in terms:
                    terms.append(zh)
    return " ".join(terms)
