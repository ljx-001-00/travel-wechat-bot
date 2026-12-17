# -*- coding: utf-8 -*-
"""公众号回调测试：验签、XML 被动回复、安全模式、MsgId 幂等、5 秒超时兜底、限流。"""

import base64
import hashlib
import os
import time
import xml.etree.ElementTree as ET

from conftest import FakeLLM, db_rows


def _sign(token, timestamp, nonce):
    """按微信规则计算签名：sha1(sort(token, timestamp, nonce))。"""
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
    root = ET.fromstring(xml_text)
    return {c.tag: (c.text or "") for c in root}


def test_verify_get_echostr_and_bad_signature(app_factory):
    app = app_factory()
    client = app.test_client()
    q = _query()
    q["echostr"] = "hello_echo"
    ok = client.get("/wechat/callback", query_string=q)
    assert ok.status_code == 200
    assert ok.get_data(as_text=True) == "hello_echo"
    bad = dict(q)
    bad["signature"] = "deadbeef"
    assert client.get("/wechat/callback", query_string=bad).status_code == 403


def test_post_text_plain_xml_reply(app_factory):
    llm = FakeLLM(reply="桂林米粉是本地人早餐首选。")
    app = app_factory(llm_client=llm)
    client = app.test_client()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml().encode("utf-8"), content_type="application/xml",
    )
    assert resp.status_code == 200
    assert "xml" in resp.content_type
    msg = _parse(resp.get_data(as_text=True))
    assert msg["ToUserName"] == "openid_1"
    assert msg["FromUserName"] == "gh_test"
    assert msg["MsgType"] == "text"
    assert msg["Content"] == "桂林米粉是本地人早餐首选。"
    assert len(llm.calls) == 1
    assert llm.calls[0]["max_tokens"] == 220
    rows = db_rows()
    assert len(rows) == 1
    assert rows[0]["channel"] == "wechat"
    assert rows[0]["intent"] == "food"
    assert rows[0]["openid"] == "openid_1"


def test_post_bad_signature_403(app_factory):
    app = app_factory()
    client = app.test_client()
    q = _query()
    q["signature"] = "bad"
    resp = client.post(
        "/wechat/callback", query_string=q,
        data=_text_xml().encode("utf-8"), content_type="application/xml",
    )
    assert resp.status_code == 403


def test_non_text_message_guide_no_llm(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    xml = (
        "<xml><ToUserName><![CDATA[gh_test]]></ToUserName>"
        "<FromUserName><![CDATA[openid_1]]></FromUserName>"
        "<CreateTime>123</CreateTime><MsgType><![CDATA[event]]></MsgType>"
        "<Event><![CDATA[subscribe]]></Event></xml>"
    )
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=xml.encode("utf-8"), content_type="application/xml",
    )
    assert resp.status_code == 200
    assert "文字" in _parse(resp.get_data(as_text=True))["Content"]
    assert llm.calls == []


def test_msgid_dedupe(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm)
    client = app.test_client()
    xml = _text_xml(msg_id="88888").encode("utf-8")
    r1 = client.post("/wechat/callback", query_string=_query(), data=xml, content_type="application/xml")
    r2 = client.post("/wechat/callback", query_string=_query(), data=xml, content_type="application/xml")
    assert _parse(r1.get_data(as_text=True))["Content"] == _parse(r2.get_data(as_text=True))["Content"]
    assert len(llm.calls) == 1
    assert len(db_rows()) == 1


def test_sync_timeout_fallback_xml(app_factory):
    llm = FakeLLM(delay=0.8)
    app = app_factory(llm_client=llm, WECHAT_SYNC_TIMEOUT="0.3")
    client = app.test_client()
    t0 = time.time()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml().encode("utf-8"), content_type="application/xml",
    )
    elapsed = time.time() - t0
    assert resp.status_code == 200
    content = _parse(resp.get_data(as_text=True))["Content"]
    assert "稍后" in content
    assert elapsed < 0.75
    rows = db_rows()
    assert len(rows) == 1 and rows[0]["channel"] == "wechat"
    assert len(llm.calls) == 1


def test_overlong_reply_truncated(app_factory):
    llm = FakeLLM(reply="桂" * 800)
    app = app_factory(llm_client=llm)
    client = app.test_client()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(msg_id="30001").encode("utf-8"), content_type="application/xml",
    )
    content = _parse(resp.get_data(as_text=True))["Content"]
    assert len(content) <= 320
    assert "继续" in content
    assert not content.endswith("…")


