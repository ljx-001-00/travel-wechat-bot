# -*- coding: utf-8 -*-
"""Flask 入口：公众号回调 /wechat/callback、JSON 接口 /api/chat、健康检查 /health。"""

import hmac
import json
import logging
import os
import re
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request

_BASE_DIR = Path(__file__).resolve().parent
load_dotenv(_BASE_DIR / ".env")

from db import Database
from dify_client import DifyClient, DifyError, DifyTimeout
import i18n
from intent_router import (
    asks_transport_direction, blocked_reply, detect_sensitive, is_fact_query, parse_days, route_intent,
)
from llm_client import DeepSeekClient, LLMError, LLMTimeout
from rag_service import RagService
from wechat_adapter import (
    ReplyCache, WeChatCipher, build_text_reply, parse_xml, verify_signature,
)

logger = logging.getLogger(__name__)

# 固定话术（兜底/限流/敏感/欢迎语等）按语言从中英日韩 i18n.TEXTS 取

_MAX_MESSAGE_CHARS = 500
_FACT_INTENT = {"spot": "spots", "transport": "transport", "hotel": "hotel"}

_SYSTEM_PROMPT = (
    "你是桂林旅游问答助手，只基于给定的参考资料回答用户问题。\n"
    "要求：\n"
    "1. 只使用参考资料中的信息，资料里没有就回答「这个我还不太清楚」，不要编造；\n"
    "2. 涉及票价、开放时间、班次时，必须注明「以官方为准」；参考资料中的价格多为估算，"
    "回答时用「约/参考」表述，不要写成确定票价；\n"
    "3. 不编造景点、班次和价格；\n"
    "4. 订票、支付类问题，引导用户通过官方渠道办理；\n"
    "5. 回复不超过 {max_chars} 字。"
)
_ITINERARY_JSON_HINT = (
    "请只输出严格 JSON（不要 markdown 代码块），格式："
    '{"reply": "行程文字摘要", "days": [{"day": 1, "city": "桂林", '
    '"items": [{"time": "上午", "name": "象鼻山", "note": "游玩约1小时"}]}]}。\n'
    "日程天数：{days} 天；如果用户已经去过某些城市，请避免重复推荐那些城市的核心景点。\n"
)


def _env_int(name, default):
    """读整型环境变量，非法值回退默认值。"""
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    """读浮点环境变量，非法值回退默认值。"""
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _format_context(chunks):
    """把检索段落拼成提示词里的参考资料块。"""
    return "\n".join("[%d] %s" % (i, c["text"]) for i, c in enumerate(chunks, start=1))


def _format_fact_reply(fact):
    """把 travel_facts 一行拼成直答话术（毫秒级，不调模型）。"""
    parts = ["%s（%s）" % (fact.get("name", ""), fact.get("city", ""))]
    if fact.get("open_time"):
        parts.append("开放时间：%s" % fact["open_time"])
    if fact.get("ticket"):
        parts.append("门票：%s" % fact["ticket"])
    if fact.get("note"):
        parts.append(fact["note"])
    text = "；".join(parts)
    if "以官方为准" not in text:
        text += "（具体以官方为准）"
    return text + "。"


def _strip_code_fence(raw):
    """去掉模型偶尔包上的 markdown 代码块围栏。"""
    text = str(raw or "").strip()
    return re.sub(r"^```(?:json|text)?\s*|\s*```$", "", text, flags=re.S).strip()


def _truncate(text, max_chars):
    """超长截断并加省略号（公众号短答硬约束）。"""
    text = str(text or "").strip()
    if max_chars and len(text) > max_chars:
        return text[: max_chars - 1] + "…"
    return text


