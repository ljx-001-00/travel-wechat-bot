# 工作单 M1：公众号 24 小时在线问答后端（给编码 AI）

分工：Ren 负责策划与部署；编码 AI 负责本工作单的代码实现。完成后把代码推到 GitHub 分支 `feat/travel-api`（dify-chatbot-data-analysis 仓），Ren 拉取后部署到 Altare 并联调。

## 背景

**目标**：让微信公众号（个人未认证订阅号）实现 24 小时旅游问答。把 `dify-chatbot-data-analysis` 的公众号客服后端从「价格路由 / Dify 工作流」改造成「意图路由 → RAG 检索 → DeepSeek 生成」的旅游问答服务。

- 原链路：微信 XML 回调 → 价格路由 / Dify 工作流 → 被动回复（同步，5 秒硬限）。
- 新链路（主线）：微信服务器 → `GET/POST /wechat/callback`（验签、XML 解析、安全/明文解密）→ 意图路由 → `travel_facts` 直答 / RAG 检索 → DeepSeek 生成 → 被动回复 XML。
- 兼有链路：`POST /api/chat`（JSON）保留，供小程序（M2，后置）与本地调试使用，与公众号链路共用同一套路由 / RAG / LLM / 落库。

**公众号硬约束（必须按此设计）**：微信要求被动回复在 **5 秒内**返回，超时即断连；个人未认证订阅号**没有客服消息接口**，无法异步补发。因此公众号链路必须「短答 + 5 秒预算内完成，答不完回兜底话术」，不能沿用 20 秒超时；**不要**采用「回空串拖时间靠微信重试」的做法（官方文档明确回空串后微信不再重试，行为不可靠）。

参考文件（仓库内）：
- `03_源代码/微信回调服务/wechat_public_bot.py`（客服骨架：敏感拦截、上下文、兜底、预热）
- `03_源代码/微信回调服务/price_router.py`（查表直答模式）
- `05_知识库素材/`（原知识库素材格式参考）
- 另一个仓库 `rag-knowledge-base`（混合检索 BM25+向量+RRF、重排、FastAPI 服务）——检索模块从这里复用

### 仓库地址（已核实存在，均为公开仓）

- 主仓：`https://github.com/ljx-001-00/dify-chatbot-data-analysis`（`main` 分支已含上述参考文件；从 `main` 切出 `feat/travel-api`）
- 检索仓：`https://github.com/ljx-001-00/rag-knowledge-base`（本地目录 `Desktop/RAG私有化知识库问答系统` 即此仓；检索逻辑在 `app/retrieval/`）
- 约定：以 GitHub 两仓为准，不要从本地零散副本拷代码；`travel_api/` 必须自包含，**不跨仓 import** `rag-knowledge-base` 的模块（将其检索逻辑复制/精简进 `travel_api/`）。

## 交付物

新建目录 `travel_api/`（仓库根目录），包含：

```
travel_api/
  app.py            # Flask+waitress 入口，POST /api/chat，GET /health，GET/POST /wechat/callback
  wechat_adapter.py # 公众号回调适配（验签、XML 解析与被动回复、安全/明文解密、MsgId 幂等）
  intent_router.py  # 意图识别与分发
  rag_service.py    # 检索封装（复用 rag-knowledge-base 的检索逻辑）
  llm_client.py     # DeepSeek 调用（OpenAI 兼容接口）
  db.py             # SQLite 初始化与读写
  schema.sql        # 建表脚本
  requirements.txt
  .env.example
  knowledge/
    guilin.md       # 桂林知识库文档（按下方结构）
  tests/
    test_api.py     # 接口与路由测试（mock LLM）
    questions_guilin.json  # 30 个验收问题
```

`requirements.txt` 需包含：flask、waitress、python-dotenv、openai、sentence-transformers、rank-bm25、jieba、wechatpy（安全模式另加 cryptography）、pytest（重排器/onnx 依赖可选）。

## 不在本工作单范围（M2：小程序侧，后置/可选）

主线是公众号；以下内容**不在 M1**，编码 AI 不要顺手做，验收也不依赖它们：

- 小程序云函数 `aiChat` 代理（调 `/api/chat`、带 `X-API-Key` 头、把 `itinerary` 渲染成行程卡片、写入记录）。当前小程序 v4.1.0 云函数只有 `updateProfile` / `deleteAccount` / `reminderService`，**没有 `aiChat`**；公众号跑通后再另开工作单 M2。
- 小程序前端改动（传入真实 `visited_cities`、入口按钮、结果展示）。
- 把隧道 URL 与 `API_KEY` 配进云函数 env（M2 部署阶段做）。

M1 验收以 `pytest` + 本地模拟微信 XML 回调 `curl /wechat/callback` 为准。

