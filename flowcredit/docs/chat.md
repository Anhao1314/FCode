# Chat：可流式回答的对话面

FCode 现在有两种模型交互，边界是刻意画清的：

| | 对话（Chat） | 委托运行（Delegation） |
| --- | --- | --- |
| 模型输出 | 可读文本 + 工具调用（只读/审批） | 一个受门控的工具动作/计划 |
| 是否执行工具 | 只读直接执行；写/网络逐次审批 | 执行，逐次过门控、预算、审批 |
| 结果 | 回答、追问、重生成、编辑 | 文件/报告 + 独立重算 |
| 审计 | 每次调用扣预算、进事件链、签收据 | 完整 trace + 哈希链 + 收据 |
| 入口 | 侧栏「新对话」、首页输入框 | 侧栏「委托运行」、首页模板 chips |

对话可以直接调用只读工具；写文件/运行命令/抓取网页要逐次审批，走的仍是运行同一道
`Permissions.gate`。宿主 `mcp.json` 中经审阅的工具也会以 `mcp__` 前缀注入对话
（如 `websearch`、`chrome`、`ego` TaskSpace）：`readonlyTools` 标注的只读 MCP 工具
直接执行，其余按 consequential 逐次审批且不记忆；治理区对话只注入只读 MCP
（联网/观察/页面快照）工具，不挂工作区工具。完整多步任务用消息上的
「转为委托」交接给受治理的运行，从那一刻起它是一次普通 run（预算、审批、哈希链、独立验证）。

## 能力

- **流式回答**：SSE 逐段渲染，Markdown（标题/列表/引用/代码围栏/行内代码/链接）。
- **追问**：同一线程保留活跃分支，模型看到完整历史（受 `CHAT_HISTORY_MESSAGES` 限制）。
- **重新生成**：追加 `chat_regenerate` 事件，旧回答被 supersede，事件链不删。
- **编辑上一条**：追加 `chat_edit` 事件，编辑点之后的旧分支全部 supersede。
- **文本附件**：最多 3 个、每个 ≤64 KiB、总计 ≤128 KiB；内容折进用户消息，事件链保留原文。
- **`+` 添加内容**：上传文本文件，或引用工作区文件（只读、相对路径；拒绝越界、凭据类文件和二进制）。工作区引用走同一沙箱，不绕过 `Permissions`。
- **停止生成**：中断 fetch，服务端把已生成的部分记成 `chat_cancelled`，UI 显示“已停止生成”。
- **线程持久化**：线程与消息在 `chat.sqlite` 的 `task`/`event` 表里，重启后可从侧栏继续；失败回合（`chat_error`）重放时同样保留已产生的工具卡片与写入记录。
- **审批与长写入的一致事实**：写文件/编辑审批卡与实际执行分别共用 `WorkspaceSandbox.effective_write_content` / `effective_edit`，所以 `append=true` 展示的是追加后的完整差异，超限或锚点错误会显示为预览失败（`preview_error`）而不会生成可执行差异；每个预览绑定目标路径、存在标记、生效前摘要/文件标识与写入后内容摘要（`precondition` + `content_sha256`）。预览未能建立有效前置状态时，本次批准不生效（`TOOL_PREVIEW_UNAVAILABLE`），必须重新提案并生成新预览；审批期间目标文件被修改、删除或重建，执行前会以 `TOOL_PRECONDITION_CHANGED` 拒绝并保持文件不变。记忆（“允许并不再询问”）只在前置校验通过且执行成功后生效，失败或漂移不会留下授权。写入结果在 2000/4000/16000 字符上限下按最终序列化长度严格保证合法 JSON，保留 `path`/`bytes`/`changed`/`sha256_after`/`commit` 等身份事实，只缩短或省略非身份字段，因此长文件的审批差异、写入回执与重放不会消失。
- **分页与归档**：侧栏按 `updated_at` 分页加载；删除是 tombstone（`chat_thread_meta.archived`），
  事件链、收据和直接按 id 读取都不受影响。

## 治理

对话的工具调用走与运行同一道 `Permissions.gate`：只读直接执行，写/网络/非只读 MCP
逐次审批；verifier 不参与对话。**模型调用本身也仍然受治理**：

