# 部署手册（Ren 负责）：travel_api 上 Altare ren-sandbox（公众号 24h 在线问答）

前提：编码 AI 已把 `travel_api/` 推到 dify-chatbot-data-analysis 仓分支 `feat/travel-api`，且 tests 全绿。Lin 提供 DeepSeek API Key（他在 platform.deepseek.com 创建，充值 ¥10–20；key 只进容器 env 文件，不进聊天与仓库）。

公众号信息准备（Lin 在公众号后台提供，只进 `.env`）：
- 公众号「设置与开发 → 基本配置」里的 **AppID**（安全模式需要，对应 `WECHAT_APPID`）。
- **Token**：自己定一串 3–32 位英文数字（对应 `WECHAT_TOKEN`），后台「服务器配置」与 `.env` 填同一个。
- **EncodingAESKey**：后台点随机生成（43 位，对应 `WECHAT_AES_KEY`）；**建议用安全模式**，嫌麻烦留空走明文模式也可用。
- 确认旧回调已停用：原 `wechat_public_bot.py` / frp / 其他服务不能再占用同一个公众号的「服务器配置」，只能有一个生效入口。旧代码先别删，留给回滚。
- 目标账号是**个人未认证订阅号**：没有客服消息接口，只能 5 秒内被动回复，无需 AppSecret / access_token / IP 白名单。

## 步骤