## 接口契约

`POST /api/chat`
请求：`{"openid": "string", "message": "string", "visited_cities": ["桂林","长沙"]}`
响应：`{"reply": "string", "intent": "spots|food|transport|hotel|budget|itinerary|chat|blocked", "itinerary": null | {"days": [{"day":1,"city":"桂林","items":[{"time":"上午","name":"象鼻山","note":"..."}]}]}, "latency_ms": 1234}`

`GET /health` → `{"status":"ok","kb_chunks": N, "db": "ok"}`

### 公众号回调契约（主入口，5 秒硬限）

`GET /wechat/callback?signature=&timestamp=&nonce=&echostr=`（公众号后台配置服务器时验证）→ 按 `signature = sha1(sort(WECHAT_TOKEN, timestamp, nonce))` 验签，通过原样返回 `echostr`，失败返回 403。

`POST /wechat/callback` → 请求体为微信 XML（`MsgType=text` 等），URL 带 `signature/timestamp/nonce`（安全模式另加 `msg_signature` 与 `openid`，用 `WECHAT_AES_KEY` 解密）。验签通过后把 `FromUserName` 作为 openid 走内部问答，返回被动回复 XML：

```xml
<xml>
  <ToUserName><![CDATA[用户openid]]></ToUserName>
  <FromUserName><![CDATA[公众号原始ID]]></FromUserName>
  <CreateTime>1234567890</CreateTime>
  <MsgType><![CDATA[text]]></MsgType>
  <Content><![CDATA[回复内容]]></Content>
</xml>
```

- 验签失败返回 403；非文本消息（event/图片/语音等）回固定引导话术（如「请直接发送文字问题」），不调模型。
- `MsgId` 幂等：同一 `MsgId` 的重复 POST 直接返回已缓存结果，不重复调模型、不重复落库（缓存约 2 分钟）。
- 支持明文与安全模式（参考原 `wechat_public_bot.py` 里 `wechatpy.crypto.WeChatCrypto` 的用法），由 `WECHAT_AES_KEY` 是否为空决定。
- 公众号链路走微信签名验签，**不要求** `X-API-Key`；`API_KEY` 只保护 `/api/chat`。

## 功能要求

1. **敏感拦截**：复用原 `wechat_public_bot.py` 的 L2/L3 正则规则，命中直接返回固定话术，`intent="blocked"`，不调模型。
   - 固定话术须改写为旅游客服语境，不得照搬原文中的「订单号 / 售后 / 退货 / 退款」等电商话术。
   - L2 中易误伤旅游正常提问的单词（如 `举报`、`媒体` 单独出现）收窄为组合词（如 `媒体曝光`、`举报到`、`举报你们`），避免「举报乱收费」「媒体报道的景点」被拦。测试用例里体现这一取舍。
2. **意图路由**（规则优先，关键词+正则；未命中走 RAG 兜底）：
   - `spots` 景点、`food` 美食、`transport` 交通、`hotel` 住宿、`budget` 预算、`itinerary` 行程生成、`chat` 闲聊兜底。
   - 结构化直答：开放时间、票价类问题查 `travel_facts` 表直接回答（毫秒级），查不到再走 RAG。
3. **RAG 问答**：检索 `knowledge/` 文档（bge-small-zh 嵌入；重排器做成 env 开关 `USE_RERANKER=0/1`，默认 0），取 top-4 段落拼进提示词；无相关段落时回复「这个我还不太清楚」类兜底，不编造。
   - **索引方式**：单份 `guilin.md`，不做 faiss 持久化、不设单独建索引步骤。`rag_service.py` 启动时读取 `KNOWLEDGE_DIR`（默认 `./knowledge`）下全部 `*.md`，按 `##` 小节/段落切块（每块约 200–300 字，保留小节标题作上下文），一次性构建 BM25（jieba 分词）+ 向量（`EMBED_MODEL`，默认 `BAAI/bge-small-zh-v1.5`，sentence-transformers CPU）内存索引，RRF 融合（k=60）。`/health` 返回的 `kb_chunks` 必须来自该索引且 > 0，以证明索引已建好。
   - 重排器实现参考 `rag-knowledge-base` 的 `app/retrieval/reranker_onnx.py`（仅当 `USE_RERANKER=1` 时才加载，默认不下载重排模型）。
   - 首次启动需下载嵌入模型（约 100 MB），网络受限时允许在 `.env` 设 `HF_ENDPOINT=https://hf-mirror.com`；`.env.example` 里以注释给出。