- 发送前用 `Budget.charge_call` 预留 tokens/cost；预算耗尽返回 `BUDGET_EXCEEDED`，不重试。
- 每次回答写一个 `chat_assistant` 事件，进入与运行相同的 SHA-256 事件链。
- 每次成功回答签一条 HMAC 收据；`external_billing` 仍是 `not-verified`。
- 事件链只追加；编辑/重生成通过 supersede 事件表达，不改写历史。

## 服务端

- `flowagent/chat.py`：`ChatService`——线程、预算、事件投影与取消。
- `flowagent/chat_config.py`：设置 > 环境 > 默认的 provider 解析、价格校验、本地配置文件。
- `flowagent/chat_provider.py`：mock 与 OpenAI 兼容流式客户端（SSE 分帧、错误分类）。
- `POST /api/chat/send`：`{threadId?, text, attachments?, model}` → SSE。
- `POST /api/chat/threads/{id}/edit`：`{messageId, text, attachments?, model}` → SSE。
- `POST /api/chat/threads/{id}/regenerate`：`{messageId, model?}` → SSE。
- `GET /api/chat/threads?limit=50&offset=0`：线程分页，返回 `threads` / `total`。
- `GET /api/chat/threads/{id}`：完整线程（直接审计仍可用）。
- `DELETE /api/chat/threads/{id}`：**归档**而不是删除事件。侧栏隐藏，事件链与收据保留；
  需要彻底清理时由操作者直接处理本地数据库。

流式事件：`start` / `wait` / `reasoning` / `delta` / `done` / `error`。客户端断开时
`_stream_chat` 关闭生成器，服务端在 `finally` 里落 `chat_cancelled`。
本地服务默认只绑定回环地址；监听非回环地址时必须同时给出 `--token`，否则拒绝启动。

Provider：

| key | 配置 | 价格 |
| --- | --- | --- |
| `mock` | 无 | 0 |
| `kimi` | `KIMI_API_KEY`、`KIMI_MODEL`、`KIMI_BASE_URL` | `KIMI_INPUT_PRICE_MICROUSD_PER_MTOK` / `KIMI_OUTPUT_PRICE_MICROUSD_PER_MTOK`（必填） |
| `deepseek` | `DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`、`DEEPSEEK_BASE_URL` | `DEEPSEEK_INPUT_PRICE_MICROUSD_PER_MTOK` / `DEEPSEEK_OUTPUT_PRICE_MICROUSD_PER_MTOK`（必填） |
| `local` | `FCODE_LOCAL_ENDPOINT`、`FCODE_LOCAL_MODEL` | 0 |

OpenAI 兼容 SSE；Kimi 使用 `max_completion_tokens`，不发送 `temperature`（K2/K3 只接受 1）；
`KIMI_MIN_CALL_INTERVAL_SECONDS` 生效，等待时会向客户端发 `wait` 事件。

## 模型配置（设置页）

设置 → 模型与工具 直接配置对话模型，布局按 ZCode 的模型供应商页组织：

