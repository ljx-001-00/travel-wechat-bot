# -*- coding: utf-8 -*-
"""跑 questions_guilin.json 的 30 个验收问题，输出答复清单供人工抽查。

用法：
  python run_questions.py                      # 走 /api/chat（需要 .env 里的 DeepSeek 配置）
  python run_questions.py --mock               # 不调真模型，只验证链路
  python run_questions.py --channel wechat --mock   # 模拟微信 XML 回调走公众号链路
  python run_questions.py --out answers_guilin.json
"""

import argparse
import hashlib
import json
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_BASE_DIR))

from app import create_app  # noqa: E402
from intent_router import parse_days  # noqa: E402


class MockLLM:
    """--mock 模式用的假模型：返回结构合法的固定答复，不耗额度。"""

    def chat(self, messages, timeout=20.0, max_tokens=600, temperature=0.3):
        system = messages[0]["content"] if messages else ""
        if "只输出严格 JSON" in system:
            days = parse_days(messages[-1]["content"])
            payload = {
                "reply": "D1 象鼻山、东西巷；D2 漓江到阳朔（mock 行程）",
                "days": [
                    {"day": i, "city": "桂林", "items": [
                        {"time": "上午", "name": "象鼻山", "note": "游玩约1小时"},
                        {"time": "下午", "name": "东西巷", "note": "逛街"},
                    ]}
                    for i in range(1, days + 1)
                ],
            }
            return json.dumps(payload, ensure_ascii=False)
        return "（mock 回答）已根据参考资料生成简短答复。"


def _sign(token, timestamp, nonce):
    return hashlib.sha1("".join(sorted([token, timestamp, nonce])).encode("utf-8")).hexdigest()


def _ask_wechat(client, question, msg_id, token):
    """用测试客户端模拟一次微信文本消息回调，返回 (content, intent_guess)。"""
    timestamp, nonce = str(int(time.time())), "nonce_%s" % msg_id
    xml = (
        "<xml><ToUserName><![CDATA[gh_eval]]></ToUserName>"
        "<FromUserName><![CDATA[openid_eval]]></FromUserName>"
        "<CreateTime>%d</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content><![CDATA[%s]]></Content>"
        "<MsgId>%s</MsgId></xml>"
    ) % (int(time.time()), question, msg_id)
    resp = client.post(
        "/wechat/callback",
        query_string={
            "signature": _sign(token, timestamp, nonce),
            "timestamp": timestamp,
            "nonce": nonce,
        },
        data=xml.encode("utf-8"),
        content_type="application/xml",
    )
    root = ET.fromstring(resp.get_data(as_text=True))
    fields = {c.tag: (c.text or "") for c in root}
    return fields.get("Content", ""), None


def main():
    parser = argparse.ArgumentParser(description="跑 30 个桂林验收问题并输出答复清单")
    parser.add_argument("--channel", choices=["api", "wechat"], default="api")
    parser.add_argument("--mock", action="store_true", help="使用假 LLM，不调真实模型")
    parser.add_argument("--out", default=str(_BASE_DIR / "answers_guilin.json"))
    args = parser.parse_args()

    os.environ.setdefault("EMBED_PROVIDER", "none")
    os.environ.setdefault("WECHAT_TOKEN", "testtoken")
    os.environ.setdefault("API_KEY", "")
    os.environ.setdefault("RATE_LIMIT_PER_MIN", "0")  # 验收脚本不触发限流
    if args.mock:
        os.environ["GENERATION_MODE"] = "local"  # mock 模式强制走本地假 LLM
    import tempfile
    tmp_db = os.path.join(tempfile.gettempdir(), "travel_api_answers.db")
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    os.environ.setdefault("DB_PATH", tmp_db)
    app = create_app(llm_client=MockLLM() if args.mock else None)
    client = app.test_client()
    token = os.environ.get("WECHAT_TOKEN", "testtoken")

    with open(_BASE_DIR / "questions_guilin.json", "r", encoding="utf-8") as f:
        questions = json.load(f)

    results = []
    mismatches = 0
    point_fails = 0
    for q in questions:
        t0 = time.time()
        if args.channel == "wechat":
            reply, intent = _ask_wechat(client, q["question"], 100000 + q["id"], token)
        else:
            resp = client.post(
                "/api/chat",
                json={"openid": "openid_eval", "message": q["question"]},
            )
            data = resp.get_json() or {}
            reply, intent = data.get("reply", ""), data.get("intent")
        latency_ms = int((time.time() - t0) * 1000)
        points = q.get("expect_contains") or []
        missing = [p for p in points if p not in reply]
        row = {
            "id": q["id"],
            "question": q["question"],
            "expected_intent": q["intent"],
            "intent": intent,
            "latency_ms": latency_ms,
            "reply_len": len(reply),
            "reply": reply,
        }
        if points:
            row["expect_contains"] = points
            row["missing_points"] = missing
        if intent is not None and intent != q["intent"]:
            mismatches += 1
            row["intent_ok"] = False
        if missing:
            point_fails += 1
        results.append(row)
        flags = []
        if not row.get("intent_ok", True):
            flags.append("意图不符")
        if missing:
            flags.append("缺要点:%s" % ",".join(missing))
        flag = ("  <-- " + "；".join(flags)) if flags else ""
        print("[%02d] %-14s %4dms %3d字 %s %s" % (
            q["id"], q["intent"], latency_ms, len(reply), q["question"], flag))
        print("     -> %s" % reply.replace("\n", " ")[:100])
        if points:
            print("     期望直答要点: %s（命中%s）" % (
                " / ".join(points), "全部" if not missing else "缺失 " + ",".join(missing)))

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    empty = sum(1 for r in results if not r["reply"])
    print("\n完成 %d 问，空回复 %d，意图不符 %d，直答要点不符 %d，清单已写入 %s" % (
        len(results), empty, mismatches, point_fails, args.out))
    if empty or mismatches or point_fails:
        sys.exit(1)


if __name__ == "__main__":
    main()
