# -*- coding: utf-8 -*-
"""DeepSeek / 硅基流动 调用封装（OpenAI 兼容接口），密钥只从环境变量读取。

硅基流动的 DeepSeek-V4 系列默认可能开启思考（reasoning token 会让 5 秒预算超标），
这里默认传 enable_thinking=False（env LLM_ENABLE_THINKING=0/1 开关）。
"""

import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 4.2
DEFAULT_MAX_TOKENS = 400


class LLMError(Exception):
    """模型调用失败（网络 / 鉴权 / 额度等非超时错误）。"""


class LLMTimeout(LLMError):
    """模型调用超时。"""


def _env_int(name, default):
    """读整型环境变量，非法值回退默认值。"""
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_bool(name, default=False):
    """读布尔型环境变量：1/true/yes/on 为 True，0/false/no/off 为 False。"""
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _rejects_thinking_param(exc):
    """判断异常是否是「接口不认识 enable_thinking 参数」导致的拒绝。"""
    status = getattr(exc, "status_code", None)
    text = str(exc).lower()
    if "enable_thinking" in text:
        return True
    if status == 400 and any(k in text for k in ("extra", "unknown", "unrecognized", "unexpected", "invalid")):
        return True
    return False


class DeepSeekClient:
    """OpenAI 兼容 Chat 客户端（DeepSeek 官方 / 硅基流动均可，靠 DEEPSEEK_BASE_URL 切换）。"""

    def __init__(self, api_key=None, base_url=None, model=None):
        self.api_key = api_key if api_key is not None else os.environ.get("DEEPSEEK_API_KEY", "")
        self.base_url = base_url or os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        self.model = model or os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")
        self._client = None

    def _get_client(self):
        """懒加载 OpenAI SDK 客户端。

        显式 max_retries=0（env LLM_MAX_RETRIES 默认 0）：SDK 默认会重试 2 次，
        4.2s 只是单次尝试超时，重试会把最坏耗时拖到 12s+，击穿微信 5 秒被动回复预算。
        """
        if self._client is None:
            from openai import OpenAI
            max_retries = max(0, _env_int("LLM_MAX_RETRIES", 0))
            self._client = OpenAI(
                api_key=self.api_key, base_url=self.base_url, max_retries=max_retries
            )
        return self._client

    def _create(self, base_kwargs, enable_thinking):
        """发请求；先带 enable_thinking，接口拒绝该参数时降级为不带参数重试一次。"""
        client = self._get_client()
        try:
            return client.chat.completions.create(
                **base_kwargs, extra_body={"enable_thinking": bool(enable_thinking)}
            )
        except Exception as exc:  # noqa: BLE001
            if not _rejects_thinking_param(exc):
                raise
            logger.warning(
                "接口不接受 enable_thinking 参数（%s），降级为不带该参数重试一次", exc
            )
            return client.chat.completions.create(**base_kwargs)

    def chat_result(self, messages, timeout=DEFAULT_TIMEOUT_S, max_tokens=DEFAULT_MAX_TOKENS, temperature=0.3):
        """调用模型并返回 {"content", "finish_reason"}；超时抛 LLMTimeout，其它失败抛 LLMError。

        enable_thinking 由 env LLM_ENABLE_THINKING 控制，默认 0（关闭思考，压 5 秒预算）。
        finish_reason=length 表示输出被 max_tokens 截断，调用方需续写或按句收尾。
        """
        if not self.api_key:
            raise LLMError("DEEPSEEK_API_KEY 未配置")
        enable_thinking = _env_bool("LLM_ENABLE_THINKING", default=False)
        base_kwargs = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": int(max_tokens),
            "timeout": float(timeout),
        }
        try:
            resp = self._create(base_kwargs, enable_thinking)
        except Exception as exc:  # noqa: BLE001 - SDK 异常类型多，按类名归类
            name = type(exc).__name__
            if "Timeout" in name or isinstance(exc, TimeoutError):
                raise LLMTimeout(str(exc)) from exc
            raise LLMError(str(exc)) from exc
        try:
            choice = resp.choices[0]
            content = (choice.message.content or "").strip()
            finish_reason = getattr(choice, "finish_reason", None)
        except Exception as exc:  # noqa: BLE001
            raise LLMError("模型返回格式异常: %s" % exc) from exc
        if not content:
            raise LLMError("模型返回空内容")
        return {"content": content, "finish_reason": finish_reason}

    def chat(self, messages, timeout=DEFAULT_TIMEOUT_S, max_tokens=DEFAULT_MAX_TOKENS, temperature=0.3):
        """兼容旧接口：只返回文本内容。"""
        return self.chat_result(
            messages, timeout=timeout, max_tokens=max_tokens, temperature=temperature
        )["content"]
