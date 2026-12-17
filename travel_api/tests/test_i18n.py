# -*- coding: utf-8 -*-
"""多语言（中英日韩）测试：语言识别、固定话术、本地检索与生成、Dify 指令。"""

import pytest

import i18n
from conftest import FakeLLM, db_rows
from intent_router import blocked_reply
from test_wechat import _parse, _query, _text_xml


@pytest.mark.parametrize("text,expected", [
    ("桂林有什么好玩的", "zh"),
    ("What to eat in Guilin?", "en"),
    ("桂林でおすすめの観光地は？", "ja"),
    ("구이린 관광 명소 추천해줘", "ko"),
    ("", "zh"),
    ("123", "zh"),
])
def test_detect_lang(text, expected):
    assert i18n.detect_lang(text) == expected


def test_fixed_texts_all_languages():
    keys = ["no_kb", "chat_fallback", "timeout_wechat", "timeout_api", "busy",
            "rate_limit", "non_text", "fallback", "blocked_l3", "blocked_l2"]
    for lang in ("zh", "en", "ja", "ko"):
        for key in keys:
            assert i18n.t(key, lang), (lang, key)
    assert i18n.t("rate_limit", "en") != i18n.t("rate_limit", "zh")
    assert i18n.t("rate_limit", "fr") == i18n.t("rate_limit", "zh")
    assert blocked_reply(3, "en") == i18n.t("blocked_l3", "en")
    assert blocked_reply(2, "ko") == i18n.t("blocked_l2", "ko")


def test_localize_query_languages():
    en = i18n.localize_query("What to eat in Guilin?", "en")
    assert "桂林" in en and "美食" in en
    ja = i18n.localize_query("桂林でおすすめの観光地は？", "ja")
    assert "景点" in ja and "桂林" in ja
    ko = i18n.localize_query("구이린 관광 명소 추천해줘", "ko")
    assert "桂林" in ko and "景点" in ko
    assert i18n.localize_query("hello", "en") == ""


def test_english_api_chat_local_mode(app_factory):
    llm = FakeLLM(reply="Try Guilin rice noodles for breakfast.")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "What to eat in Guilin?"}
    ).get_json()
    assert data["intent"] == "food"
    assert data["reply"] == "Try Guilin rice noodles for breakfast."
    assert len(llm.calls) == 1
    assert "English" in llm.calls[0]["messages"][0]["content"]
    user_msg = llm.calls[0]["messages"][-1]["content"]
    assert "米粉" in user_msg
    assert "用户问题：What to eat in Guilin?" in user_msg


def test_japanese_korean_local_mode(app_factory):
    llm = FakeLLM(reply="reply")
    app = app_factory(llm_client=llm)
    client = app.test_client()
    ja = client.post("/api/chat", json={"openid": "u1", "message": "桂林でおすすめの観光地は？"}).get_json()
    assert ja["intent"] == "spots"
    assert "日本語" in llm.calls[-1]["messages"][0]["content"]
    ko = client.post("/api/chat", json={"openid": "u2", "message": "구이린 관광 명소 추천해줘"}).get_json()
    assert ko["intent"] == "spots"
    assert "한국어" in llm.calls[-1]["messages"][0]["content"]
    assert len(llm.calls) == 2


def test_non_zh_fact_question_goes_to_llm(app_factory):
    llm = FakeLLM(reply="Elephant Trunk Hill is free, but you need to reserve a zero-yuan ticket.")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "How much is the ticket for Elephant Trunk Hill?"}
    ).get_json()
    assert len(llm.calls) == 1
    assert "免费" in llm.calls[0]["messages"][-1]["content"]
    assert "English" in llm.calls[0]["messages"][0]["content"]
    assert data["reply"].startswith("Elephant Trunk Hill")


def test_non_zh_no_kb_fallback_localized(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    d1 = client.post(
        "/api/chat", json={"openid": "u1", "message": "What is the weather in Beijing tomorrow?"}
    ).get_json()
    assert d1["reply"] == i18n.t("no_kb", "en")
    assert llm.calls == []
    d2 = client.post("/api/chat", json={"openid": "u2", "message": "こんにちは"}).get_json()
    assert d2["intent"] == "chat"
    assert d2["reply"] == i18n.t("chat_fallback", "ja")


def test_wechat_english_reply_truncated_with_continue_hint(app_factory):
    llm = FakeLLM(reply="A" * 900)
    app = app_factory(llm_client=llm)
    client = app.test_client()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(content="What to eat in Guilin?", msg_id="60001").encode("utf-8"),
        content_type="application/xml",
    )
    content = _parse(resp.get_data(as_text=True))["Content"]
    assert len(content) <= 420
    assert "continue" in content.lower()
    assert "English" in llm.calls[0]["messages"][0]["content"]
    rows = db_rows()
    assert rows[0]["channel"] == "wechat"


def test_rate_limit_localized(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm, RATE_LIMIT_PER_MIN="1")
    client = app.test_client()
    client.post("/api/chat", json={"openid": "u1", "message": "What to eat in Guilin?"})
    second = client.post(
        "/api/chat", json={"openid": "u1", "message": "What to eat in Guilin?"}
    ).get_json()
    assert second["intent"] == "chat"
    assert second["reply"] == i18n.t("rate_limit", "en")
    client.post("/api/chat", json={"openid": "u2", "message": "桂林でおすすめの観光地は？"})
    third = client.post(
        "/api/chat", json={"openid": "u2", "message": "桂林でおすすめの観光地は？"}
    ).get_json()
    assert third["reply"] == i18n.t("rate_limit", "ja")


def test_dify_instruction_has_language_and_keyword_hint(app_factory):
    from test_dify import FakeDify

    dify = FakeDify(reply="Try Guilin rice noodles.")
    app = app_factory(dify_client=dify)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "What to eat in Guilin?"}
    ).get_json()
    assert data["intent"] == "food"
    assert data["reply"] == "Try Guilin rice noodles."
    call = dify.calls[0]
    assert call["query"].startswith("What to eat in Guilin?")
    assert "检索关键词" in call["query"] and "美食" in call["query"]
    assert "English" in call["instruction"]
