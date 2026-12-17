# -*- coding: utf-8 -*-
"""M1-LAT 测试：检索章节加权/门槛、行程模板骨架、LLM 延迟参数、fastembed、enable_thinking。"""

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from conftest import FakeLLM

_KNOWLEDGE_DIR = str(Path(__file__).resolve().parents[1] / "knowledge")


def _make_rag(monkeypatch, provider="none"):
    from rag_service import RagService

    monkeypatch.setenv("KNOWLEDGE_DIR", _KNOWLEDGE_DIR)
    monkeypatch.setenv("EMBED_PROVIDER", provider)
    return RagService()


# ==================== 检索召回 ====================
def test_food_question_retrieves_food_section(monkeypatch):
    rag = _make_rag(monkeypatch)
    hits = rag.search("桂林有什么好吃的", intent="food")
    assert hits, "美食问不应为空"
    assert hits[0]["section"] == "美食"
    assert "米粉" in hits[0]["text"] and "啤酒鱼" in hits[0]["text"]


def test_itinerary_question_retrieves_template_section(monkeypatch):
    rag = _make_rag(monkeypatch)
    hits = rag.search("桂林两天怎么玩", intent="itinerary")
    assert hits, "行程问不应为空"
    sections = [h["section"] for h in hits]
    assert "行程模板 / 2 日（桂林+阳朔）" in sections
    d2 = next(h for h in hits if h["section"] == "行程模板 / 2 日（桂林+阳朔）")
    for spot in ("象鼻山", "漓江游船", "遇龙河"):
        assert spot in d2["text"]


def test_itinerary_template_lookup(monkeypatch):
    rag = _make_rag(monkeypatch)
    tpl = rag.get_itinerary_template(2, hint_text="桂林两天怎么玩")
    assert tpl is not None and tpl["section"] == "行程模板 / 2 日（桂林+阳朔）"
    assert rag.get_itinerary_template(1, hint_text="桂林1日游")["section"] == "行程模板 / 1 日（桂林市区）"
    # 城市对不上或没有该天数模板时不套骨架
    assert rag.get_itinerary_template(2, hint_text="昆明两天怎么玩") is None
    assert rag.get_itinerary_template(5, hint_text="桂林5天怎么玩") is None


def test_unrelated_query_still_blocked_by_threshold(monkeypatch):
    rag = _make_rag(monkeypatch)
    assert rag.search("今天股市涨了吗") == []


# ==================== 200 城知识库：城市限定 ====================
def test_kb_loaded_200_cities(monkeypatch):
    rag = _make_rag(monkeypatch)
    assert len(rag._city_names) == 200
    assert "桂林" in rag._city_names and "深圳" in rag._city_names and "香港" in rag._city_names
    assert rag.kb_chunks > 3000


def test_multi_city_search_prefers_named_city(monkeypatch):
    rag = _make_rag(monkeypatch)
    xa = rag.search("西安景点推荐", intent="spots")
    assert xa and xa[0].get("city") == "西安"
    sz = rag.search("深圳有什么好玩的", intent="spots")
    assert sz and sz[0].get("city") == "深圳"
    cd = rag.search("成都有什么好吃的", intent="food")
    assert cd and cd[0]["section"] == "成都 · 美食"
    ls = rag.search("长白山住哪里", intent="hotel")
    assert ls and ls[0].get("city") == "长白山"
    # 点名桂林时不会被其它城市的美食段挤掉
    gl = rag.search("桂林有什么好吃的", intent="food")
    assert gl and gl[0]["section"] == "美食" and gl[0].get("city") == "桂林"


def test_app_multi_city_chat(app_factory):
    llm = FakeLLM(reply="可以试试成都火锅和串串。")
    app = app_factory(llm_client=llm)
    client = app.test_client()
    d1 = client.post(
        "/api/chat", json={"openid": "u1", "message": "成都有什么好吃的"}
    ).get_json()
    assert d1["intent"] == "food"
    assert "成都" in llm.calls[-1]["messages"][-1]["content"]
    d2 = client.post(
        "/api/chat", json={"openid": "u2", "message": "长白山住哪里比较好"}
    ).get_json()
    assert d2["intent"] == "hotel"
    assert "长白山" in llm.calls[-1]["messages"][-1]["content"]


