# -*- coding: utf-8 -*-
"""200CITY-FIX 测试：城市硬过滤、N 日游归一化、天气兜底、数据纠错。"""

from pathlib import Path

import i18n
from conftest import FakeLLM
from intent_router import route_intent
from rag_service import RagService, _normalize_day_terms

KNOWLEDGE_DIR = Path(__file__).resolve().parents[1] / "knowledge"


def _rag(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_DIR", str(KNOWLEDGE_DIR))
    monkeypatch.setenv("EMBED_PROVIDER", "none")
    return RagService()


def test_city_hard_filter_all_results_same_city(monkeypatch):
    rag = _rag(monkeypatch)
    for city, question in [
        ("北京", "北京有什么好吃的"),
        ("桂林", "桂林有什么好吃的"),
        ("成都", "成都有什么好吃的"),
    ]:
        hits = rag.search(question, intent="food")
        assert hits, question
        assert all(h["city"] == city for h in hits), (question, [h["city"] for h in hits])
    gl = rag.search("桂林有什么好吃的", intent="food")
    assert gl[0]["section"] == "美食" and gl[0]["city"] == "桂林"


def test_day_normalization_and_three_day_queries(monkeypatch):
    assert _normalize_day_terms("成都三日游") == "成都3日"
    assert _normalize_day_terms("两日游") == "2日"
    assert _normalize_day_terms("2 天游") == "2日"
    assert _normalize_day_terms("桂林两天怎么玩") == "桂林2日怎么玩"

    rag = _rag(monkeypatch)
    for city in ("成都", "深圳", "桂林"):
        question = city + "三日游"
        assert route_intent(question) == "itinerary"
        hits = rag.search(question, intent="itinerary")
        assert hits, question
        assert hits[0]["city"] == city, (question, hits[0]["city"])
        assert any("行程" in h["section"] for h in hits), question
        # 不传 intent 也应有结果且全部同城
        hits_plain = rag.search(question)
        assert hits_plain and all(h["city"] == city for h in hits_plain), question


def test_weather_and_unrelated_queries_still_blocked(monkeypatch):
    rag = _rag(monkeypatch)
    assert rag.search("明天北京天气怎么样") == []
    assert rag.search("今天股市涨了吗") == []


def test_weather_query_app_falls_back_no_llm(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "明天北京天气怎么样"}
    ).get_json()
    assert data["reply"] == i18n.t("no_kb", "zh")
    assert llm.calls == []


def test_data_fixes_in_knowledge():
    sanya = (KNOWLEDGE_DIR / "sanya.md").read_text(encoding="utf-8")
    assert "参考花费（估算）：¥0（免费开放，景区游览车另计，以官方为准）" in sanya
    assert sanya.count("参考花费（估算）：¥0（免费开放，以官方为准）") >= 2
    beijing = (KNOWLEDGE_DIR / "beijing.md").read_text(encoding="utf-8")
    assert "景山公园" in beijing and "参考花费（估算）：¥2" in beijing
    seda = (KNOWLEDGE_DIR / "seda.md").read_text(encoding="utf-8")
    assert "day1" not in seda and "day2" not in seda
    assert "第 1 天：抵达色达" in seda and "第 2 天：金马草原与东嘎寺" in seda
    for path in KNOWLEDGE_DIR.glob("*.md"):
        assert "高原适应提示：True" not in path.read_text(encoding="utf-8"), path.name