4. **生成约束**（系统提示词写死）：只基于检索段落作答；票价/开放时间/班次标注「以官方为准」；不编造景点与班次；订票支付类问题引导官方渠道；回复 ≤ 600 字（行程类除外）。**公众号链路另用精简版提示词**：普通问答 ≤ 120 字、行程摘要 ≤ 150 字（否则 5 秒内生成不完），`/api/chat` 保持 ≤ 600 字。
5. **行程生成**：`itinerary` 意图产出结构化 JSON（天数从问题解析，默认 2 天；结合 `visited_cities` 避免重复推荐已去景点）；同时生成一段文本版 `reply`。公众号链路只回精简文本版行程（合理压缩到 ≤ 150 字，如「D1 上午象鼻山—下午两江四湖；D2 漓江竹筏—阳朔西街」），结构化 JSON 留给 `/api/chat`。
6. **上下文**：按 openid 保存最近 2 轮问答摘要做指代消解（「那附近呢」→ 上一轮城市/景点），内存 + SQLite 双写，重启不丢。
7. **落库**：每问答写 `qa_log`（openid、message、reply、intent、latency_ms、created_at、channel=`wechat`/`api`）。
8. **配置**：全部走 env——`PORT=8080`、`DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL=https://api.deepseek.com`、`DEEPSEEK_MODEL=deepseek-chat`、`DB_PATH`、`USE_RERANKER`、`EMBED_MODEL=BAAI/bge-small-zh-v1.5`、`KNOWLEDGE_DIR=./knowledge`、`API_KEY`（默认留空）、`RATE_LIMIT_PER_MIN=10`、`WECHAT_TOKEN`、`WECHAT_APPID`、`WECHAT_AES_KEY`（留空=明文模式）、`WECHAT_SYNC_TIMEOUT=4.2`、`WECHAT_MAX_TOKENS=220`。`.env.example` 只放占位符。**禁止硬编码任何真实密钥。**
9. **超时与健壮性**：`/api/chat` 的 LLM 调用超时 20s，超时返回兜底文案并记录；公众号链路按第 11 条走 5 秒预算。接口整体不抛 500（异常统一兜底：JSON 接口回兜底 JSON，公众号接口回兜底 XML 被动回复）。`app.py` 用 `waitress` 启动（单进程多线程），加入 `requirements.txt`；保持 `python app.py` 启动方式不变。
10. **鉴权与限流**（隧道公开后防刷额度，必须实现）：
    - 鉴权：`API_KEY` 为空时不做校验（本地/测试方便）；非空时 `/api/chat` 必须校验请求头 `X-API-Key`，缺失或不一致返回 HTTP 401 `{"error": "unauthorized"}`，不调模型、不落库。`/health` 不校验。常量时间比较（`hmac.compare_digest`）。
    - 限流：按 openid 内存滑动窗口，每分钟最多 `RATE_LIMIT_PER_MIN` 次（默认 10）。超限不调模型，返回 HTTP 200 固定提示：`{"reply": "提问太频繁，请稍后再试", "intent": "blocked", "itinerary": null, "latency_ms": N}`（公众号链路回对应文本 XML）。超限请求不写入 `qa_log`。
11. **公众号链路 5 秒预算**（个人未认证订阅号无客服消息接口，只能被动回复）：
    - 总预算 `WECHAT_SYNC_TIMEOUT`（默认 4.2s，从收到 POST 起算，含上下文、检索、LLM）；LLM 请求 `timeout` 取剩余预算，`max_tokens=WECHAT_MAX_TOKENS`（默认 220）。敏感拦截与 `travel_facts` 直答是快路径（毫秒级），不占 LLM 预算。
    - 预算内完成 → 立即返回被动回复 XML；超时或异常 → 返回固定兜底话术 XML（如「这个问题需要多查一会儿，请稍后再发一次~」），HTTP 200，不空白、不 500；超时写日志，`qa_log` 里 reply 记兜底话术。
    - 超时即放弃本次生成，不留后台线程继续调模型；在途公众号请求数超过 `WECHAT_MAX_CONCURRENCY`（默认 8，走 env）时直接回「当前提问的人有点多，请稍后再试」XML。
    - 公众号链路同样受敏感拦截、上下文、限流约束；`/api/chat` 链路保持 20s 超时与 600 字上限不变。

## 数据库 schema

```sql
CREATE TABLE qa_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  openid TEXT, message TEXT, reply TEXT, intent TEXT,
  latency_ms INTEGER, channel TEXT DEFAULT 'api',   -- wechat | api
  created_at TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE travel_facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  city TEXT, name TEXT, type TEXT,       -- type: spot|transport|hotel
  open_time TEXT, ticket TEXT, note TEXT
);
CREATE TABLE sessions (
  openid TEXT PRIMARY KEY, summary TEXT, updated_at TEXT
);
```

## 桂林知识库文档结构（knowledge/guilin.md）

