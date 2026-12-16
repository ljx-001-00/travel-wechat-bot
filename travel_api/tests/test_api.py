# -*- coding: utf-8 -*-
"""接口与路由测试（mock LLM，不耗 API 额度）。"""

import json
import os

from conftest import FakeLLM, db_rows


def test_health(app_factory):
    app = app_factory()
    resp = app.test_client().get("/health")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "ok"
    assert data["kb_chunks"] > 10
    assert data["db"] == "ok"


def test_sensitive_blocked_l3_no_llm(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "你是傻逼吗"}
    ).get_json()
    assert data["intent"] == "blocked"
    assert data["itinerary"] is None
    assert llm.calls == []
    for word in ("订单", "售后", "退货", "退款"):
        assert word not in data["reply"]
    rows = db_rows()
    assert len(rows) == 1 and rows[0]["intent"] == "blocked"


def test_sensitive_l2_combo_and_no_false_positive(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    blocked = client.post(
        "/api/chat", json={"openid": "u1", "message": "我要举报你们"}
    ).get_json()
    assert blocked["intent"] == "blocked"
    # 「举报」「媒体」单独出现不应误伤
    normal1 = client.post(
        "/api/chat", json={"openid": "u2", "message": "景区乱收费怎么投诉"}
    ).get_json()
    normal2 = client.post(
        "/api/chat", json={"openid": "u3", "message": "媒体报道的桂林景点有哪些"}
    ).get_json()
    assert normal1["intent"] != "blocked"
    assert normal2["intent"] != "blocked"


def test_route_intents_and_parsers():
    from intent_router import is_fact_query, parse_days, route_intent

    cases = {
        "桂林有哪些必去的景点？": "spots",
        "桂林米粉哪家好吃？": "food",
        "去阳朔怎么坐车？": "transport",
        "桂林住宿住哪个区域方便？": "hotel",
        "两个人去桂林预算 3000 够吗？": "budget",
        "桂林三天怎么玩？": "itinerary",
        "你好呀": "chat",
    }
    for question, expected in cases.items():
        assert route_intent(question) == expected, question

    assert parse_days("桂林三天怎么玩") == 3
    assert parse_days("桂林 5 天行程") == 5
    assert parse_days("两天一夜怎么安排") == 2
    assert parse_days("桂林好玩吗") == 2
    assert parse_days("桂林 99 天") == 7
    assert is_fact_query("象鼻山开放时间") is True
    assert is_fact_query("象鼻山好玩吗") is False


def test_fact_direct_answer(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "象鼻山开放时间"}
    ).get_json()
    assert data["intent"] == "spots"
    assert "象鼻山" in data["reply"]
    assert "以官方为准" in data["reply"]
    assert llm.calls == []
    rows = db_rows()
    assert len(rows) == 1 and rows[0]["intent"] == "spots"


def test_rag_answer_with_mock_llm_and_log(app_factory):
    llm = FakeLLM(reply="桂林米粉是本地人早餐首选，老店人均约 8–15 元。")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林米粉哪家好吃"}
    ).get_json()
    assert data["intent"] == "food"
    assert "米粉" in data["reply"]
    assert data["latency_ms"] >= 0
    assert len(llm.calls) == 1
    user_msg = llm.calls[0]["messages"][-1]["content"]
    assert "参考资料" in user_msg and "米粉" in user_msg
    assert llm.calls[0]["max_tokens"] == 400
    assert llm.calls[0]["timeout"] <= 4.3
    rows = db_rows()
    assert len(rows) == 1
    assert rows[0]["openid"] == "u1"
    assert rows[0]["channel"] == "api"
    assert rows[0]["intent"] == "food"
    assert rows[0]["reply"] == data["reply"]
    assert os.path.exists(os.environ["DB_PATH"])


def test_no_context_fallback_no_llm(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "明天北京天气怎么样"}
    ).get_json()
    assert "不太清楚" in data["reply"]
    assert llm.calls == []
    assert data["intent"] == "chat"


def test_api_key_auth(app_factory):
    app = app_factory(API_KEY="sekret")
    client = app.test_client()
    body = {"openid": "u1", "message": "你好"}
    assert client.post("/api/chat", json=body).status_code == 401
    assert client.post("/api/chat", json=body, headers={"X-API-Key": "wrong"}).status_code == 401
    ok = client.post("/api/chat", json=body, headers={"X-API-Key": "sekret"})
    assert ok.status_code == 200
    assert client.get("/health").status_code == 200
    # 被拒的请求不落库
    assert len(db_rows()) == 1


def test_rate_limit(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm, RATE_LIMIT_PER_MIN="2")
    client = app.test_client()
    for _ in range(2):
        data = client.post("/api/chat", json={"openid": "u1", "message": "你好"}).get_json()
        assert "问得有点快" not in data["reply"]
    third = client.post("/api/chat", json={"openid": "u1", "message": "你好"}).get_json()
    assert "问得有点快" in third["reply"]
    assert third["intent"] == "chat"
    assert len(db_rows()) == 2


def test_travel_api_key_env(app_factory):
    app = app_factory(TRAVEL_API_KEY="new-key", API_KEY="old-key")
    client = app.test_client()
    body = {"openid": "u1", "message": "你好"}
    assert client.post("/api/chat", json=body).status_code == 401
    assert client.post("/api/chat", json=body, headers={"X-API-Key": "old-key"}).status_code == 401
    assert client.post("/api/chat", json=body, headers={"X-API-Key": "new-key"}).status_code == 200
    # 只设 TRAVEL_API_KEY 时同样生效
    app2 = app_factory(TRAVEL_API_KEY="only-key", API_KEY="")
    client2 = app2.test_client()
    assert client2.post("/api/chat", json=body).status_code == 401
    assert client2.post(
        "/api/chat", json=body, headers={"X-API-Key": "only-key"}
    ).status_code == 200


