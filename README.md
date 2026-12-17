# travel-wechat-bot

万里须行 · 桂林旅游问答微信公众号机器人（个人未认证订阅号，5 秒被动回复短答）。

## 架构

```
微信服务器 → GET/POST /wechat/callback（验签/XML/安全模式）
  → 敏感拦截 → travel_facts 直答 / 意图路由
  → Dify 云端工作流（知识库检索 + DeepSeek 生成）
     或本地 RAG（BM25+向量+RRF）+ DeepSeek（GENERATION_MODE=local 降级）
  → 被动回复 XML（5 秒预算，超时回兜底话术）
```

`POST /api/chat`（JSON，`TRAVEL_API_KEY` 鉴权 + 限流）保留给调试与小程序（M2）；`GET /health` 健康检查。

支持中英日韩（中文 / English / 日本語 / 한국어）：自动识别问题语言、固定话术按语言返回、提示词要求同语言回复，本地检索带跨语言关键词映射。

机器人自称「万里须行旅游助手」。回复按句级边界切段（不截半句话），超长附「回复继续」提示并把剩余内容存会话状态，用户说「继续 / 然后呢」毫秒级续发或带上文续写。

## 目录

- `travel_api/`：服务代码、测试、知识库（`knowledge/` 下 200 座城市的 Markdown：站点 82 城 + 扩展 118 城）、事实种子（`guilin-seed-facts.csv`）、验收问题
- `travel_api/knowledge_src/`：扩展 118 城的卡片数据源（导出脚本在行迹站点工程 `scripts/export_travel_kb.py`，`--extra-dir` 合并导出）
- `travel_api/deploy/`：systemd 单元、隧道守护（断线自动重连）、健康巡检
- `travel_api/DIFY_SETUP.md`：Dify 云端工作流配置步骤
- `deploy-runbook.md`：部署手册（Altare 沙箱 + 隧道 + 公众号后台）
- `work-order-M1.md`：工作单

## 快速开始

```bash
cd travel_api
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                 # 按实际填写，.env 不入库
python -m pytest tests -q                            # 87 个测试（mock，不耗额度）
python run_questions.py --mock                       # 36 个验收问题（含 6 个直答问，mock）
python bench_latency.py --mock                       # 三问冒烟 + 延迟验收（mock）
python app.py                                        # 启动服务（waitress）
```

生产部署（Dify 云工作流、systemd、隧道、公众号后台）见 `deploy-runbook.md` 与 `travel_api/DIFY_SETUP.md`。
