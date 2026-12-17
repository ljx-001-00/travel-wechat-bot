# -*- coding: utf-8 -*-
"""M2-POLISH 测试：改名、句级截断与继续、finish_reason 续写、续问上下文。"""

import types

import i18n
from conftest import FakeLLM
from test_wechat import _parse, _query, _text_xml
import app as app_module


def _post_wechat(client, content, msg_id, openid="openid_1"):
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(openid=openid, content=content, msg_id=str(msg_id)).encode("utf-8"),
        content_type="application/xml",
    )
    return _parse(resp.get_data(as_text=True))["Content"]


def test_brand_name_renamed_everywhere():
    for lang in ("zh", "en", "ja", "ko"):
        for key in ("chat_fallback", "intro"):
            assert "万里须行旅游助手" in i18n.t(key, lang), (lang, key)
        for key, value in i18n.TEXTS[lang].items():
            assert "桂林旅游小助手" not in value
            assert "桂林旅游问答助手" not in value
    assert "桂林旅游小助手" not in app_module._SYSTEM_PROMPT
    assert "万里须行旅游助手" in app_module._SYSTEM_PROMPT


def test_who_are_you_uses_new_name(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    data = client.post("/api/chat", json={"openid": "u1", "message": "你是谁"}).get_json()
    assert "万里须行旅游助手" in data["reply"]
    assert data["intent"] == "chat"
    assert llm.calls == []
    for msg in ("who are you", "あなたは誰ですか", "누구세요"):
        d = client.post("/api/chat", json={"openid": "u1", "message": msg}).get_json()
        assert "万里须行旅游助手" in d["reply"], msg
    assert llm.calls == []


def test_safe_segment_cuts_at_sentence_boundary():
    text = "第一句话写完整。第二句话也完整。第三句是最后一句。"
    shown, rest = app_module._segment_text(text, 22, "zh")
    assert rest
    assert shown.endswith(i18n.t("continue_hint", "zh"))
    head = shown[:-len(i18n.t("continue_hint", "zh"))]
    assert head.endswith("。") and "…" not in shown
    assert len(shown) <= 22
    en_text = "First sentence is here. Second sentence follows. Third one ends."
    shown_en, rest_en = app_module._segment_text(en_text, 40, "en")
    assert rest_en and "continue" in shown_en.lower()
    assert not shown_en.endswith("...")


def test_itinerary_three_day_full_reply_not_truncated(app_factory):
    full = (
        "第 1 天：宽窄巷子、人民公园喝茶、春熙路逛街，晚上吃火锅。"
        "第 2 天：大熊猫繁育研究基地、武侯祠、锦里，晚上逛玉林路。"
        "第 3 天：都江堰景区一日游，傍晚回市区吃串串，行程结束。"
    )
    llm = FakeLLM(reply=full)
    app = app_factory(llm_client=llm)
    content = _post_wechat(app.test_client(), "成都三日游", 81001)
    assert content == full
    assert content.endswith("。")
    assert "继续" not in content and "…" not in content
    assert llm.calls[0]["max_tokens"] == 550


def test_wechat_long_reply_segmented_and_continue_returns_remainder(app_factory):
    sentence = "第 {n} 天走到下一处街区，慢慢逛完再回酒店休息，晚上吃当地小吃。"
    full = "".join(sentence.format(n=i) for i in range(1, 16))
    llm = FakeLLM(reply=full)
    app = app_factory(llm_client=llm)
    client = app.test_client()
    first = _post_wechat(client, "成都五日游", 82001)
    assert len(first) <= 480
    assert first.endswith(i18n.t("continue_hint", "zh"))
    assert "…" not in first
    assert len(llm.calls) == 1

    hint = i18n.t("continue_hint", "zh")
    collected = first[:-len(hint)]
    msg_id = 82002
    for _ in range(8):
        nxt = _post_wechat(client, "继续", msg_id)
        msg_id += 1
        if nxt.endswith(hint):
            collected += nxt[:-len(hint)]
            continue
        collected += nxt
        break
    assert collected == full
    assert len(llm.calls) == 1  # 续发走会话状态里的剩余内容，不再调模型


class SeqLLM:
    """按顺序返回预设回复的假 LLM，记录每次 messages。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, messages, timeout=4.2, max_tokens=400, temperature=0.3):
        self.calls.append(messages)
        return self.replies.pop(0) if self.replies else "好的。"


def test_followup_uses_previous_answer_context(app_factory):
    first_reply = "第 1 天：宽窄巷子与人民公园。第 2 天：大熊猫基地与武侯祠。"
    second_reply = "第 3 天：都江堰一日游，傍晚回市区；预算人均参考约 1200 元。"
    llm = SeqLLM([first_reply, second_reply])
    app = app_factory(llm_client=llm)
    client = app.test_client()
    d1 = client.post("/api/chat", json={"openid": "u1", "message": "成都三日游"}).get_json()
    assert d1["reply"] == first_reply
    d2 = client.post("/api/chat", json={"openid": "u1", "message": "然后呢"}).get_json()
    assert d2["reply"] == second_reply
    assert len(llm.calls) == 2
    second_system = llm.calls[1][0]["content"]
    second_user = llm.calls[1][-1]["content"]
    assert "这是续问" in second_system
    assert "上一轮你的回答" in second_user and "宽窄巷子" in second_user
    assert "不太清楚" not in d2["reply"]


def test_followup_without_context_falls_back(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    d = app.test_client().post(
        "/api/chat", json={"openid": "new_user", "message": "然后呢"}
    ).get_json()
    assert d["reply"] == i18n.t("no_kb", "zh")
    assert llm.calls == []


class FinishReasonLLM:
    """chat_result 返回 finish_reason=length，chat 供续写调用。"""

    def __init__(self, first, extra="", extra_exc=None):
        self.first = first
        self.extra = extra
        self.extra_exc = extra_exc
        self.result_calls = []
        self.chat_calls = []

    def chat_result(self, messages, timeout=4.2, max_tokens=400, temperature=0.3):
        self.result_calls.append(messages)
        return {"content": self.first, "finish_reason": "length"}

    def chat(self, messages, timeout=4.2, max_tokens=400, temperature=0.3):
        self.chat_calls.append(messages)
        if self.extra_exc is not None:
            raise self.extra_exc
        return self.extra


def test_finish_reason_length_auto_continues(app_factory):
    llm = FinishReasonLLM("第 1 天：宽窄巷子。第 2 天：熊猫基地", extra="第 3 天：都江堰。")
    app = app_factory(llm_client=llm)
    d = app.test_client().post(
        "/api/chat", json={"openid": "u1", "message": "成都三日游"}
    ).get_json()
    assert "第 1 天" in d["reply"] and "第 3 天" in d["reply"]
    assert len(llm.chat_calls) == 1
    assert llm.chat_calls[0][-1]["content"].startswith("继续上一条回答")
    assert llm.result_calls[0][0]["role"] == "system"


def test_finish_reason_length_continue_failure_ends_with_hint(app_factory):
    from llm_client import LLMTimeout

    first = "".join(
        "第 %d 天：走完老城街区再回酒店休息，晚上吃当地小吃。" % i for i in range(1, 20)
    )
    llm = FinishReasonLLM(first, extra_exc=LLMTimeout("no budget"))
    app = app_factory(llm_client=llm)
    content = _post_wechat(app.test_client(), "成都三日游", 83001)
    assert len(content) <= 480
    assert content.endswith(i18n.t("continue_hint", "zh"))
    assert "稍后" not in content


def test_llm_client_chat_result_returns_finish_reason(monkeypatch):
    from llm_client import DeepSeekClient

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    client = DeepSeekClient()

    class Completions:
        def create(self, **kwargs):
            msg = types.SimpleNamespace(content="部分内容")
            choice = types.SimpleNamespace(message=msg, finish_reason="length")
            return types.SimpleNamespace(choices=[choice])

    client._client = types.SimpleNamespace(
        chat=types.SimpleNamespace(completions=Completions())
    )
    res = client.chat_result([{"role": "user", "content": "hi"}])
    assert res == {"content": "部分内容", "finish_reason": "length"}
