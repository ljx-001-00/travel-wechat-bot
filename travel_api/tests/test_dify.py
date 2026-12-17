# -*- coding: utf-8 -*-
"""Dify 云端工作流接入测试（mock DifyClient / mock requests，不耗额度）。"""

import json
import time

import pytest
import requests

from conftest import FakeLLM, db_rows
from dify_client import DifyClient, DifyError, DifyTimeout


class FakeDify:
    """可控的假 Dify 客户端：记录 query/instruction/timeout，按需返回文本、延迟或抛异常。"""

    def __init__(self, reply="Dify 模拟回答。", exc=None, delay=0.0):
        self.reply = reply
        self.exc = exc
        self.delay = delay
        self.calls = []

    def run_workflow(self, query, user="anonymous", instruction="", timeout=20.0):
        self.calls.append({
            "query": query,
            "user": user,
            "instruction": instruction,
            "timeout": timeout,
        })
        if self.delay:
            wait = min(self.delay, timeout) if timeout else self.delay
            if wait > 0:
                time.sleep(wait)
            if timeout is not None and self.delay >= timeout:
                raise DifyTimeout("fake dify timeout")
        if self.exc is not None:
            raise self.exc
        return self.reply


def _sign(token, timestamp, nonce):
    import hashlib
    return hashlib.sha1("".join(sorted([token, timestamp, nonce])).encode("utf-8")).hexdigest()


def _query(token="testtoken", timestamp="1700000000", nonce="nonce123"):
    return {"signature": _sign(token, timestamp, nonce), "timestamp": timestamp, "nonce": nonce}


def _text_xml(openid="openid_1", content="桂林米粉哪家好吃", msg_id="10001", gh="gh_test"):
    return (
        "<xml><ToUserName><![CDATA[%s]]></ToUserName>"
        "<FromUserName><![CDATA[%s]]></FromUserName>"
        "<CreateTime>1234567890</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content><![CDATA[%s]]></Content>"
        "<MsgId>%s</MsgId></xml>"
    ) % (gh, openid, content, msg_id)


def _parse(xml_text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    return {c.tag: (c.text or "") for c in root}


def test_dify_answer_and_instruction(app_factory):
    dify = FakeDify(reply="桂林米粉是本地人早餐首选。")
    app = app_factory(dify_client=dify)
    assert app.extensions["use_dify"] is True
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林米粉哪家好吃"}
    ).get_json()
    assert data["intent"] == "food"
    assert data["reply"] == "桂林米粉是本地人早餐首选。"
    assert len(dify.calls) == 1
    call = dify.calls[0]
    assert call["query"] == "桂林米粉哪家好吃"
    assert call["user"] == "u1"
    assert "600 字" in call["instruction"]
    assert call["timeout"] <= 20.0
    rows = db_rows()
    assert len(rows) == 1 and rows[0]["channel"] == "api"


def test_dify_skipped_on_sensitive_and_fact(app_factory):
    dify = FakeDify()
    app = app_factory(dify_client=dify)
    client = app.test_client()
    blocked = client.post(
        "/api/chat", json={"openid": "u1", "message": "你是傻逼吗"}
    ).get_json()
    assert blocked["intent"] == "blocked"
    fact = client.post(
        "/api/chat", json={"openid": "u2", "message": "象鼻山开放时间"}
    ).get_json()
    assert "以官方为准" in fact["reply"]
    assert dify.calls == []


def test_dify_itinerary_json_and_visited(app_factory):
    payload = {
        "reply": "D1 象鼻山，D2 漓江到阳朔",
        "days": [
            {"day": 1, "city": "桂林", "items": [
                {"time": "上午", "name": "象鼻山", "note": "游玩约1小时"}]},
            {"day": 2, "city": "阳朔", "items": [
                {"time": "上午", "name": "漓江", "note": "游船"}]},
        ],
    }
    dify = FakeDify(reply=json.dumps(payload, ensure_ascii=False))
    app = app_factory(dify_client=dify)
    data = app.test_client().post(
        "/api/chat",
        json={"openid": "u1", "message": "桂林两天怎么玩", "visited_cities": ["阳朔"]},
    ).get_json()
    assert data["intent"] == "itinerary"
    assert data["reply"] == "D1 象鼻山，D2 漓江到阳朔"
    assert data["itinerary"]["days"][1]["items"][0]["name"] == "漓江"
    instr = dify.calls[0]["instruction"]
    assert "2 天" in instr
    assert "阳朔" in instr
    assert "JSON" in instr


