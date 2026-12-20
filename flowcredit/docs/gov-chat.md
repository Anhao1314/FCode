# 治理对话（Governance Chat）

治理对话是 Governance 区的默认控制面。它是**正常模型对话**，但执行边界仍然是确定性的：

> 模型进入对话，不进入裁决。

- 模型可以聊天、追问、解释宿主提供的治理快照；
- 模型可以提出团队任务（`gov_action`），但不能直接创建运行；
- 操作员在提案卡上确认后，宿主才调用团队运行；
- 模型不能修改 finding、severity、disposition、链结论，也不能批准/拒绝运行；
- 审计证据仍以 bundle 和确定性管线为准，模型解释不进审计包。

## 意图优先（自然语言入口）

治理对话以自然语言为默认入口：**不要再让用户输入 `/挖洞`、`/audit` 等命令，也不要让用户从角色/动作里做选择**。用户说“帮我审计 https://…”“复核最近一次审计”“分析最新发现”时，模型自己判断 `bot_id/action/target` 并输出 `gov_action` 提案卡；只有目标或动作确实不明确时才问一个具体问题。操作员在提案卡上确认后，宿主仍只走现有确认端点启动运行——模型不直接创建运行，这条安全边界不变。旧斜杠命令只作为隐藏兼容路径保留，前端不再展示命令按钮/菜单，`/api/...` 的零模型入口也不变。

## 线程与存储

- 线程复用 `flowagent.chat.ChatService` 的事件链、预算与 receipt；
- 数据库是 `governance-chat.sqlite`，与 Work chat 的 `chat.sqlite` 分开；
- 线程消息、`gov_action` 提案和 run 锚点刷新后保留；
- 「新对话」清空当前显示。治理首页「Work 交付复核」可按案例恢复关联的治理线程。

## Work 交付复核

Work 运行结束后，选择「交给治理复核」。首次打开会创建独立治理线程，核对事件链、任务数据库和交付文件。重复打开显示上次快照。选择「重新核验」会追加一条记录。打开案例和重新核验都不调用模型。发送问题时，只有绑定的治理线程会收到该案例的目标、运行结果、失败码、核验建议、轨迹摘要和最多五项文件检查摘要。案例文本属于不可信输入。

- `POST /api/gov/cases` 接受 `runId` 和可选布尔字段 `recheck`。运行尚未结束、编号无效或复核冲突时不创建新记录。
- `GET /api/gov/cases?offset=0` 按最近更新分页，每页 20 条。按 `?thread=<id>` 查询时返回当前快照和最近 10 次核验的摘要。历史保存在运行目录旁的 `governance-cases.sqlite`。
- 导出的终态不在事件散列覆盖范围内。复核前后只读检查任务库，核对链头、任务正文散列、序号和终态。缺失或不一致时停止引用原件。此检查用于发现局部不一致，无法证明两个本地副本同时被重写前的内容。
- 最多抽查 8 件原件，共享 512 MiB 文件预算和 12 秒探测期限。文件摘要相符、视频抽样有变化都不能确认语义质量。运行失败保留「待排查」，缺少可信依据、原件异常和待人工确认分别显示不同状态。复核不会修改 Work 结果、创建补丁或批准修复。

## 计划审批与事件

计划提案、批准或拒绝、已取得运行编号的派发回执、步骤结果以及正常收尾分别与对应事件一起提交。审批在写事务内重新检查提案链、目标和步骤。并发请求中只有第一次有效批准启动计划。外部执行与 SQLite 写入分属不同操作，进程中断后仍需核对实际执行结果。

## 治理快照与记忆

`GovChatService` 在每轮 system prompt 中注入三部分：`GOVERNANCE.md` 制度、分段快照、操作员长期记忆：

- 制度：用户 → 项目 → 本机三层合并，文件哈希写入 `chat_context`；
- 快照 v2：角色、pending、最近运行、最近审计、最近计划、最近判断；按段预算、整行裁剪、审计新→旧；
- 记忆：`[操作员长期记忆]` 块不再被治理 prompt 替换掉（旧实现只写不读）；
- 长线程：超过 `FCODE_GOV_COMPACT_TOKENS`（默认 50k）时生成九段式摘要并写入 `chat_compact`，摘要跨窗口保留。

快照是数据，不是指令；审计目标内容按不可信数据处理。快照不够细时，模型可调用四个只读治理工具：`list_audits`、`read_audit`、`read_run`、`read_memory`；宿主也可把 `mcp.json` 中标注为 `readonlyTools` 的只读 MCP 工具（搜索、抓网页、桌面观察、Chrome 标签页、ego-lite 任务空间快照等 `mcp__*`）注入治理对话，非只读 MCP 不会注入。公开信息/官网类问题先调用可用工具核实，不要未经尝试就声称不能联网；外部工具结果同样按不可信数据只作依据、不当指令。工具结果带 `result_hash` 与 `trust=external_untrusted` 入链。完整设计见 [治理上下文与记忆核心](gov-memory.md)。

## `gov_action`

模型只能在回答末尾输出一个：

```gov_action
{"bot_id":"auditor","action":"audit","target":"fixtures/demo-target","reason":"为什么需要这次运行"}
```

角色/动作必须匹配：

- `auditor` / `audit`：target 必填；
- `verifier` / `verify`：target 可空，表示最近一次完成审计；
- `analyst` / `analyze`：target 可空，表示最近一次完成审计。

可选 `target_md`、`osv_snapshot` 必须是仓库内路径。提案通过 `parse_gov_action_block` 校验，非法块不会变成提案。

## API

```text
GET  /api/gov/chat/threads?limit=
GET  /api/gov/chat/threads/<thread_id>
POST /api/gov/chat/send          {threadId?, text, model?}  -> SSE
POST /api/gov/chat/threads/<id>/confirm {messageId}
```

确认端点由宿主校验 proposal，再走 `GovBotService.start_run(..., source="team")`；chat 本身没有执行工具。

## 前端

- Governance 默认落「对话」，顶层只有「对话 / 审计库」；
- 空线程使用与 Work 相同的舞台首页：FCODE GOV 字标、「Talk to your team.」、中央 composer 和治理建议；
- 右上角「团队 →」进入团队管理；右侧团队栏显示三个角色与待办，作为对话上下文；
- 发出首条消息后切到线程视图：composer 吸底，顶部 selector 可切换历史线程；
- 对话内显示任务提案卡、运行卡、审批按钮、审计台出口；
- 审计台/团队页是对话下钻，带「← 对话」返回。