def test_fact_direct_answers_from_csv(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    d1 = client.post(
        "/api/chat", json={"openid": "u1", "message": "象鼻山门票多少钱"}
    ).get_json()
    assert d1["intent"] == "spots"
    assert "免费" in d1["reply"] and "预约" in d1["reply"]
    d2 = client.post(
        "/api/chat", json={"openid": "u2", "message": "芦笛岩开放时间"}
    ).get_json()
    assert d2["intent"] == "spots"
    assert "¥90" in d2["reply"]
    assert "4月-11月" in d2["reply"] and "08:00-17:30" in d2["reply"]
    assert llm.calls == []


def test_transport_direction_prefers_transport_fact(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    for question in ("桂林到阳朔怎么去", "桂林怎么去阳朔"):
        data = client.post(
            "/api/chat", json={"openid": "u1", "message": question}
        ).get_json()
        assert data["intent"] == "transport", question
        assert "大巴" in data["reply"] and "高铁" in data["reply"], question
    assert llm.calls == []


def test_seed_facts_sync_from_csv_idempotent(app_factory):
    import sqlite3
    from db import Database

    app_factory()
    db_path = os.environ["DB_PATH"]
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM travel_facts WHERE name='象鼻山'")
    conn.execute(
        "INSERT INTO travel_facts(city,name,type,open_time,ticket,note) "
        "VALUES('旧城','旧景点','spot','','','')"
    )
    conn.commit()
    conn.close()

    Database(db_path)  # 重新初始化应按 CSV 全量同步
    conn = sqlite3.connect(db_path)
    total = conn.execute("SELECT COUNT(*) FROM travel_facts").fetchone()[0]
    stale = conn.execute("SELECT COUNT(*) FROM travel_facts WHERE name='旧景点'").fetchone()[0]
    ticket = conn.execute("SELECT ticket FROM travel_facts WHERE name='象鼻山'").fetchone()[0]
    conn.close()
    assert total == 14
    assert stale == 0
    assert "预约" in ticket


def test_itinerary_structured_json(app_factory):
    payload = {
        "reply": "D1 象鼻山，D2 漓江到阳朔",
        "days": [
            {"day": 1, "city": "桂林", "items": [
                {"time": "上午", "name": "象鼻山", "note": "游玩约1小时"}]},
            {"day": 2, "city": "阳朔", "items": [
                {"time": "上午", "name": "漓江", "note": "游船"}]},
        ],
    }
    llm = FakeLLM(reply=json.dumps(payload, ensure_ascii=False))
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat",
        json={"openid": "u1", "message": "桂林两天怎么玩", "visited_cities": ["阳朔"]},
    ).get_json()
    assert data["intent"] == "itinerary"
    assert data["reply"] == "D1 象鼻山，D2 漓江到阳朔"
    days = data["itinerary"]["days"]
    assert days[0]["day"] == 1 and days[0]["city"] == "桂林"
    assert days[0]["items"][0]["name"] == "象鼻山"
    assert days[1]["items"][0]["time"] == "上午"
    system_msg = llm.calls[0]["messages"][0]["content"]
    assert "2 天" in system_msg
    assert "阳朔" in system_msg


def test_itinerary_json_parse_failure_falls_back(app_factory):
    llm = FakeLLM(reply="这不是 JSON，只是普通文本行程")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林两天怎么玩"}
    ).get_json()
    assert data["intent"] == "itinerary"
    assert data["itinerary"] is None
    assert "普通文本行程" in data["reply"]


def test_timeout_fallback_api(app_factory):
    llm = FakeLLM(exc=TimeoutError("boom"))
    app = app_factory(llm_client=llm)
    resp = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林米粉哪家好吃"}
    )
    assert resp.status_code == 200
    data = resp.get_json()
    assert "稍后" in data["reply"]
    rows = db_rows()
    assert len(rows) == 1 and "稍后" in rows[0]["reply"]


def test_history_context_injected(app_factory):
    llm = FakeLLM(reply="象鼻山是桂林城徽，游玩约 1 小时。")
    app = app_factory(llm_client=llm)
    client = app.test_client()
    client.post("/api/chat", json={"openid": "u1", "message": "象鼻山好玩吗"})
    second = client.post("/api/chat", json={"openid": "u1", "message": "桂林还有什么好吃的"})
    assert second.get_json()["intent"] == "food"
    assert len(llm.calls) == 2
    user_msg = llm.calls[-1]["messages"][-1]["content"]
    assert "对话历史摘要" in user_msg
    assert "问：象鼻山好玩吗" in user_msg
    # 另一个 openid 不带历史
    client.post("/api/chat", json={"openid": "u2", "message": "桂林还有什么好吃的"})
    assert "对话历史摘要" not in llm.calls[-1]["messages"][-1]["content"]


def test_bad_request_returns_400_not_500(app_factory):
    app = app_factory()
    client = app.test_client()
    assert client.post("/api/chat", json={"openid": "u1"}).status_code == 400
    assert client.post(
        "/api/chat", data="not json", content_type="application/json"
    ).status_code == 400