# ==================== 应用层：提示词与延迟参数 ====================
def test_food_prompt_contains_food_details(app_factory):
    llm = FakeLLM(reply="可以试试桂林米粉和阳朔啤酒鱼。")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林有什么好吃的"}
    ).get_json()
    assert data["intent"] == "food"
    assert len(llm.calls) == 1
    prompt = llm.calls[0]["messages"][-1]["content"]
    assert "桂林米粉" in prompt and "啤酒鱼" in prompt
    assert llm.calls[0]["max_tokens"] == 400
    assert 4.0 <= llm.calls[0]["timeout"] <= 4.3


def test_itinerary_template_polish_prompt_and_limits(app_factory):
    llm = FakeLLM(reply="D1 象鼻山—东西巷；D2 漓江游船—遇龙河。")
    app = app_factory(llm_client=llm)
    data = app.test_client().post(
        "/api/chat",
        json={"openid": "u1", "message": "桂林两天怎么玩", "visited_cities": []},
    ).get_json()
    assert data["intent"] == "itinerary"
    call = llm.calls[0]
    system = call["messages"][0]["content"]
    user = call["messages"][-1]["content"]
    assert "行程模板骨架" in user
    for spot in ("象鼻山", "漓江游船", "遇龙河"):
        assert spot in user
    assert "每天最多 4 个停靠点" in system
    assert call["max_tokens"] == 600
    assert call["timeout"] <= 4.3


def test_llm_timeout_env_override(app_factory):
    llm = FakeLLM(reply="湘菜偏辣，米粉不辣。")
    app = app_factory(llm_client=llm, LLM_TIMEOUT_S="1.5")
    app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林有什么好吃的"}
    )
    assert 1.4 <= llm.calls[0]["timeout"] <= 1.6


def test_wechat_itinerary_uses_template_and_budget(app_factory):
    from test_wechat import _parse, _query, _text_xml

    llm = FakeLLM(reply="D1 象鼻山、东西巷；D2 漓江游船、遇龙河，住阳朔。")
    app = app_factory(llm_client=llm)
    resp = app.test_client().post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(content="桂林两天怎么玩", msg_id="70001").encode("utf-8"),
        content_type="application/xml",
    )
    content = _parse(resp.get_data(as_text=True))["Content"]
    assert "象鼻山" in content
    call = llm.calls[0]
    assert "行程模板骨架" in call["messages"][-1]["content"]
    assert call["max_tokens"] == 220
    assert call["timeout"] <= 4.25


# ==================== fastembed 提供方 ====================
class _FakeTextEmbedding:
    """假 fastembed.TextEmbedding：按字符哈希造确定性向量。"""

    def __init__(self, model_name=None):
        self.model_name = model_name

    def embed(self, texts):
        for text in texts:
            vec = np.zeros(16, dtype="float32")
            for ch in str(text):
                vec[ord(ch) % 16] += 1.0
            yield vec


def test_fastembed_provider(monkeypatch):
    fake_mod = types.ModuleType("fastembed")
    fake_mod.TextEmbedding = _FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake_mod)
    rag = _make_rag(monkeypatch, provider="fastembed")
    hits = rag.search("桂林米粉哪家好吃", intent="food")
    assert rag._embed_kind == "fastembed"
    assert rag._chunk_vecs is not None and rag._chunk_vecs.shape[0] == len(rag.chunks)
    assert hits and hits[0]["section"] == "美食"
    vhits = rag._vector_hits("桂林米粉哪家好吃")
    assert vhits and "vector_score" in vhits[0]


def test_fastembed_import_failure_degrades_to_bm25(monkeypatch):
    monkeypatch.setitem(sys.modules, "fastembed", None)  # 触发 ImportError
    rag = _make_rag(monkeypatch, provider="fastembed")
    hits = rag.search("桂林米粉哪家好吃", intent="food")
    assert rag._embed_failed is True
    assert hits and hits[0]["section"] == "美食"