def _extract_itinerary(raw):
    """从模型输出解析行程 JSON，返回 (reply, itinerary)；解析失败返回 (None, None)。"""
    text = _strip_code_fence(raw)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None, None
    try:
        data = json.loads(text[start:end + 1])
    except Exception:  # noqa: BLE001
        return None, None
    days = data.get("days")
    if not isinstance(days, list) or not days:
        return None, None
    cleaned = []
    for idx, day in enumerate(days, start=1):
        if not isinstance(day, dict):
            continue
        items = []
        for it in day.get("items") or []:
            if isinstance(it, dict):
                items.append({
                    "time": str(it.get("time", "")),
                    "name": str(it.get("name", "")),
                    "note": str(it.get("note", "")),
                })
        cleaned.append({
            "day": int(day.get("day") or idx),
            "city": str(day.get("city", "")),
            "items": items,
        })
    if not cleaned:
        return None, None
    reply = str(data.get("reply", "") or "").strip()
    return reply or None, {"days": cleaned}


def _itinerary_text(itinerary):
    """行程 JSON 压成一段紧凑文本（解析成功但没给 reply 时兜底）。"""
    lines = []
    for day in itinerary.get("days", []):
        names = "、".join(
            (("%s %s" % (it["time"], it["name"])).strip()) for it in day.get("items", [])
        )
        lines.append("D%d %s：%s" % (day["day"], day.get("city", ""), names))
    return "；".join(lines)


def _reply_max_chars(channel, intent, lang):
    """各渠道/语言/意图的回复字数上限（公众号 5 秒短答；英文按字符算更紧，放宽上限）。"""
    if channel != "wechat":
        return 600
    if lang == "en":
        return 240 if intent == "itinerary" else 220
    return 150 if intent == "itinerary" else 120


def _build_messages(message, intent, chunks, history, max_chars, want_json, days, visited_cities,
                    lang="zh", template_skeleton=None):
    """拼装系统提示词与用户消息（参考资料/行程骨架 + 历史摘要 + 问题 + 回复语言要求）。"""
    system = _SYSTEM_PROMPT.format(max_chars=max_chars)
    system += "\n6. 回复语言：%s（必须用与用户问题相同的语言回答）。" % i18n.reply_language(lang)
    if intent == "itinerary":
        system += "\n本次是行程规划任务：每天最多 4 个停靠点，每个停靠点一句话，直接给按天要点。"
        if template_skeleton:
            system += "\n已命中行程模板骨架，只需在骨架上润色措辞、控制字数，不要新增或替换模板外的景点。"
    if want_json:
        visited = "、".join(str(x) for x in visited_cities) if visited_cities else "无"
        system += "\n" + _ITINERARY_JSON_HINT.replace("{days}", str(days))
        system += "用户已去过的城市：%s。" % visited
    if template_skeleton:
        parts = ["行程模板骨架（必须按此骨架润色，不要替换景点）：\n" + template_skeleton]
    else:
        parts = ["参考资料：\n" + _format_context(chunks)]
    if history:
        parts.append("对话历史摘要（用于理解指代）：\n" + history)
    parts.append("用户问题：" + message)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _build_instruction(intent, history, channel, max_chars, want_json, days, visited_cities,
                       lang="zh", template_skeleton=None):
    """拼装发给 Dify 工作流的补充要求（字数、语言、行程格式、对话历史摘要）。

    这些内容放在 instruction 输入里，不混进 query，避免干扰 Dify 知识库检索。
    """
    parts = [
        "回复语言：%s（必须用与用户问题相同的语言回答）。" % i18n.reply_language(lang)
    ]
    if channel == "wechat":
        parts.append(
            "回复渠道：微信公众号被动回复，须在 5 秒内完成，请直接给结论，不超过 %d 字。" % max_chars
        )
    else:
        parts.append("回复渠道：JSON 接口，回答不超过 %d 字。" % max_chars)
    parts.append("意图：%s。" % intent)
    if want_json:
        visited = "、".join(str(x) for x in visited_cities) if visited_cities else "无"
        parts.append(
            "本次是行程规划任务，日程天数 %d 天；每天最多 4 个停靠点、每个点一句话；"
            "用户已去过的城市：%s，避免重复推荐这些城市的核心景点。" % (days, visited)
        )
        parts.append(
            "只输出严格 JSON（不要 markdown 代码块），格式："
            '{"reply": "行程文字摘要", "days": [{"day": 1, "city": "桂林", '
            '"items": [{"time": "上午", "name": "象鼻山", "note": "游玩约1小时"}]}]}'
        )
    elif intent == "itinerary":
        parts.append(
            "本次是行程规划任务，日程天数 %d 天；每天最多 4 个停靠点、每个点一句话，请给出精简行程（每天一行）。"
            % days
        )
    if template_skeleton:
        parts.append(
            "已命中行程模板骨架，请只基于骨架润色措辞、控制字数，不要新增或替换模板外的景点：\n"
            + template_skeleton
        )
    if history:
        parts.append("对话历史摘要（用于理解指代）：\n" + history)
    return "\n".join(parts)


