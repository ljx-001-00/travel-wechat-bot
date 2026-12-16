# 修复工单 M1-LAT：延迟与检索质量（给编码 AI）

仓库：`ljx-001-00/travel-wechat-bot`（main）。背景：硅基流动 DeepSeek-V4.1-Flash 已接通（GENERATION_MODE=local），但 2026-12-16 实测两个问题，修完推回 main，Ren 部署验收。

## 问题 1：LLM 延迟超微信 5 秒被动回复预算

实测（/api/chat）：美食问 4912ms、行程问 8348/7880ms；直连 API 3.49s，其中 reasoning token 占 completion 的 106/131。

要求：
1. `llm_client.py` 调用硅基流动时默认传 `enable_thinking: false`（OpenAI 兼容接口的 extra_body 或顶层字段，按硅基流动文档），做成 env 开关 `LLM_ENABLE_THINKING=0/1`（默认 0）。若接口拒绝该参数，捕获后降级为不带参数重试一次并打日志。
2. 回复长度收紧：普通问答 max_tokens ≤ 400；行程生成 max_tokens ≤ 600，提示词要求简洁（每天 ≤ 4 个点、每点一句话）。
3. 超时预算：LLM 调用超时从 20s 改为 4.2s（env `LLM_TIMEOUT_S`），超时走现有兜底文案；接口总耗时目标 P95 ≤ 4500ms。
4. 行程两段式（可选但推荐）：先用行程模板直答骨架（结构化表/模板命中时毫秒级），LLM 只做润色且限长；模板未命中再全量生成。

## 问题 2：检索没召回美食与行程内容

实测：「桂林有什么好吃的」回复称资料无美食信息（知识库 `knowledge/guilin.md` 明明有 `## 美食` 段）；行程问回复称资料未提供每日景点（有 `## 行程模板` 段）。当前部署 EMBED_PROVIDER=none（纯 BM25）。

要求：
1. 分块按 `##` 二级标题切分并保留标题进 chunk 文本（标题词参与匹配）；美食/行程类意图做意图→章节加权：intent=food 时 `## 美食` 段 chunk 优先，intent=itinerary 时 `## 行程模板` 段优先。
2. 覆盖率门槛复查：当前防硬凑的门槛可能把美食段误杀；给出调整后阈值与理由，写入代码注释。
3. 向量检索：支持 `EMBED_PROVIDER=fastembed`（ONNX bge-small-zh，轻量、无 torch）作为 sentence-transformers 的替代，requirements 增加 fastembed；BM25+向量 RRF 融合保持。部署侧（Ren）决定开哪个，代码两种都要能跑。
4. 补测试：美食问必须召回美食段并答出具体食物（米粉/啤酒鱼等种子内容）；行程问必须包含行程模板中的具体景点名。

## 验收标准

- 冒烟三问（美食/两日游/象鼻山门票）：美食答出具体食物与人均（种子数字）；行程答出按天景点序列；直答不变。
- 延迟：美食与行程两问 latency_ms 均 ≤ 4500（各跑 3 次取最大值），直连 API enable_thinking=false 的耗时数据附在提交说明里。
- 全部测试通过（含新增用例）；不硬编码密钥；env 新增项同步 `.env.example`（LLM_ENABLE_THINKING、LLM_TIMEOUT_S、EMBED_PROVIDER 说明）。

## 给编码 AI 的开工提示词（可直接粘贴）

> 你在 travel-wechat-bot 仓库工作。按修复工单 M1-LAT 处理两个问题：(1) 延迟——llm_client.py 默认传 enable_thinking=false（env 开关 LLM_ENABLE_THINKING 默认 0，接口拒绝时降级重试），普通问答 max_tokens≤400、行程≤600，LLM 超时改 4.2s（env LLM_TIMEOUT_S），行程优先模板直答骨架；(2) 检索——知识库按 ## 标题分块且标题入 chunk，food/itinerary 意图对对应章节加权，复查覆盖率门槛，新增 EMBED_PROVIDER=fastembed 支持（ONNX bge-small-zh）。补测试：美食问答出具体食物、行程问含模板景点、三问延迟各 3 次最大值 ≤4500ms。完成标准：测试全绿，提交说明附延迟数据。
