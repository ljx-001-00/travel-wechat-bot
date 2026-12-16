# -*- coding: utf-8 -*-
"""DeepSeek 调用封装（OpenAI 兼容接口），密钥只从环境变量读取。"""

import os


class LLMError(Exception):
    """模型调用失败（网络 / 鉴权 / 额度等非超时错误）。"""


class LLMTimeout(LLMError):
    """模型调用超时。"""


class DeepSeekClient:
    """DeepSeek Chat 客户端（OpenAI 兼容 /chat/completions）。"""

    def __init__(self, api_key=None, base_url=None, model=None):
        self.api_key = api_key if api_key is not None else os.environ.get("DEEPSEEK_API_KEY", "")
        self.base_url = base_url or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.model = model or os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        self._client = None

    def _get_client(self):
        """懒加载 OpenAI SDK 客户端。"""
        if self._client is None:
            from openai import OpenAI
            self._client = OpenAI(api_key=self.api_key, base_url=self.base_url)
        return self._client

    def chat(self, messages, timeout=20.0, max_tokens=600, temperature=0.3):
        """调用模型生成回复；超时抛 LLMTimeout，其它失败抛 LLMError。"""
        if not self.api_key:
            raise LLMError("DEEPSEEK_API_KEY 未配置")
        try:
            resp = self._get_client().chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 - SDK 异常类型多，按类名归类
            name = type(exc).__name__
            if "Timeout" in name or isinstance(exc, TimeoutError):
                raise LLMTimeout(str(exc)) from exc
            raise LLMError(str(exc)) from exc
        try:
            content = (resp.choices[0].message.content or "").strip()
        except Exception as exc:  # noqa: BLE001
            raise LLMError("模型返回格式异常: %s" % exc) from exc
        if not content:
            raise LLMError("模型返回空内容")
        return content