- **分栏布局**：顶部是全局默认模型；工具栏提供「刷新」「添加供应商」；下方圆角分栏面板左侧按「内置供应商 / 自定义供应商 / 工具模型」分组列出供应商（首字母标记、状态点与可用模型摘要），右侧是选中供应商的详情，按「连接 / 计费与审计 / 模型能力 / 高级请求选项」分组；初始选中全局默认所属供应商（离线 mock 除外）；
- **默认对话模型**：mock / Kimi / DeepSeek / 本地，只对未手动选择过的会话生效；
- **Kimi / DeepSeek 详情**：API Key、模型名、输入/输出价（µUSD/MTok）、价格日期与来源、最小调用间隔、最大补全 tokens；
- **本地模型详情**：显示名称、OpenAI 兼容端点、模型名、可选 Key、思考强度与请求形状；
- **添加供应商**（工具栏「添加供应商」打开添加面板，取消返回原详情；添加成功后自动选中新供应商，`kind` 二选一，卡片头部有 `模型来源` 徽章）：
  - **API 厂商**（`kind=api`）：第三方 OpenAI 兼容端点（OpenAI / Moonshot / DeepSeek / OpenRouter 预设或自填）；Key、Base URL、模型必填，价格与价格日期必填（正整数）；
  - **本地模型**（`kind=local`）：Ollama / LM Studio / vLLM 等本机 OpenAI 兼容服务；Key 可留空，价格自动记 `0 / 0 / not-applicable / local-not-billed`，不需要填价格；
  - 两种来源都按同一份 `chat-config.json` 保存，Chat 与 Work 委托、治理、定时任务共用；详情里的「测试连接」先保存当前卡片值再发一条极小补全验证连接，结果内联显示在操作行（正在测试 / 连接成功 / 连接失败：原因），同时保留 toast；
  - **模型能力**（自定义与本地供应商）：上下文窗口 `max_context_tokens`、最大输出 `max_output_tokens`、工具调用 `supports_tools`、并行工具 `supports_parallel_tools`、推理内容 `supports_reasoning` 与 `reasoning_field`、流式输出 `stream`、思考强度 `supports_effort`；高级请求选项（补全字段 `max_tokens` / `max_completion_tokens`、温度模式、严格 JSON）折叠在卡片内，保存后同时作用于对话与委托运行。

规则：

- 配置保存在用户配置目录的 `chat-config.json`（macOS: `~/Library/Application Support/FixAccept/`，
  可用 `FCODE_CONFIG_DIR` 覆盖；目录名是历史兼容标识，产品品牌为 FCode；**不在 viewer 静态根下**），权限 0600，
  **不进仓库、不进事件链、不出现在任何 API 响应里**（GET 只返回
  `api_key_set` 与 `sk-…后四位`）；
- **桌面与 CLI 共用同一个用户配置**：普通桌面启动不再把 `FCODE_CONFIG_DIR` 指向旧的
  `Application Support/FCode/config`；启动迁移会从 `FCode/chat-config.json`、
  `FCode/config/chat-config.json` 等旧位置**只补缺失的 provider/字段**，不覆盖已有显式值。
  此前桌面只读到仅含 Kimi 的旧文件、而 DeepSeek 块留在上一层 FCode 配置里，导致对话框没有
  DeepSeek 可选；迁移合并后 DeepSeek/思考强度在桌面与 CLI 一致可用。设置页未配置任何云端模型时，
  Work 模型菜单会明确提示哪些模型未配置及入口（不再静默隐藏）。
- 优先级：**设置页 > 环境变量 > 默认**；留空保存 = 清除该项回落到环境变量，
  「清除密钥」按钮只清 Key；
- 价格必填且必须为正整数（fail-closed 计费不放松）；Kimi 用
  `max_completion_tokens`、不发 `temperature`；自定义 `local` 来源与内置 `local`
  是诚实的零计费（`price_source=local-not-billed`），自定义 `api` 来源仍需显式价格与日期；
- **写接口只接受 `application/json`，并拒绝跨站 `Origin`/`Sec-Fetch-Site`**；
  静态服务器对 `chat-config.json` 与 `.sqlite` 一律 404；
- Kimi/DeepSeek 的 `base_url` 不允许从设置/API 覆盖（只认环境变量或内置域名），
  避免一次配置写入把已保存的 key 引到别处；本地模型的端点仍可编辑；
- 设置页的 provider 配置同时用于对话与委托运行（`/api/models` 与 `/api/chat/models` 共用
  `provider_catalog`）；显式环境变量优先于设置页，空白环境变量不抹掉设置页。
- **对话模型卡**：按 Kimi Code 的卡片语言呈现模型主副标题、当前勾选和底部
  “思考强度”；强度只在模型目录声明 `supportsEffort` 时启用（标准/进阶/极致，
  对应 low/medium/high），并随 `/api/chat/send`、edit、regenerate 发送
  `effort`；不支持强度的模型显示“该模型不支持”。设置入口保留在卡片底部。

API：`GET/POST /api/settings/chat-config`、`GET /api/chat/models`。

## 执行卡（chat v2 · P1）