1. **进容器**：Altare 控制台终端（console.altare.gg → ren-sandbox → console）。Ren 的 VM 无法直连其 SSH 端口，全程用控制台终端。
2. **装环境**（复用既有部署包 `altare-bootstrap.sh`）：python3、python3-venv、git、tmux；确认内存与磁盘余量（4.4 GiB / 15 GiB）。
3. **拉代码**：`git clone` 仓库（公开仓无需凭据），切分支 `feat/travel-api`，进 `travel_api/`。
4. **建 venv 装依赖**：`pip install -r requirements.txt`（含 sentence-transformers + torch CPU，预计 20–40 分钟）。**local 降级模式推荐 ONNX 轻量嵌入**：装 `flask waitress python-dotenv requests wechatpy cryptography openai rank-bm25 jieba numpy fastembed` 后设 `EMBED_PROVIDER=fastembed`（bge-small-zh ONNX，无 torch）；纯 BM25 用 `EMBED_PROVIDER=none`；只有 `EMBED_PROVIDER=st` 才需要 sentence-transformers+torch。**只用 Dify 模式**（`GENERATION_MODE=dify`）可只装 `flask waitress python-dotenv requests wechatpy cryptography`。重排器默认关（`USE_RERANKER=0`）。
5. **写 env**：容器内 `travel_api/.env`（chmod 600）：`PORT=8080`、`GENERATION_MODE=dify`（或 `local` 走硅基流动/DeepSeek 直连）、`DIFY_API_KEY=<Dify 云端应用 API Key>`、`DIFY_WORKFLOW_URL=https://api.dify.ai/v1/workflows/run`、`DEEPSEEK_API_KEY=<local 模式用；dify 模式可留空>`、`DEEPSEEK_BASE_URL=<DeepSeek 官方或硅基流动地址>`、`DEEPSEEK_MODEL=<模型名>`、`LLM_ENABLE_THINKING=0`、`LLM_TIMEOUT_S=4.2`、`LLM_MAX_RETRIES=0`、`EMBED_PROVIDER=fastembed`（或 `none`/`st`）、`USE_RERANKER=0`、`DB_PATH=./travel.db`、`EMBED_MODEL=BAAI/bge-small-zh-v1.5`、`KNOWLEDGE_DIR=./knowledge`、`RATE_LIMIT_PER_MIN=10`、`TRAVEL_API_KEY=<Ren 用 openssl rand -hex 24 生成，只给 /api/chat（小程序 M2）用，兼容旧名 API_KEY>`、`WECHAT_TOKEN=<与公众号后台服务器配置一致>`、`WECHAT_APPID=<公众号 AppID>`、`WECHAT_AES_KEY=<EncodingAESKey，明文模式留空>`、`WECHAT_SYNC_TIMEOUT=4.2`、`WECHAT_MAX_TOKENS=220`、`WECHAT_MAX_CONCURRENCY=8`。key 不经过聊天记录：Lin 在控制台终端自己输入，或 Ren 指导他用 echo 写入。若首次启动下载嵌入模型卡住，在 `.env` 追加 `HF_ENDPOINT=https://hf-mirror.com` 后重启。
6. **Dify 云端工作流 + 初始化**：按 `travel_api/DIFY_SETUP.md` 在 Dify 云建工作流（开始节点输入 `query`/`instruction`，知识检索挂 200 城知识库——上传 `travel_api/knowledge/*.md` 或整包 `exports/travel_kb_bundle.md`，LLM 挂 DeepSeek，结束节点输出 `answer`），发布并创建 API Key；`run_questions.py` 跑 36 问答通；local 模式用 `python bench_latency.py --repeat 3` 做三问延迟验收（美食/两日游/象鼻山门票，最大延迟 ≤ 4500ms）。本地初始化：跑 schema 建表、灌 `travel_facts` 种子数据；启动后 curl 验证：`/health` 返回 `{"status":"ok","kb_chunks": >0,"db":"ok"}`（200 城下 kb_chunks 约 3700+；Dify 模式下 kb_chunks 只表示本地文档在位）；按微信签名公式构造 GET 调 `/wechat/callback` 应原样回 `echostr`；构造 POST（微信 XML）应返回被动回复 XML；带 `X-API-Key` 调 `/api/chat` 应返回 JSON。
7. **保活（systemd 优先）**：先确认容器里 systemd 在跑：`ps -p 1 -o comm=` 输出 `systemd`。
   - **冷启动等待**：200 城切块 + 分词冷启动约 12–30 秒（Altare 规格）；重启后先等 `/health` 返回 `kb_chunks > 3000`（200 城约 3700+）再切公众号回调/对外验收，避免冷启动窗口内请求吃空知识库走兜底。
   - **是 systemd**：把代码放 `/opt/travel_api`（其他路径用 `APP_DIR=` 覆盖），执行 `sudo APP_DIR=/opt/travel_api bash deploy/install-systemd.sh`。它会装上：
     - `travel-api.service`：`python app.py`（waitress 单进程多线程），崩溃 3 秒后自动拉起，开机自启；
     - `altr-tunnel.service`：隧道守护（见第 8 步），崩溃自动拉起；
     - `healthcheck.timer` + `healthcheck.service`：每 2 分钟跑 `deploy/healthcheck.sh` 巡检本机 `/health` 和（配了 `TUNNEL_URL` 时）公网 `/health`，异常自动 `systemctl restart` 对应服务，日志在 `/opt/travel_api/logs/healthcheck.log`。
     常用命令：`systemctl status travel-api altr-tunnel healthcheck.timer`、`journalctl -u travel-api -f`。
   - **不是 systemd（沙箱容器常见）**：改用 `APP_DIR=/opt/travel_api bash deploy/start-tmux.sh` 拉起 `travel-api` 和 `altr-tunnel` 两个 tmux 会话（脚本可重复执行，不重复启动）；`crontab -e` 加 `*/2 * * * * /opt/travel_api/deploy/healthcheck.sh`（脚本会自动退回 nohup/pkill 方式重启）。注意容器重启后 tmux 会话没了，仍需人工跑一次 `start-tmux.sh`（或平台支持开机自启时把该命令配进去）。
8. **隧道**：`altr tunnel 8080`（Altare 原生隧道，稳定 https 地址）；回调地址 = `https://<隧道域名>/wechat/callback`。微信服务器配置只接受 80/443 端口，隧道的 https 标准地址可直接用。
   - 断线重连由 `deploy/tunnel-supervisor.sh` 负责：`altr tunnel` 退出后自动重连（退避 2s→30s，稳定运行 60s 后重置），日志写 `logs/tunnel.log`，解析到的 URL 写 `logs/tunnel_url.txt`。
   - 把隧道域名填进 `.env` 的 `TUNNEL_URL=https://<隧道域名>`，`healthcheck.sh` 才能探测公网入口并在失效时重启 `altr-tunnel`。
   - 注意：**URL 变了（如降级 Cloudflare Quick Tunnel）脚本只能在日志里告警，仍需人工去公众号后台改服务器配置并重新启用**。先确认 `altr` 已在该容器内登录（重连脚本不负责登录）。