# ==================== llm_client：enable_thinking 与降级 ====================
class _FakeCompletions:
    def __init__(self, fail_with_thinking=False):
        self.fail_with_thinking = fail_with_thinking
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_with_thinking and "extra_body" in kwargs:
            raise RuntimeError("400 Bad Request: unknown parameter enable_thinking")
        msg = types.SimpleNamespace(content="  模拟回复  ")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])


class _FakeOpenAIClient:
    def __init__(self, completions):
        self.chat = types.SimpleNamespace(completions=completions)


def _patch_llm_client(monkeypatch):
    from llm_client import DeepSeekClient

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    return DeepSeekClient()


def test_llm_client_default_disable_thinking(monkeypatch):
    monkeypatch.delenv("LLM_ENABLE_THINKING", raising=False)
    client = _patch_llm_client(monkeypatch)
    comp = _FakeCompletions()
    client._client = _FakeOpenAIClient(comp)
    out = client.chat([{"role": "user", "content": "hi"}])
    assert out == "模拟回复"
    assert comp.calls[0]["extra_body"] == {"enable_thinking": False}
    assert comp.calls[0]["max_tokens"] == 400
    assert comp.calls[0]["timeout"] == 4.2


def test_llm_client_enable_thinking_on(monkeypatch):
    monkeypatch.setenv("LLM_ENABLE_THINKING", "1")
    client = _patch_llm_client(monkeypatch)
    comp = _FakeCompletions()
    client._client = _FakeOpenAIClient(comp)
    client.chat([{"role": "user", "content": "hi"}])
    assert comp.calls[0]["extra_body"] == {"enable_thinking": True}


def test_llm_client_retries_without_thinking_param_when_rejected(monkeypatch):
    monkeypatch.setenv("LLM_ENABLE_THINKING", "0")
    client = _patch_llm_client(monkeypatch)
    comp = _FakeCompletions(fail_with_thinking=True)
    client._client = _FakeOpenAIClient(comp)
    out = client.chat([{"role": "user", "content": "hi"}])
    assert out == "模拟回复"
    assert len(comp.calls) == 2
    assert "extra_body" in comp.calls[0]
    assert "extra_body" not in comp.calls[1]


# ==================== M1-LAT2：SDK 重试关闭 + 超时兜底预算 ====================
def test_llm_client_openai_max_retries_zero(monkeypatch):
    """构造 OpenAI 客户端时必须显式传 max_retries=0（默认值），防止重试击穿 4.2s 预算。"""
    monkeypatch.delenv("LLM_MAX_RETRIES", raising=False)
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.max_retries = kwargs.get("max_retries")

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    client = _patch_llm_client(monkeypatch)
    inst = client._get_client()
    assert captured.get("max_retries") == 0
    assert inst.max_retries == 0
    # 真实 OpenAI SDK 构造出的客户端同样应为 0 重试
    from llm_client import DeepSeekClient
    real = DeepSeekClient(api_key="sk-test")
    assert real._get_client().max_retries == 0


def test_llm_client_max_retries_env_override(monkeypatch):
    captured = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.max_retries = kwargs.get("max_retries")

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    monkeypatch.setenv("LLM_MAX_RETRIES", "1")
    client = _patch_llm_client(monkeypatch)
    inst = client._get_client()
    assert captured.get("max_retries") == 1 and inst.max_retries == 1


def test_llm_timeout_returns_fallback_within_budget(app_factory):
    """模拟 LLM 长时间无响应：接口应在预算内返回兜底文案且不抛 500。"""
    import time
    from llm_client import LLMTimeout

    class SlowThenTimeoutLLM:
        def chat(self, messages, timeout=4.2, max_tokens=400, temperature=0.3):
            assert timeout <= 4.3, "单次超时预算应来自 LLM_TIMEOUT_S=4.2"
            raise LLMTimeout("simulated timeout")

    app = app_factory(llm_client=SlowThenTimeoutLLM())
    t0 = time.time()
    resp = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "桂林有什么好吃的"}
    )
    elapsed = time.time() - t0
    assert resp.status_code == 200
    assert elapsed < 4.5
    assert "稍后" in resp.get_json()["reply"]