执行提案的 `mode` 支持 `script`（写脚本并运行）、`open`（模型按目标自主规划步骤，推荐生成/分析/创作类任务）和 `research`（抓取指定来源）。`goal` 必须保留用户原话要求的最终交付物、格式和关键约束；确认后任务绑定里的 `goalContract` 以对话最后一条用户消息为准，操作者在卡片里显式改写目标时以改写后的 `userGoal` 为准（详见 [goal-delivery.md](goal-delivery.md)）。

对话可以调用**只读工具**（ls_workspace/read_file，多轮、受权限门与 read 预算约束）；写操作仍不直接执行，模型可以在回答里**提出**一次执行。它写在回答末尾的一个
围栏块里：

```fcode_action
{"goal": "查周三上海到杭州的高铁", "mode": "research", "sources": ["https://…"], "reason": "需要实时车次"}
```

- **解析是 fail-closed 的**（`flowagent.chat.parse_action_block`）：JSON 不合法、目标不在
  5–600 字、mode 不是 `script`/`research`、块超过 2 KB，都只当作普通文本——回答原样展示，
  绝不猜测修补。多个块时取**最后一个读得通的**：模型解释格式时引用的示例，不能顶掉它真正
  做出的提案；反过来，一处坏块也不能作废前面已经成立的提案。有提案时所有块都从气泡里去掉。
- **卡片**（`viewer/core/run-card.js`，纯函数、Node 测试覆盖）在回答下方渲染目标 / 方式 /
  来源 / 审批档位，并说明「确认后才会创建运行」。用户可以改目标、切方式（切到脚本时来源
  框消失）、改来源；输入不触发重绘，光标不会跳。`取消` 只是把它收成一行「已忽略这个提案」，
  可以「重新考虑」——提案是消息本身的事实，不因界面收起而消失。
- **确认**走 `POST /api/chat/threads/{id}/confirm`：校验 `messageId` → 用
  `chat.merge_action` 复核用户的编辑（与模型自己的块同一套规则）→ 与「转为委托」同一条
  创建路径（模板、spec 校验、审批档位都不另开分支）→ 建 run → `chat.link_run` 在消息上
  落一个 `chat_run_started` 锚点。**一个提案只对应一次运行**：第二次确认返回 409 和已经
  存在的 run id，不静默改写锚点。锚点记录的是**用户批准的目标与方式**，不是模型的初稿。
- **携带上下文**：确认时把线程尾部最多 24 条、每条 600 字的对话放进 `spec.origin_thread`
  （与「转为委托」同一条 `threadOrigin()`，越近越相关）。所以「周三 / 当天 / 到了之后」
  在运行里仍然可解析。
- **进度是镜像，不是推断**：卡片的运行态订阅运行自己的 SSE（与 Work 视图同一份签名轨迹），
  显示最近三轮「轮次 · 工具 · 一句话结论 · 判定」，审批门直接就是允许 / 拒绝，结束后列出
  产物与「链已校验」。还没执行的轮次显示「等待」，不会假装完成；上报中的决定只锁住它对应
  的那道门，服务器换下一道门时按钮立刻恢复。`在 Work 中打开` 会**先切到工作模式**再打开
  这次运行的证据视图。

没有真实模型时，`FCODE_CHAT_MOCK_ACTION`（JSON）让离线 mock 追加一个脚本化的提案块，
仅 mock 读取，真实 provider 永远不看它；`tests/test_chat_action.py` 用它覆盖解析、锚点、
确认端点与编辑合并。

## 结构化组件（`fcode-ui` v1）

真实模型的 system prompt（`chat.py::CHAT_SYSTEM_PROMPT`）声明了一个只读、类型化的
围栏协议；渲染器在 `viewer/core/dynamic-components.js`，两侧字段集合一致：

```fcode-ui
{"version": 1, "type": "table", "title": "…", "columns": ["…"], "rows": [["…", 1]]}
```

- 只有四种类型：`table`（columns 1–6、rows ≤30）、`bar`（items ≤20、可选 unit）、
  `progress`（0 ≤ value ≤ max、可选 unit）、`evidence`（reference ≤180、summary ≤600）；
  `version` 必须为 1，未知类型或多余字段整块拒绝。
