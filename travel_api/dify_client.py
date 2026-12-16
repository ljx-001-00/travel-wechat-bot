# -*- coding: utf-8 -*-
"""Dify 云端工作流调用封装（知识库检索 + DeepSeek 生成都在 Dify 工作流里）。

接口契约见 DIFY_SETUP.md：
- 开始节点输入：query（用户问题，用于知识检索）、instruction（补充要求：字数/行程/历史摘要）
- 结束节点输出：answer（回复文本）
"""

import os

import requests


class DifyError(Exception):
    """Dify 工作流调用失败（非超时类错误）。"""


class DifyTimeout(DifyError):
    """Dify 工作流调用超时。"""


class DifyClient:
    """Dify Workflow API 客户端（blocking 模式）。"""

    def __init__(self, api_key=None, workflow_url=None):
        self.api_key = api_key if api_key is not None else os.environ.get("DIFY_API_KEY", "")
        self.workflow_url = workflow_url or os.environ.get(
            "DIFY_WORKFLOW_URL", "https://api.dify.ai/v1/workflows/run"
        )

    def run_workflow(self, query, user="anonymous", instruction="", timeout=20.0):
        """调用工作流并返回回复文本；超时抛 DifyTimeout，其它失败抛 DifyError。"""
        if not self.api_key:
            raise DifyError("DIFY_API_KEY 未配置")
        headers = {
            "Authorization": "Bearer %s" % self.api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "inputs": {"query": query, "instruction": instruction or ""},
            "response_mode": "blocking",
            "user": user or "anonymous",
        }
        timeout = max(0.1, float(timeout or 20.0))
        try:
            resp = requests.post(self.workflow_url, json=payload, headers=headers, timeout=timeout)
        except requests.exceptions.Timeout as exc:
            raise DifyTimeout(str(exc)) from exc
        except requests.exceptions.RequestException as exc:
            raise DifyError(str(exc)) from exc
        if resp.status_code >= 400:
            raise DifyError("Dify HTTP %s: %s" % (resp.status_code, str(resp.text)[:200]))
        try:
            result = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise DifyError("Dify 返回非 JSON: %s" % exc) from exc
        data = result.get("data") or {}
        status = data.get("status")
        if status != "succeeded":
            raise DifyError("Dify 工作流未成功: status=%s error=%s" % (status, data.get("error")))
        outputs = data.get("outputs") or {}
        answer = str(outputs.get("answer") or outputs.get("text") or "").strip()
        if not answer:
            raise DifyError("Dify 未返回 answer 字段")
        return answer