class _RateLimiter:
    """内存滑动窗口限流：每个 key 每 60 秒最多 limit 次。"""

    def __init__(self, limit):
        self.limit = int(limit)
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key, now=None):
        """返回是否放行；超限的请求不计数。"""
        if self.limit <= 0:
            return True
        now = time.time() if now is None else now
        with self._lock:
            dq = self._hits[key]
            while dq and now - dq[0] > 60.0:
                dq.popleft()
            if len(dq) >= self.limit:
                return False
            dq.append(now)
            return True


def create_app(llm_client=None, rag_service=None, dify_client=None):
    """创建 Flask 应用；测试可注入 rag_service / llm_client / dify_client。

    生成模式由 GENERATION_MODE 决定（dify / local）；未设置时看 DIFY_API_KEY：
    有 key 走 Dify 云端工作流，没有则走本地 RAG + DeepSeek。
    """
    app = Flask(__name__)
    mode = (os.environ.get("GENERATION_MODE", "") or "").strip().lower()
    if not mode:
        mode = "dify" if os.environ.get("DIFY_API_KEY") else "local"
    use_dify = mode == "dify"
    db = Database(os.environ.get("DB_PATH") or str(_BASE_DIR / "travel.db"))
    rag = rag_service or RagService()
    llm = llm_client or DeepSeekClient()
    dify = (dify_client or DifyClient()) if use_dify else None
    rate_limiter = _RateLimiter(_env_int("RATE_LIMIT_PER_MIN", 10))

    session_cache = {}
    session_lock = threading.Lock()
    reply_cache = ReplyCache()
    inflight = {"count": 0}
    inflight_lock = threading.Lock()

    app.extensions["db"] = db
    app.extensions["rag"] = rag
    app.extensions["use_dify"] = use_dify

    # ==================== 会话摘要（内存 + SQLite 双写）====================
    def get_session(openid):
        """取会话摘要：先读内存，未命中再读 SQLite 并回填。"""
        with session_lock:
            if openid in session_cache:
                return session_cache[openid]
        try:
            summary = db.get_session(openid) or ""
        except Exception:  # noqa: BLE001
            summary = ""
        with session_lock:
            session_cache[openid] = summary
        return summary

    def update_session(openid, question, reply):
        """追加一轮问答摘要，只保留最近 2 轮；内存与 SQLite 双写。"""
        entry = ("问：%s｜答：%s" % (question[:60], reply[:80])).replace("\n", " ").strip()
        old = get_session(openid) or ""
        lines = [x for x in old.split("\n") if x.strip()]
        lines.append(entry)
        new_summary = "\n".join(lines[-2:])
        with session_lock:
            session_cache[openid] = new_summary
        try:
            db.save_session(openid, new_summary)
        except Exception:  # noqa: BLE001
            logger.exception("保存会话摘要失败")
        return new_summary

    def safe_log(openid, message, reply, intent, latency_ms, channel):
        """写 qa_log；落库失败只记日志，不影响回复。"""
        try:
            db.insert_qa_log(openid, message, reply, intent, latency_ms, channel=channel)
        except Exception:  # noqa: BLE001
            logger.exception("写入 qa_log 失败")

    # ==================== 核心问答链路 ====================
    def answer(openid, message, visited_cities=None, channel="api", deadline=None):
        """完整问答链路；任何异常都转兜底文案，不向外抛。"""
        t0 = time.monotonic()
        intent = "chat"
        visited_cities = visited_cities or []
        message = str(message or "").strip()[:_MAX_MESSAGE_CHARS]
        lang = i18n.detect_lang(message)
        localize = (lambda s: s) if lang == "zh" else (lambda s: i18n.localize_query(s, lang))
        localized = localize(message)
        route_text = localized or message

        def finished(reply, final_intent, itinerary=None):
            latency_ms = int((time.monotonic() - t0) * 1000)
            safe_log(openid, message, reply, final_intent, latency_ms, channel)
            return {
                "reply": reply,
                "intent": final_intent,
                "itinerary": itinerary,
                "latency_ms": latency_ms,
            }

        try:
            # 1. 敏感拦截（不调模型）
            level = detect_sensitive(message)
            if level:
                return finished(blocked_reply(level, lang), "blocked")

            # 2. 结构化直答：中文问题查 travel_facts（毫秒级模板）；
            #    外语问题不套中文模板，交给后面检索+模型用同语言回答
            if lang == "zh" and is_fact_query(message):
                fact = db.match_fact(message, prefer_transport=asks_transport_direction(message))
                if fact:
                    intent = _FACT_INTENT.get(fact.get("type"), "spots")
                    reply = _format_fact_reply(fact)
                    if channel == "wechat":
                        reply = _truncate(reply, 120)
                    update_session(openid, message, reply)
                    return finished(reply, intent)

            # 3. 意图路由（外语用映射出的中文关键词路由）
            intent = route_intent(route_text)
            history = get_session(openid)
            days = parse_days(message)
            max_chars = _reply_max_chars(channel, intent, lang)
            want_json = channel == "api" and intent == "itinerary"
            # LLM 超时预算：默认 4.2s（env LLM_TIMEOUT_S），公众号链路再受 5 秒总预算约束
            timeout = _env_float("LLM_TIMEOUT_S", 4.2)
            if deadline is not None:
                timeout = min(timeout, deadline - time.monotonic())
                if timeout <= 0.05:
                    raise LLMTimeout("微信 5 秒预算已用尽")

            # 行程两段式：先查本地行程模板骨架（毫秒级），命中则 LLM 只润色/格式化，未命中再全量生成
            template_skeleton = None
            if intent == "itinerary":
                tpl = rag.get_itinerary_template(days, hint_text=route_text)
                if tpl:
                    template_skeleton = tpl["text"]
                    logger.info("行程模板命中: %s（%s 天）", tpl.get("section"), days)

            # 4. 生成：Dify 云端工作流（检索 + DeepSeek）或本地 RAG + DeepSeek
            if use_dify:
                dify_query = message
                if lang != "zh" and localized:
                    dify_query = "%s\n（检索关键词：%s）" % (message, localized)
                instruction = _build_instruction(
                    intent, history, channel, max_chars, want_json,
                    days, visited_cities, lang=lang, template_skeleton=template_skeleton,
                )
                try:
                    raw = dify.run_workflow(
                        query=dify_query, user=openid, instruction=instruction, timeout=timeout
                    )
                except DifyTimeout as exc:
                    raise LLMTimeout(str(exc)) from exc
            else:
                if template_skeleton:
                    chunks = [{
                        "source": tpl.get("source", ""),
                        "top_section": tpl.get("top_section", ""),
                        "section": tpl.get("section", ""),
                        "text": template_skeleton,
                    }]
                else:
                    chunks = rag.search(route_text, top_k=4, intent=intent)
                if not chunks:
                    if intent == "chat" and i18n.is_greeting(message):
                        reply = i18n.t("chat_fallback", lang)
                    else:
                        reply = i18n.t("no_kb", lang)
                    update_session(openid, message, reply)
                    return finished(reply, intent)
                messages = _build_messages(
                    message, intent, chunks, history, max_chars, want_json,
                    days, visited_cities, lang=lang, template_skeleton=template_skeleton,
                )
                if channel == "wechat":
                    max_tokens = _env_int("WECHAT_MAX_TOKENS", 220)
                else:
                    max_tokens = 600 if intent == "itinerary" else 400
                raw = llm.chat(messages, timeout=timeout, max_tokens=max_tokens, temperature=0.3)

            itinerary = None
            if want_json:
                reply_json, itinerary = _extract_itinerary(raw)
                if itinerary is None:
                    reply = _strip_code_fence(raw)
                else:
                    reply = reply_json or _itinerary_text(itinerary)
            else:
                reply = _strip_code_fence(raw)
            reply = _truncate(reply, max_chars)
            update_session(openid, message, reply)
            return finished(reply, intent, itinerary)

        except LLMTimeout:
            logger.warning("LLM 超时 openid=%s channel=%s", openid, channel)
            fallback = i18n.t("timeout_wechat" if channel == "wechat" else "timeout_api", lang)
            return finished(fallback, intent)
        except LLMError as exc:
            logger.warning("LLM 调用失败 openid=%s channel=%s: %s", openid, channel, exc)
            fallback = i18n.t("timeout_wechat" if channel == "wechat" else "timeout_api", lang)
            return finished(fallback, intent)
        except DifyError as exc:
            logger.warning("Dify 调用失败 openid=%s channel=%s: %s", openid, channel, exc)
            fallback = i18n.t("timeout_wechat" if channel == "wechat" else "timeout_api", lang)
            return finished(fallback, intent)
        except Exception:  # noqa: BLE001
            logger.exception("问答处理异常 openid=%s channel=%s", openid, channel)
            return finished(i18n.t("fallback", lang), intent)

    # ==================== 路由 ====================
    @app.route("/health")
    def health():
        """健康检查：索引块数 + 数据库连通性。"""
        try:
            db.ping()
            db_status = "ok"
        except Exception:  # noqa: BLE001
            db_status = "error"
        return jsonify({"status": "ok", "kb_chunks": rag.kb_chunks, "db": db_status})

    @app.route("/api/chat", methods=["POST"])
    def api_chat():
        """JSON 问答接口（小程序 / 调试用），TRAVEL_API_KEY（兼容旧名 API_KEY）非空时校验 X-API-Key。"""
        api_key = os.environ.get("TRAVEL_API_KEY") or os.environ.get("API_KEY", "")
        if api_key:
            given = request.headers.get("X-API-Key", "")
            if not hmac.compare_digest(given, api_key):
                return jsonify({"error": "unauthorized"}), 401
        payload = request.get_json(silent=True) or {}
        openid = str(payload.get("openid") or "").strip()
        message = str(payload.get("message") or "").strip()
        if not openid or not message:
            return jsonify({"error": "invalid_request", "detail": "openid 和 message 必填"}), 400
        visited = payload.get("visited_cities") or []
        if not isinstance(visited, list):
            visited = []
        if not rate_limiter.allow("api:" + openid):
            lang = i18n.detect_lang(message)
            return jsonify({"reply": i18n.t("rate_limit", lang), "intent": "chat", "itinerary": None, "latency_ms": 0})
        result = answer(openid, message, visited_cities=visited, channel="api")
        return jsonify(result)

    @app.route("/wechat/callback", methods=["GET", "POST"])
    def wechat_callback():
        """公众号回调：GET 验签回 echostr，POST 解析 XML 并 5 秒内被动回复 XML。"""
        token = os.environ.get("WECHAT_TOKEN", "")
        signature = request.args.get("signature", "")
        timestamp = request.args.get("timestamp", "")
        nonce = request.args.get("nonce", "")
        if not verify_signature(token, signature, timestamp, nonce):
            return Response("Error: Invalid signature", status=403, mimetype="text/plain")
        if request.method == "GET":
            return Response(request.args.get("echostr", ""), mimetype="text/plain")

        # ---- POST：解析微信消息（明文 / 兼容 / 安全模式按请求自适应）----
        # 仅当 query encrypt_type=aes 或推送 XML 含 Encrypt 字段时才解密；回复只在本次
        # 请求是密文时才加密。避免「已配 WECHAT_AES_KEY、后台仍是明文推送」时解密失败静默丢回复。
        cipher = None
        try:
            raw = request.get_data(as_text=True)
            aes_key = os.environ.get("WECHAT_AES_KEY", "")
            encrypt_type = (request.args.get("encrypt_type") or "").strip().lower()
            probe = None
            try:
                probe = parse_xml(raw)
            except Exception:  # noqa: BLE001
                probe = None
            has_encrypt_field = bool(probe and probe.get("Encrypt"))
            is_encrypted = encrypt_type == "aes" or has_encrypt_field
            if is_encrypted and aes_key:
                cipher = WeChatCipher(token, aes_key, os.environ.get("WECHAT_APPID", ""))
                raw = cipher.decrypt(raw, request.args.get("msg_signature", ""), timestamp, nonce)
                msg = parse_xml(raw)
            else:
                if is_encrypted and not aes_key:
                    logger.warning("收到加密推送但未配置 WECHAT_AES_KEY，无法解密")
                msg = probe if probe is not None else parse_xml(raw)
        except Exception:  # noqa: BLE001
            logger.exception("解析微信消息失败")
            return Response("success", mimetype="text/plain")

        from_user = msg.get("FromUserName", "")
        to_user = msg.get("ToUserName", "")
        msg_type = msg.get("MsgType", "")
        msg_id = msg.get("MsgId", "")

        def xml_reply(text):
            """按当前模式组装被动回复 XML（安全模式加密）。"""
            xml = build_text_reply(from_user, to_user, text)
            if cipher is not None:
                return cipher.encrypt(xml, nonce, timestamp)
            return xml

        if msg_type != "text":
            return Response(xml_reply(i18n.t("non_text", "zh")), mimetype="application/xml")

        content = msg.get("Content", "")
        lang = i18n.detect_lang(content)

        # 微信重试同一 MsgId：直接复用上次回复，不再调模型/落库
        cached = reply_cache.get(msg_id)
        if cached is not None:
            return Response(xml_reply(cached), mimetype="application/xml")

        if not rate_limiter.allow("wechat:" + from_user):
            return Response(xml_reply(i18n.t("rate_limit", lang)), mimetype="application/xml")

        max_conc = _env_int("WECHAT_MAX_CONCURRENCY", 8)
        with inflight_lock:
            if inflight["count"] >= max_conc:
                over = True
            else:
                inflight["count"] += 1
                over = False
        if over:
            return Response(xml_reply(i18n.t("busy", lang)), mimetype="application/xml")

        try:
            budget = _env_float("WECHAT_SYNC_TIMEOUT", 4.2)
            deadline = time.monotonic() + budget
            result = answer(from_user, content, channel="wechat", deadline=deadline)
            reply_text = result["reply"]
        except Exception:  # noqa: BLE001
            logger.exception("公众号问答异常")
            reply_text = i18n.t("timeout_wechat", lang)
        finally:
            with inflight_lock:
                inflight["count"] -= 1

        reply_cache.set(msg_id, reply_text)
        return Response(xml_reply(reply_text), mimetype="application/xml")

    return app


def main():
    """启动服务：waitress 单进程多线程，后台预热嵌入模型。"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    application = create_app()
    rag = application.extensions["rag"]
    use_dify = application.extensions["use_dify"]
    if not use_dify:
        threading.Thread(target=rag.warm_up, daemon=True).start()
    port = _env_int("PORT", 8080)
    from waitress import serve
    logger.info(
        "travel_api 启动: http://0.0.0.0:%d（生成模式=%s，知识库 %d 块）",
        port, "dify" if use_dify else "local", rag.kb_chunks,
    )
    serve(application, host="0.0.0.0", port=port, threads=8)


if __name__ == "__main__":
    main()
