# -*- coding: utf-8 -*-
"""pytest 公共夹具：假 LLM、临时数据库、禁用嵌入模型下载。"""

import os
import sys
import time
from pathlib import Path

import pytest

_TRAVEL_API_DIR = Path(__file__).resolve().parents[1]
if str(_TRAVEL_API_DIR) not in sys.path:
    sys.path.insert(0, str(_TRAVEL_API_DIR))

from llm_client import LLMTimeout  # noqa: E402


class FakeLLM:
    """可控的假 LLM：记录调用参数，按需返回固定文本、延迟或抛异常。"""

    def __init__(self, reply="这是模拟回答。", exc=None, delay=0.0):
        self.reply = reply
        self.exc = exc
        self.delay = delay
        self.calls = []

    def chat(self, messages, timeout=20.0, max_tokens=600, temperature=0.3):
        """模拟 chat：记录参数；delay 超过 timeout 时抛 LLMTimeout。"""
        self.calls.append({
            "messages": messages,
            "timeout": timeout,
            "max_tokens": max_tokens,
            "temperature": temperature,
        })
        if self.delay:
            wait = min(self.delay, timeout) if timeout else self.delay
            if wait > 0:
                time.sleep(wait)
            if timeout is not None and self.delay >= timeout:
                raise LLMTimeout("fake timeout")
        if self.exc is not None:
            raise self.exc
        return self.reply


def db_rows():
    """读取当前测试库的 qa_log 全部记录。"""
    import sqlite3
    conn = sqlite3.connect(os.environ["DB_PATH"])
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM qa_log ORDER BY id")]
    finally:
        conn.close()


@pytest.fixture
def app_factory(monkeypatch, tmp_path):
    """返回 _make(llm_client=None, **env) -> Flask app；每个测试独立临时数据库。"""

    def _make(llm_client=None, rag_service=None, dify_client=None, **env):
        defaults = {
            "DB_PATH": str(tmp_path / "travel_test.db"),
            "KNOWLEDGE_DIR": str(_TRAVEL_API_DIR / "knowledge"),
            "EMBED_PROVIDER": "none",
            "USE_RERANKER": "0",
            "GENERATION_MODE": "dify" if dify_client is not None else "local",
            "DIFY_API_KEY": "",
            "DIFY_WORKFLOW_URL": "https://api.dify.ai/v1/workflows/run",
            "LLM_TIMEOUT_S": "4.2",
            "LLM_ENABLE_THINKING": "0",
            "API_KEY": "",
            "TRAVEL_API_KEY": "",
            "RATE_LIMIT_PER_MIN": "100",
            "WECHAT_TOKEN": "testtoken",
            "WECHAT_APPID": "wx1234567890abcdef",
            "WECHAT_AES_KEY": "",
            "WECHAT_SYNC_TIMEOUT": "4.2",
            "WECHAT_MAX_TOKENS": "220",
            "WECHAT_MAX_CONCURRENCY": "8",
        }
        defaults.update({k: str(v) for k, v in env.items()})
        for k, v in defaults.items():
            monkeypatch.setenv(k, v)
        import app as app_module
        return app_module.create_app(
            llm_client=llm_client, rag_service=rag_service, dify_client=dify_client
        )

    return _make