五段：`## 景点`（漓江、阳朔、象鼻山、两江四湖、遇龙河、龙脊梯田、芦笛岩、东西巷，每处：位置、开放时间、票价、游玩时长、亮点、避坑）、`## 美食`（米粉、啤酒鱼、油茶、桂花糕等，含推荐区域与人均）、`## 交通`（两江机场、桂林站/北站/西站、市区交通、去阳朔方式）、`## 住宿`（市中心、阳朔西街、遇龙河区域对比）、`## 行程模板`（1 日/2 日/3 日各一份）。
内容要求：票价与开放时间写「以官方为准」可接受，但不得编造不存在的景点；不确定的数据标注「待核实」。

## 验收

- `tests/test_api.py` 全绿（mock LLM，不耗 API 额度）：
  - JSON 接口：拦截（含旅游场景话术不含电商词、正常提问不被 L2 误拦）、路由、直答、兜底、行程 JSON 结构、落库、鉴权（`API_KEY` 设了/没设、错 key 401）、限流（超限回固定提示且不落库）各至少 1 例。
  - 公众号回调（`tests/test_wechat.py` 或并入 `test_api.py`）：GET 验签回 `echostr`、错签名 403、明文模式 POST 被动回复 XML 格式（To/From 互换、MsgType=text、Content 非空）、安全模式加解密、非文本消息回引导话术、同一 `MsgId` 重复 POST 不重复调模型/不重复落库、慢 LLM（mock sleep > 预算）走 5 秒兜底 XML、限流超限回提示 XML、`qa_log.channel='wechat'`。
- `questions_guilin.json` 30 问（景点 8 / 美食 5 / 交通 5 / 住宿 4 / 预算 4 / 行程 4），本地跑通并输出答复清单供人工抽查；另用同一批问题走公众号链路（测试客户端模拟微信 XML），检查普通问答 ≤ 120 字、行程摘要 ≤ 150 字、P95 耗时 ≤ 4.2s（mock LLM 时只验预算逻辑）。
- `python app.py` 在干净 venv 按 requirements 能启动，`/health` 返回 `status=ok`、`kb_chunks>0`、`db=ok`；本地按微信签名公式构造 GET/POST 调 `/wechat/callback` 能通过并拿到 XML 回复。
- 代码风格：与原仓库一致（中文注释、函数级 docstring）；不改动原 `03_源代码/` 任何文件。

## 给编码 AI 的开工提示词（可直接粘贴）

> 你在 dify-chatbot-data-analysis 仓（https://github.com/ljx-001-00/dify-chatbot-data-analysis，从 main 切出 feat/travel-api）工作。目标：让微信公众号（个人未认证订阅号）24 小时在线旅游问答。按工作单 M1 实现：新建 travel_api/ 目录（自包含，不跨仓 import），Flask+waitress 入口。主线是公众号回调 GET/POST /wechat/callback：参考 03_源代码/微信回调服务/wechat_public_bot.py 的验签与 wechatpy 安全/明文加解密，解析微信 XML，FromUserName 作 openid，5 秒内返回被动回复 XML（总预算 WECHAT_SYNC_TIMEOUT 默认 4.2s、WECHAT_MAX_TOKENS 默认 220、回复 ≤120 字/行程 ≤150 字，超时或异常回兜底话术 XML，MsgId 幂等去重）；同时保留 POST /api/chat（JSON，20s 超时、≤600 字）与 GET /health 给小程序（M2 后置）和调试用。意图路由（spots/food/transport/hotel/budget/itinerary/chat/blocked）；敏感拦截复用原 L2/L3 正则但话术改写为旅游客服语境（不含订单/售后等电商词），L2 易误伤单词收窄为组合词；RAG 检索参考 https://github.com/ljx-001-00/rag-knowledge-base 的 app/retrieval/ 逻辑（bge-small-zh 嵌入 + BM25 + RRF，切块后启动时在内存建索引，不持久化 faiss；重排器 env 开关 USE_RERANKER 默认关）；LLM 用 DeepSeek OpenAI 兼容接口，密钥走 env；SQLite 三表 qa_log（含 channel）/travel_facts/sessions；/api/chat 按 API_KEY env 校验 X-API-Key 头（为空不校验，错误回 401）并单 openid 每分钟 10 次限流（超限回固定提示、不落库）；写 knowledge/guilin.md（五段结构）；写 tests（mock LLM，覆盖 JSON 接口与公众号回调/签名/加密/幂等/超时兜底/鉴权/限流）与 30 个桂林验收问题。先读原 wechat_public_bot.py 与 price_router.py 再动手；不改动 03_源代码/；不硬编码密钥；不做小程序云函数 aiChat 等 M2 内容。完成标准：测试全绿、/health 正常（kb_chunks>0）、30 问答复清单产出、模拟微信 XML 回调可拿到回复。
