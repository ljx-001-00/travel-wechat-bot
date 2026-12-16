# -*- coding: utf-8 -*-
"""延迟冒烟：美食 / 桂林两日游 / 象鼻山门票各跑 N 次取最大 latency_ms，验收 ≤ 4500ms。

用法：
  python bench_latency.py             # 使用当前 .env 配置（真实 LLM / Dify）
  python bench_latency.py --mock      # 不调真实模型，只验证脚本与检索链路
  python bench_latency.py --repeat 3  # 每个问题跑 3 次取最大值（默认 3）
"""

import argparse
import os
import sys
import tempfile
import time
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_BASE_DIR))

from app import create_app  # noqa: E402

MAX_LATENCY_MS = 4500

CASES = [
    ("美食", "桂林有什么好吃的", ["米粉", "啤酒鱼"]),
    ("两日游", "桂林两天怎么玩", ["象鼻山", "漓江"]),
    ("门票直答", "象鼻山门票多少钱", ["免费", "预约"]),
]


class MockLLM:
    """--mock 模式用的假模型：返回满足冒烟断言的固定答复。"""

    def chat(self, messages, timeout=4.2, max_tokens=400, temperature=0.3):
        time.sleep(0.02)
        return ("桂林米粉、啤酒鱼、油茶值得一试。行程：D1 象鼻山与东西巷，D2 漓江游船到阳朔、遇龙河竹筏。")


def main():
    parser = argparse.ArgumentParser(description="三问冒烟 + 延迟验收")
    parser.add_argument("--mock", action="store_true", help="使用假 LLM，不消耗额度")
    parser.add_argument("--repeat", type=int, default=3, help="每个问题重复次数（默认 3）")
    args = parser.parse_args()

    os.environ.setdefault("API_KEY", "")
    os.environ.setdefault("TRAVEL_API_KEY", "")
    os.environ.setdefault("RATE_LIMIT_PER_MIN", "0")
    os.environ.setdefault("WECHAT_TOKEN", "testtoken")
    tmp_db = os.path.join(tempfile.gettempdir(), "travel_api_bench.db")
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    os.environ.setdefault("DB_PATH", tmp_db)
    if args.mock:
        os.environ["GENERATION_MODE"] = "local"
        os.environ["EMBED_PROVIDER"] = "none"

    app = create_app(llm_client=MockLLM() if args.mock else None)
    client = app.test_client()

    failed = False
    print("模式: %s | 每个问题跑 %d 次 | 目标最大延迟 ≤ %d ms" % (
        "mock" if args.mock else os.environ.get("GENERATION_MODE") or "auto", args.repeat, MAX_LATENCY_MS))
    for label, question, expect_words in CASES:
        latencies = []
        last_reply = ""
        for _ in range(max(1, args.repeat)):
            resp = client.post(
                "/api/chat",
                json={"openid": "openid_bench", "message": question},
            )
            data = resp.get_json() or {}
            latencies.append(int(data.get("latency_ms") or 0))
            last_reply = data.get("reply", "")
        worst = max(latencies)
        missing = [w for w in expect_words if w not in last_reply]
        ok = worst <= MAX_LATENCY_MS and not missing
        if not ok:
            failed = True
        print("[%s] %s 延迟=%sms 最大=%dms %s" % (
            "PASS" if ok else "FAIL", label, latencies, worst,
            "" if not missing else "缺关键词:" + ",".join(missing)))
        print("     -> %s" % last_reply.replace("\n", " ")[:110])

    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