def test_wechat_rate_limit(app_factory):
    llm = FakeLLM()
    app = app_factory(llm_client=llm, RATE_LIMIT_PER_MIN="2")
    client = app.test_client()
    for i in range(2):
        client.post(
            "/wechat/callback", query_string=_query(),
            data=_text_xml(msg_id=str(2000 + i)).encode("utf-8"), content_type="application/xml",
        )
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(msg_id="2002").encode("utf-8"), content_type="application/xml",
    )
    assert "问得有点快" in _parse(resp.get_data(as_text=True))["Content"]
    assert len(llm.calls) == 2


def test_plain_push_works_when_aes_key_set(app_factory):
    """已配置 WECHAT_AES_KEY、但后台仍是明文推送时，应照常明文处理并明文回复。"""
    aes_key = base64.b64encode(os.urandom(32)).decode().rstrip("=")
    llm = FakeLLM(reply="明文推送也能正常回复。")
    app = app_factory(llm_client=llm, WECHAT_AES_KEY=aes_key, WECHAT_APPID="wx1234567890abcdef")
    client = app.test_client()
    resp = client.post(
        "/wechat/callback", query_string=_query(),
        data=_text_xml(content="桂林米粉哪家好吃", msg_id="90001").encode("utf-8"),
        content_type="application/xml",
    )
    assert resp.status_code == 200
    msg = _parse(resp.get_data(as_text=True))
    assert msg.get("Content") == "明文推送也能正常回复。"
    assert "Encrypt" not in msg
    assert len(llm.calls) == 1


def test_safe_mode_with_encrypt_type_query_param(app_factory):
    """安全模式推送带 encrypt_type=aes 时正常解密并按密文回复。"""
    from wechatpy.crypto import WeChatCrypto
    token = "testtoken"
    aes_key = base64.b64encode(os.urandom(32)).decode().rstrip("=")
    appid = "wx1234567890abcdef"
    llm = FakeLLM(reply="encrypt_type 参数回复。")
    app = app_factory(llm_client=llm, WECHAT_AES_KEY=aes_key, WECHAT_APPID=appid)
    client = app.test_client()
    crypto = WeChatCrypto(token, aes_key, appid)
    plain = _text_xml(content="桂林米粉哪家好吃", msg_id="90002")
    timestamp, nonce = "1700000000", "nonce789"
    enc_xml = crypto.encrypt_message(plain, nonce, timestamp)
    enc_fields = _parse(enc_xml)
    q = _query(token=token, timestamp=timestamp, nonce=nonce)
    q["msg_signature"] = enc_fields["MsgSignature"]
    q["encrypt_type"] = "aes"
    q["openid"] = "openid_1"
    resp = client.post(
        "/wechat/callback", query_string=q,
        data=enc_xml.encode("utf-8"), content_type="application/xml",
    )
    assert resp.status_code == 200
    outer = _parse(resp.get_data(as_text=True))
    assert "Encrypt" in outer
    decrypted = crypto.decrypt_message(
        resp.get_data(as_text=True), outer["MsgSignature"], outer["TimeStamp"], outer["Nonce"]
    )
    assert _parse(decrypted)["Content"] == "encrypt_type 参数回复。"


def test_safe_mode_encrypt_roundtrip(app_factory):
    from wechatpy.crypto import WeChatCrypto
    token = "testtoken"
    aes_key = base64.b64encode(os.urandom(32)).decode().rstrip("=")
    appid = "wx1234567890abcdef"
    llm = FakeLLM(reply="安全模式回复。")
    app = app_factory(llm_client=llm, WECHAT_AES_KEY=aes_key, WECHAT_APPID=appid)
    client = app.test_client()
    crypto = WeChatCrypto(token, aes_key, appid)

    plain = _text_xml(content="桂林米粉哪家好吃", msg_id="77777")
    timestamp, nonce = "1700000000", "nonce456"
    enc_xml = crypto.encrypt_message(plain, nonce, timestamp)
    enc_fields = _parse(enc_xml)
    q = _query(token=token, timestamp=timestamp, nonce=nonce)
    q["msg_signature"] = enc_fields["MsgSignature"]
    q["openid"] = "openid_1"
    resp = client.post(
        "/wechat/callback", query_string=q,
        data=enc_xml.encode("utf-8"), content_type="application/xml",
    )
    assert resp.status_code == 200
    resp_text = resp.get_data(as_text=True)
    outer = _parse(resp_text)
    assert "Encrypt" in outer
    decrypted = crypto.decrypt_message(
        resp_text, outer["MsgSignature"], outer["TimeStamp"], outer["Nonce"]
    )
    inner = _parse(decrypted)
    assert inner["Content"] == "安全模式回复。"
    assert inner["ToUserName"] == "openid_1"
    assert inner["FromUserName"] == "gh_test"