- 渲染是**固定模板 + 全部转义**：不接受 HTML/JS、图片/远程资源、工具调用、审批控件；
  标题固定标注「模型生成 · 未核验」，`evidence` 额外标注「待核验引用 · 不代表证据链或
  验收通过」。它不能冒充 Runtime 状态。
- 协议无效、超过 16 KB 或围栏未闭合时降级为惰性文本预览；普通代码块超过 64 KiB
  时只渲染前 64 KiB（含未闭合块），降级路径同样转义，不执行任何标记。
- 历史消息重放走同一条 `renderAssistantMarkdown`，组件不是一次性前端状态；刷新后仍
  从消息原文重新校验渲染。

## 长期记忆

- `/remember` 是操作员明示写入；操作员消息里的明确偏好/约定（“以后都…”
  “本项目统一…”）会被保守提炼为 `auto` 记忆；
- 每轮按当前用户消息做词法 BM25 召回，只把相关条目注入 system；没有相关
  命中时回落到最近条目；
- `auto` 只读操作员消息，模型输出、工具结果、网页内容永不进入长期记忆；
- 设置页「记忆与产物」可见来源（自动提炼 / 操作员明示）并可逐条删除。

## 边界（诚实）

- **写操作在对话里只能逐调用审批执行**；完整多步任务仍建议用「转为委托」，从那一刻起它是一次普通的受治理运行
  （门控、预算、审批、哈希链、独立验证一样不少）。
- **附件只收纯文本**（代码、Markdown、JSON、CSV 等）。图片/PDF/Office 不在 v1；IAB 的文件选择器本身也不支持上传。
- **每线程预算**默认 60 次调用 / 300,000 µUSD / 200,000 tokens；可用 `FCODE_CHAT_MAX_*` 调整。
- **保留策略**：`FCODE_CHAT_RETENTION_DAYS`（默认 0 = 关闭）在服务启动时把超过 N 天
  未更新的线程归档；事件链与收据保留，不做硬删除。
- **没有图片理解、没有并行工具调用**；长期记忆是操作员偏好的词法召回，
  不是 L3 案例库的语义检索。
- **pacing 是进程级、按端点计的**（provider + base URL）；对话与委托运行共享同一张
  预约表，同一个 Kimi 组织 RPM 不会被两条调用路径同时打满。对话首调立即开跑，
  委托运行首调保守等一个间隔。
- 对话回答不可“独立重算”；它的可信性来自模型调用收据与事件链，不来自 verifier。界面不把回答标成“已验证”。

## 验收

```sh
cd flowcredit
python3 viewer/server.py --repo . --port 8643
open 'http://127.0.0.1:8643/?desktop=1'
python3 -m unittest tests.test_chat tests.test_chat_action tests.test_chat_work_bridge
node --test viewer/tests/*.test.js
```

聊天里的 Markdown 渲染、SSE 分帧和单条消息渲染是不依赖 DOM 的纯函数，放在
`viewer/core/chat-format.js` 与 `viewer/core/chat-view.js`；`viewer/tests/` 用
Node 内置 test runner 覆盖转义、围栏未闭合、行内格式、多行 `data:` 帧与
消息状态，不需要浏览器或测试框架。

Mock 下可以完整验证流式、追问、重新生成、编辑、附件、停止，以及执行卡的提出 → 编辑 →
确认 → 进度 → 审批 → 完成整条链路；真实 Kimi 需要在环境里配置 API key 与价格快照，
然后在模型菜单选择 Kimi。

## 对话工作区

控制台新建的普通对话在状态目录下使用独立的 `chat-workspaces/<thread_id>/workspace`。文件工具、审批预览和带 `threadId` 的附件读取使用同一目录。切换对话后同名文件互不覆盖。旧线程保留原项目绑定。新建首条消息之前的附件选择与 Work 的 @ 引用仍从项目读取。选择附件会将内容显式带入对话。

独立目录只区分本地会话文件。它不代表操作系统用户隔离，也不改变 MCP 服务的作用域。治理对话仍只使用原有的只读工具。