9. **公众号接入**：公众号后台「设置与开发 → 基本配置 → 服务器配置」：URL 填 `https://<隧道域名>/wechat/callback`，Token 与 `WECHAT_TOKEN` 一致，EncodingAESKey 与 `WECHAT_AES_KEY` 一致（或选明文模式），消息加解密方式选安全模式/明文模式（与 env 对应），点提交（微信会发 GET 验签）→ 启用。真机在公众号对话框发「桂林有什么好玩的」→ 5 秒内收到回复；再测「桂林两天怎么玩」「那吃的呢」验证行程精简与多轮上下文。M2 小程序（`aiChat` 云函数）后置，不影响本步验收。
10. **验收**：公众号真机跑 `questions_guilin.json` 36 问（含 6 个直答问）：P95 回复 < 5s、答不完时收到兜底话术不空白、事实错误 0、敏感话术拦截、行程回复 ≤ 150 字；直答 6 问要点命中（象鼻山免费/预约、芦笛岩 ¥90/季节时间、漓江游船 ¥215/¥360、遇龙河竹筏 ¥180/320、龙脊 ¥80、桂林到阳朔大巴/高铁）；72 小时稳定观察（健康检查日志）。另抽查：`/api/chat` 无 `X-API-Key` 回 401、同一 openid 一分钟内第 11 次请求回「问得有点快，稍等一下再试」（intent=chat）；公众号同一问题连发不被限流误伤；多语言抽查（英/日/韩各问一句，回复语言与提问一致、限流/兜底话术也是对应语言）。

## 回滚

- 代码回滚：git 切回上一提交 + 重启 tmux 会话。
- 公众号回滚：公众号后台「服务器配置」停用本服务，重新启用旧的 frp + `wechat_public_bot.py`（旧代码保留不删）。
- 隧道失效：重跑 `altr tunnel 8080`；若域名变了，去公众号后台改「服务器配置」的 URL 并重新提交启用（提交时会 GET 验签，不通会直接报错，先查隧道再查 `WECHAT_TOKEN`）。M2 云函数 env 也同步。
- 容器被回收：新容器重跑本手册 2–9 步（代码与知识库在 GitHub，约 30–40 分钟恢复；首次需重新下载嵌入模型，可用 `HF_ENDPOINT` 镜像）；隧道域名不变则公众号后台无需改动，变了按上一条处理。
- 检索异常：先看启动日志里索引构建是否成功、`/health` 的 `kb_chunks` 是否为 0；若模型下载失败，配置镜像后重启。
- 公众号回复变慢/大量兜底：先查 DeepSeek 余额与延迟日志；公众号链路预算固定 4.2s，超时兜底属预期行为，不要靠调大预算解决（超 5s 微信直接断连）。

## 安全

- 微信回调：`GET/POST /wechat/callback` 强制验签（签名错误 403）；部署时优先设 `WECHAT_AES_KEY` 走安全模式；`WECHAT_TOKEN`、`WECHAT_APPID`、`WECHAT_AES_KEY` 与 DeepSeek key 一样只进 `.env`，不进聊天与仓库。
- 鉴权与限流已在 M1 实现（M1-FIX 起 env 名统一为 `TRAVEL_API_KEY`，仍兼容旧名 `API_KEY`）：非空时 `/api/chat` 校验请求头 `X-API-Key`（错/缺回 401）；限流按 openid 每分钟 `RATE_LIMIT_PER_MIN`（默认 10）次，超限回固定提示（`intent=chat`，不落库）。公众号链路靠微信验签，不校验 `TRAVEL_API_KEY`。**部署时仍必须设置 `TRAVEL_API_KEY`**（隧道公开可达，`/api/chat` 防刷），M2 云函数与后端各存一份相同密钥；修改密钥需两端同步重启。
- 日志不记录 key；`.env` 不入仓（`.gitignore` 已覆盖时确认）；`/health` 泄露面仅限状态与 `kb_chunks` 数量。
