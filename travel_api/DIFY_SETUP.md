# Dify 云端工作流配置（travel_api + Dify 云）

travel_api 负责：公众号验签/XML 被动回复、5 秒预算、敏感拦截、travel_facts 直答、上下文、去重、限流、落库。
Dify 云端负责：知识库检索 + DeepSeek 生成（LLM 节点挂 DeepSeek）。

## 1. 在 Dify 云创建应用

1. 登录 Dify 云（`https://cloud.dify.ai`），确认模型供应商里已配置 **DeepSeek**（填入 DeepSeek API Key，模型 `deepseek-chat`）。
2. 创建应用 → **工作流（Workflow）**，命名如「万里须行-桂林旅游问答」。

## 2. 知识库

1. 新建知识库「旅行攻略（200 城）」，上传 `travel_api/knowledge/` 下全部 `*.md`（200 份：站点 82 城 + 扩展 118 城），
   或上传站点工程导出的整包 `exports/travel_kb_bundle.md`（约 2 MB，脚本 `scripts/export_travel_kb.py --bundle` 生成）。
2. 分段设置：
   - 分段模式：通用
   - **分段标识符：`\n### `**（换行 + 三个井号 + 空格）——每个 `### 城市 · 小节` 自成一段（标题带城市名，多城不串）
   - 最大分段长度：500；分段重叠：50
3. 检索设置（挂在下面的知识检索节点里改也行）：检索方式用「混合检索」或「向量检索」，TopK = 4，Score 阈值 0.4–0.5（按实测调），**不开启重排**（压时延）。

## 3. 工作流节点

节点顺序：**开始 → 知识检索 → LLM → 结束**（就这几个，别加多余节点，公众号链路只有 5 秒）。

### 开始节点
添加两个输入变量：

| 变量名 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `query` | 文本 | 是 | 用户原问题，只用于知识检索 |
| `instruction` | 文本 | 否 | travel_api 传来的补充要求（字数限制、意图、行程天数、历史摘要） |

### 知识检索节点
- 查询变量：`{{#start.query#}}`
- 关联上面的「桂林旅游」知识库，TopK 4。

### LLM 节点
- 模型：DeepSeek `deepseek-chat`；温度 0.3；最大回复长度 500 tokens。
- SYSTEM 提示词（写死约束，可按需润色）：

```
你是「万里须行旅游助手」，专注中国 200 城旅游问答，只基于给定的参考资料回答用户问题。
要求：
1. 只使用参考资料中的信息，资料里没有就回答「这个我还不太清楚」，不要编造；
2. 涉及票价、开放时间、班次时，必须注明「以官方为准」；参考资料中的价格多为估算，用「约/参考」表述，不要写成确定票价；
3. 不编造景点、班次和价格；
4. 订票、支付类问题，引导用户通过官方渠道办理；
5. 严格遵循用户消息里「补充要求」中的字数、格式、行程天数等要求；
6. 支持中文、English、日本語、한국어：必须用与用户问题相同的语言回答（补充要求里的「回复语言」已由 travel_api 指定）；
7. 补充要求里说明是续问时，接着上一轮回答继续补充，不要重复已说内容。
```

- USER 提示词：

```
参考资料：
{{#knowledge_retrieval.result#}}

用户问题：{{#start.query#}}

补充要求：
{{#start.instruction#}}
```

（`knowledge_retrieval` 是知识检索节点的变量名，在 Dify 编辑器里从变量下拉列表选，不要手抄错。）

### 结束节点
- 输出变量名必须是 **`answer`**（文本），值引用 LLM 节点的文本输出。
- travel_api 按 `data.outputs.answer` 取回复；没有 `answer` 会回兜底话术。

## 4. 发布并拿 Key

1. 右上角「发布」。
2. 左侧「访问 API」→ 创建 API 密钥（`app-` 开头）。
3. 填进部署机 `travel_api/.env`：

```bash
GENERATION_MODE=dify
DIFY_API_KEY=app-你的新密钥
DIFY_WORKFLOW_URL=https://api.dify.ai/v1/workflows/run
```

## 5. 验证

```bash
curl -s -X POST "$DIFY_WORKFLOW_URL" \
  -H "Authorization: Bearer $DIFY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"inputs":{"query":"桂林米粉哪家好吃","instruction":"不超过120字"},"response_mode":"blocking","user":"test"}'
```

应返回 `data.status == "succeeded"` 且 `data.outputs.answer` 非空。

再在部署机跑：

```bash
python run_questions.py     # 用真实 Dify 跑 30 问，输出 answers_guilin.json
```

## 6. 多语言（中英日韩）

- travel_api 会自动识别问题语言（中文 / English / 日本語 / 한국어），固定话术按语言返回，并在 `instruction` 里写明「回复语言：xxx」。
- 外语问题的 `query` 会附带一行 `（检索关键词：中文词）` 作为跨语言检索提示；模型看到的仍是用户原话，按训练好的「同语言回复」要求输出。
- 知识库的嵌入模型建议选**多语言**模型（如 `text-embedding-3-small`、`bge-m3` 等），否则英文/日文/韩文问题在 Dify 侧的语义召回会偏弱。
- 实测抽查：`What to eat in Guilin?`、`桂林でおすすめの観光地は？`、`구이린 관광 명소 추천해줘` 应分别用英/日/韩文回答。

## 7. 5 秒预算注意事项

- 公众号链路总预算 `WECHAT_SYNC_TIMEOUT`（默认 4.2s）从收到微信 POST 起算，Dify 请求超时取剩余预算；超时直接回兜底话术 XML（不会空白）。
- 工作流越精简越快：只保留「知识检索 + LLM」两个节点，TopK 4、不重排、限制回复字数；真机先测 P95。
- Dify 云套餐有消息额度限制：30 问验收 + 调参会消耗额度，上线前确认额度够用；额度耗尽/云端故障时可把 `GENERATION_MODE` 切回 `local`（本地 RAG + DeepSeek）应急。
- `knowledge/guilin.md` 是知识库源文件：以后改内容，更新这个文件后要同步重新上传到 Dify 知识库。
