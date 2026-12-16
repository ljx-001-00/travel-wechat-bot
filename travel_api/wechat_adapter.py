# -*- coding: utf-8 -*-
"""公众号回调适配：签名校验、XML 解析与被动回复、安全模式加解密、MsgId 幂等缓存。"""

import hashlib
import hmac
import threading
import time
import xml.etree.ElementTree as ET


def verify_signature(token, signature, timestamp, nonce):
    """校验微信服务器签名：sha1(sort(token, timestamp, nonce))。"""
    if not token or not signature:
        return False
    arr = sorted([str(token), str(timestamp or ""), str(nonce or "")])
    digest = hashlib.sha1("".join(arr).encode("utf-8")).hexdigest()
    return hmac.compare_digest(digest, str(signature))


def parse_xml(xml_text):
    """解析微信消息 XML，返回 {标签: 文本} 字典。"""
    root = ET.fromstring(xml_text)
    return {child.tag: (child.text or "") for child in root}


def _cdata(value):
    """包一层 CDATA，并处理内容里自带的 ]]>。"""
    return "<![CDATA[%s]]>" % str(value).replace("]]>", "]]]]><![CDATA[>")


def build_text_reply(to_user, from_user, content, create_time=None):
    """生成文本被动回复 XML（To/From 按微信要求互换）。"""
    ts = int(create_time if create_time is not None else time.time())
    return (
        "<xml>"
        "<ToUserName>%s</ToUserName>"
        "<FromUserName>%s</FromUserName>"
        "<CreateTime>%d</CreateTime>"
        "<MsgType><![CDATA[text]]></MsgType>"
        "<Content>%s</Content>"
        "</xml>"
    ) % (_cdata(to_user), _cdata(from_user), ts, _cdata(content))


class WeChatCipher:
    """安全模式加解密封装（wechatpy.crypto.WeChatCrypto）。"""

    def __init__(self, token, aes_key, appid):
        from wechatpy.crypto import WeChatCrypto
        self._crypto = WeChatCrypto(token, aes_key, appid)

    def decrypt(self, xml_text, msg_signature, timestamp, nonce):
        """解密微信推送的密文消息，返回明文 XML。"""
        return self._crypto.decrypt_message(xml_text, msg_signature, timestamp, nonce)

    def encrypt(self, reply_xml, nonce, timestamp):
        """加密被动回复 XML。"""
        return self._crypto.encrypt_message(reply_xml, nonce, timestamp)


class ReplyCache:
    """MsgId 幂等缓存：微信重试同一 MsgId 时复用上次回复（TTL 默认 2 分钟）。"""

    def __init__(self, ttl=120.0):
        self.ttl = ttl
        self._data = {}
        self._lock = threading.Lock()

    def get(self, key):
        """取缓存；过期或不存在返回 None。"""
        if not key:
            return None
        now = time.time()
        with self._lock:
            item = self._data.get(key)
            if not item:
                return None
            if now - item[0] > self.ttl:
                self._data.pop(key, None)
                return None
            return item[1]

    def set(self, key, value):
        """写缓存，并顺手清理过期项防止无限增长。"""
        if not key:
            return
        with self._lock:
            self._data[key] = (time.time(), value)
            if len(self._data) > 1000:
                cutoff = time.time() - self.ttl
                for k in [k for k, v in self._data.items() if v[0] < cutoff]:
                    self._data.pop(k, None)