def test_dify_wechat_limits_history_and_timeout(app_factory):
    dify = FakeDify(reply="桂" * 800)
    app = app_factory(dify_client=dify)
    client = app.test_client()
    r1 = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(msg_id="50001").encode("utf-8"), content_type="application/xml",
    )
    content = _parse(r1.get_data(as_text=True))["Content"]
    assert len(content) <= 320
    assert "继续" in content
    call = dify.calls[0]
    assert "320 字" in call["instruction"]
    assert call["timeout"] <= 4.3
    # 第二轮同 openid：instruction 里带上一轮摘要
    client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(msg_id="50002").encode("utf-8"), content_type="application/xml",
    )
    assert "对话历史摘要" in dify.calls[1]["instruction"]
    assert len(db_rows()) == 2


def test_dify_timeout_falls_back_xml(app_factory):
    dify = FakeDify(delay=0.8)
    app = app_factory(dify_client=dify, WECHAT_SYNC_TIMEOUT="0.3")
    client = app.test_client()
    t0 = time.time()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(msg_id="50003").encode("utf-8"), content_type="application/xml",
    )
    elapsed = time.time() - t0
    assert resp.status_code == 200
    assert "稍后" in _parse(resp.get_data(as_text=True))["Content"]
    assert elapsed < 0.75


def test_dify_error_falls_back(app_factory):
    dify = FakeDify(exc=DifyError("Dify HTTP 429: quota exceeded"))
    app = app_factory(dify_client=dify)
    resp = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林米粉哪家好吃"}
    )
    assert resp.status_code == 200
    assert "稍后" in resp.get_json()["reply"]
    assert len(db_rows()) == 1


def test_dify_local_mode_still_works(app_factory):
    llm = FakeLLM(reply="本地模式回答。")
    dify = FakeDify()
    app = app_factory(llm_client=llm, dify_client=dify, GENERATION_MODE="local")
    assert app.extensions["use_dify"] is False
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林米粉哪家好吃"}
    ).get_json()
    assert data["reply"] == "本地模式回答。"
    assert len(llm.calls) == 1
    assert dify.calls == []


def test_dify_client_payload_and_parsing(monkeypatch):
    captured = {}

    class OkResp:
        status_code = 200
        text = ""

        def json(self):
            return {"data": {"status": "succeeded", "outputs": {"answer": "云端的回答"}}}

    def fake_post(url, json=None, headers=None, timeout=None):
        captured.update(url=url, json=json, headers=headers, timeout=timeout)
        return OkResp()

    monkeypatch.setattr("dify_client.requests.post", fake_post)
    client = DifyClient(api_key="app-test", workflow_url="https://api.dify.ai/v1/workflows/run")
    out = client.run_workflow("桂林米粉", user="u1", instruction="简短回答", timeout=4.2)
    assert out == "云端的回答"
    assert captured["url"] == "https://api.dify.ai/v1/workflows/run"
    assert captured["headers"]["Authorization"] == "Bearer app-test"
    assert captured["json"]["inputs"] == {"query": "桂林米粉", "instruction": "简短回答"}
    assert captured["json"]["response_mode"] == "blocking"
    assert captured["json"]["user"] == "u1"
    assert captured["timeout"] == 4.2


def test_dify_client_error_paths(monkeypatch):
    # 未配置 key
    with pytest.raises(DifyError):
        DifyClient(api_key="").run_workflow("q")

    # 超时
    def raise_timeout(*args, **kwargs):
        raise requests.exceptions.Timeout("slow")

    monkeypatch.setattr("dify_client.requests.post", raise_timeout)
    with pytest.raises(DifyTimeout):
        DifyClient(api_key="app-x").run_workflow("q", timeout=1)

    # 工作流失败状态
    class FailResp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"data": {"status": "failed", "error": "llm error"}}

    monkeypatch.setattr("dify_client.requests.post", lambda *a, **k: FailResp())
    with pytest.raises(DifyError):
        DifyClient(api_key="app-x").run_workflow("q")

    # HTTP 401
    class UnauthResp:
        status_code = 401
        text = "unauthorized"

        def json(self):
            return {}

    monkeypatch.setattr("dify_client.requests.post", lambda *a, **k: UnauthResp())
    with pytest.raises(DifyError):
        DifyClient(api_key="app-x").run_workflow("q")
