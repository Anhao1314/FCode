# 受控通用能力：原生工具集与 MCP 桥接

**状态：当前权威（能力边界）** — 通用委托能做什么、不能做什么，以及 MCP 桥的忠实边界；运行时实现见 [architecture.md](architecture.md)。最后核对：2026-10-26。

> 状态：第一阶段（原生受控工具集）与第二阶段（MCP 桥接 v1）均已实现。
> 本文档是设计决策的记录，也是"独立重算的推广"的正式定义。
> 说明：任务书提到的 `docs/mcp-tradeoffs.md` 在仓库中并不存在（全库检索无命中）；
> 其权衡内容已并入本文第二节。

## 0. 主张

FixAccept 不自建浏览器自动化、自进化或终端执行这类重能力。通用能力靠**接入**，
FixAccept 提供的是接入时的治理：门控、预算、收据、unknown 语义、事件链。
本批次的目标是让治理之下的 Agent 达到通用 Agent 的能力基线（读写文件、抓取网页），
同时证明核心主张——**任何外部能力接入时都必须留下收据**。

治理不变量（红线，测试锁定）：

1. 任何新工具走既有 门控 → 预算 → 收据 → unknown 语义 路径；
2. 注册表保持封闭——MCP 工具是"导入注册表"，不是绕过注册表；
3. 模型永远只能提议；效果类授权（read/write/network）写在主机 grant 里，
   任务不声明就保持 Phase 1 的只读承诺；
4. 路径校验与 SSRF 防护在**工具实现内**强制，绝不在前端或提示词里。

## 1. 能力来源分层

```
原生受控工具（第一阶段，参考实现）
        │  同一注册表、同一门控、同一预算、同一收据
MCP 桥接（第二阶段，外部工具正式导入通道）
```

- **原生层**（`src/flowagent/tools/general/`）：`ls_workspace` / `read_file` /
  `write_file` / `fetch_url`。领域无关，注册为 `general-work` 域，与财务域并列共存。
- **MCP 层**（`src/flowagent/tools/mcp/`）：仓库根 `mcp.json`（主机审阅后生效）
  声明的 stdio server，启动时连接、`tools/list` 导入，每个工具以
  `mcp__{server}__{tool}` 命名进注册表，inputSchema 直接作为门控参数校验。

## 2. 关键设计决策

### 2.1 效果类授权：分类权在主机

`Permissions` 原本无条件拒绝 write/network。本批次把它改为：
grant 里的 `allowed_effects`（缺省 `["read"]`）决定本任务可执行的效果类。
财务域 grant 不写这个键 → 行为零变化；通用域 grant 显式写
`["read", "write", "network"]` → 三方一致（注册表 ∩ 任务范围 ∩ 主机 grant）才放行。
grant 里出现未知效果类 → `GRANT_EFFECTS_INVALID`，大声拒绝。

MCP 工具不自声明副作用：**一切导入默认 consequential（过审批）**，
只有主机在 `mcp.json` 按工具标注 `readonly: true` 才归入读取类。
"分类权在主机"与"模型不能自审"同源。

### 2.2 重复读取折叠：省上下文，不省证据

同一次运行里，完整读取一个文件后再次完整读取同一路径：

- handler **仍重新读盘并计算当前 sha256**，内容未变时返回
  `unchanged: true`、当前哈希和 `content: ""`，并给出 `force=true` 的逃生口；
- 内容变了就返回全文并刷新缓存；
- 带 `offset`/`limit` 的分段读取不参与折叠，避免模型把切片误当全文；
- 链上仍记录一次真实的读操作和当前哈希；省略的只是模型上下文里的重复正文。

这是上下文经济，不是证据缓存。它专门处理“计划重述导致同一文件被再读一遍”
这类浪费；需要正文时显式 `force=true`，所以不会出现“没看到内容却假装看过”。

### 2.3 沙箱：路径监狱 + git 版本化 + 哈希收据

- 每个运行的沙箱锚定 `runs/{runId}/workspace/`；路径在
  `WorkspaceSandbox.resolve` 内归一化：绝对路径、`..`、空组件、反斜杠、
  NUL、`.git` 一律 `SANDBOX_PATH_DENIED`；`resolve()` 后做包含检查，
  符号链接逃逸（沙箱内链接指向外部）同样拒绝。
- 沙箱惰性初始化为 git 仓库，**每次有效写入自动 commit**（内联身份，
  不读全局 git 配置）；内容不变的重写不伪造历史（无 commit），但收据
  仍记录前后哈希，无操作可见。
- `write_file` 收据：`sha256_before`（新文件为 null）/ `sha256_after` /
  `commit` / `bytes`。审批界面展示的是**主机在执行前算好的真实 unified diff**
  （`WorkspaceSandbox.diff_preview`），与写入走同一套路径校验。
- 崩溃恢复语义照旧：write 的观察已入链，`rebuild_plan` 重放后 todo 已
  done，恢复后不重写。

### 2.4 fetch_url：解析后钉住（防 DNS 重绑定）

- 输入 url，输出正文文本；上限 1 MiB，超时 30s，至多 3 次重定向
  （每一跳从头重新校验）。
- SSRF：`getaddrinfo` 解析后**逐一**校验所有地址（环回/私网/链路本地/
  唯一本地等非全局地址一律拒绝，放行清单 `FCODE_FETCH_ALLOW_HOSTS`
  或构造参数可显式豁免主机），然后**连接钉死的已校验 IP**；
  HTTPS 用自定义 `HTTPSConnection` 保持 SNI 与证书校验在原域名上。
  DNS 重绑定（校验与连接之间换答案）因此没有可乘之机。
- 收据记录 url、最终域名、状态码、内容 sha256、字节数、时延。
- 诚实标注：结果携带 `content_truth: "not-verified"`——运行时复核的是
  文件状态哈希、预算与链完整性，**网页内容的真实性如实声明不保证**。

### 2.5 unknown 语义的推广

工具层引入"结果未知"：AgentError 携带 `details={"outcome": "unknown"}`
（fetch 超时/断连、MCP 调用超时/进程失联）时，Harness 记
`tool_unknown` 事件并以 `TOOL_OUTCOME_UNKNOWN` 终止任务——读取已计费、
**绝不重发**、不伪装成干净失败。这与模型侧 unknown（不重发、不退费、
凭签名收据对账）同一纪律；工具侧的收据式对账（带外签名结果）刻意
不在本期发明，留待确有需求时立项。

### 2.6 提案参数上限的再定界

`validate_plan` 的参数上限从 1 KiB **再定界**为 96 KiB（不是取消）：
1 KiB 假设了只读工具的标识符级参数，`write_file` 携带的是成文内容。
工具 schema 仍以 `Param.max_length`（write_file 内容 65 536 字符）在
**门控时**拒绝超限提案—— oversized 内容在审批前就被拒绝，不会审批通过
后才发现写不下。字符串/布尔/数值/字符串数组的输入校验同步补齐
（MCP inputSchema 映射需要）。

## 3. 独立重算的推广（收据哲学，不是放弃）

财务域重算**数字**：runtime 从世界复算毛利率并比对。通用任务重算
**可复核的账**：

| 对象 | 复核方式 |
| --- | --- |
| 文件状态 | `general-work` 验证器从磁盘重读文件、重算 sha256，与 write 观察记录的 `sha256_after` 比对；不一致即 `RESULT_VERIFICATION_FAILED` |
| 预算 | 既有 calls/reads/cost/tokens 计量，逐轮入链 |
| 链完整性 | `verify_trace` 哈希链重算 |
| 网页内容真伪 | **不可复核** → 显式 `not-verified`，绝不伪装成已验证 |

"运行时独立验证结果"因此从"能重算数字"推广为"能重算的都重算，
不能重算的如实声明"。这是收据哲学的推广，不是放弃。

## 4. MCP 桥 v1 的边界

做：stdio 传输（本地进程）、`initialize`/`tools/list`/`tools/call`、
JSON-RPC 2.0（stdlib 实现，行分隔）、逐工具导入与拒收、失联降级
（`/api/mcp` 如实报告 per-server 可用性；调用时预检失败为 confirmed
`MCP_SERVER_UNAVAILABLE`，发出后超时/失联为 unknown）。

**2026-12 参数 schema**：嵌套 object、对象数组、`anyOf`/`oneOf`/`allOf`、
本地 `$ref`（`#/$defs/...` / `#/definitions/...`）不再导致整件工具被拒。
导入时把提供方的 `inputSchema` **原样**挂在参数上（`Param.schema`），
网关用同一份文档校验，模型看到的也是同一份——三方不会漂移。校验器是
标准库实现（项目保持零依赖），支持 type/properties/required/
additionalProperties/items/prefixItems/enum/const/union/not/数值与长度
约束/pattern，未知关键字按 JSON Schema 规范忽略。两条运行时规则：
整数值的浮点（`2.0`）归一成整数（证据链不能哈希浮点），非整浮点与超过
64KB 的参数在网关明确拒绝、不发请求。仍拒收的只有无法离线校验的形态：
外部 `$ref`（解析它意味着导入时联网）与顶层 union（没有命名参数可调用）。
工具名归一：`Docs-Search` → `mcp__server__docs_search`，调用时仍用
server 的原名；`readonlyTools` 两种拼写都认。导入的 MCP 工具不只进入 Work：
Chat 对话会挂载全部已审阅工具（只读直接执行，非只读在 consequential 档逐调用
审批且不记忆），治理对话只注入 `readonlyTools` 的只读工具；两处都随异步
连接/`reload_mcp` 动态刷新工具上下文。

### 搜索失败与可选备用来源

当 `websearch.search` 同时返回空的 `results` 和非空的 `partialFailures` 时，
桥接层报告 `MCP_SEARCH_FAILED`。部分引擎成功时，工具返回原始结果和失败明细。
没有错误的空列表只表示本次查询没有命中。

默认不切换来源。可在主机 `mcp.json` 的 `servers.websearch` 中设置
`regionalSearchFallback` 并重新加载，或在启动前设置环境变量。

- `bing-rss`（也可用 `FCODE_BING_RSS_FALLBACK=1`）：继续向固定的
  `https://www.bing.com/search` 发送原始查询，要求 RSS，验证 TLS，不带登录信息，
  不跟随重定向。仅在 `websearch.search` 已注册时生效。
- `duckduckgo-html`：向 DuckDuckGo 发送同一查询，沿用公网地址检查，仅允许
  目标站内 HTTPS 跳转。涉及私有数据时不要启用。配置文件的非空选项优先。

只有 Bing 明确报告区域重定向超限且无结果时才触发。指定引擎、主调用超时
或结果未知时均不切换。备用请求归入同一次 MCP 调用，最多返回 10 条并保留
原始故障。无法提取链接时报告失败。链接内容仍需按原有权限单独读取。

仓库自带 ego-lite 的扁平 MCP 适配器（`scripts/ego_mcp.py` +
`src/flowagent/tools/mcp/ego_server.py`）：`list_spaces` / `snapshot` 只读，
`navigate` / `click` / `fill` 为写；每次调用是一轮 `ego-browser nodejs`，写工具
只作用于 agent-owned TaskSpace；页面读取走文本快照，不依赖会被 FCode 桥丢弃的
`ImageContent`。

不做（v2 及以后）：HTTP 传输、MCP resources/prompts、外部计费工具定价
（配置位 `billing` 已预留，值恒为 `not-configured`）、自进化、多
Agent 编排。

**2026-10 第二批修订**：原"shell/终端工具（单独立项）"已落地为受限
版 `run_command`（白名单 + 参数策略 + 审批 + 收据，见 4b）；原"浏览
器自动化（不自建）"已按分层决策经 MCP 导入 `playwright-mcp`（4b）。
仍未做的：系统级沙箱（容器/seccomp）、自由形态 shell（无白名单的
任意命令行）、HTTP 传输的 MCP。运行目录内的写入隔离已由持久终端的
Seatbelt（macOS）承担——`run_command` 本身仍只有 argv 白名单这一层，
它今天就能写任意路径，这一事实写在 4b。

密钥纪律：`mcp.json` 的 env 值支持 `"env:VAR_NAME"` 从启动进程解析，
密钥不落盘；配置内容不进 trace。

## 4b. 能力基线三大件（2026-10 第二批）

通用 Agent 的能力基线补齐为三件，全部走既有 门控→预算→执行→收据 路径：

| 能力 | 形态 | 效果类 | 审批 | 收据 | 独立重算 |
| --- | --- | --- | --- | --- | --- |
| `edit_file` | 原生工具 | write | consequential（真实 diff 预览） | before/after blob sha256 + 行数变化 + git commit | 当前盘上哈希，或收据所指 git 历史状态 |
| `run_command` | 原生工具（受限终端） | write（命令级 readonly 豁免） | consequential（完整命令行卡） | 完整 argv、退出码、耗时、截断标注的合并输出 | 输出语义不可重算 → 收据如实记录，文件效应看 git 快照 |
| 浏览器自动化 | MCP 导入 `mcp__playwright__*` | write（全部 consequential） | 审批卡显示 URL/选择器参数 | 调用参数 + 返回文本摘要 | 不可独立重算 → not-verified |

### edit_file：锚定替换，不许模糊

`old_text` 必须在目标文件中**唯一**匹配，否则拒绝并返回候选行号（模型
重试时能看到锚定歧义在哪）；文件不存在拒绝——创建是 `write_file` 的
语义，编辑器不许混淆两者偷运新文件。每次编辑的改动行数（+/− 合计）
上限 200，超限拒绝并提示拆分。修改照常自动 commit，因此审批界面天然
展示这次编辑的真实 diff（与 write_file 同一展示路径）。

### run_command：白名单注册表，不是 shell

- **白名单**：代码默认集（python/python3/node/git/ls/cat/grep/find/
  wc/diff/pytest/unittest，以及 npm/pnpm/yarn/npx/bun/deno、uv/poetry/pip/
  ruff/mypy/tox/nox、cargo/go/make/cmake/ctest/ninja、mvn/gradle/dotnet、
  bundle/rake/ruby/composer/php/swift 等常见项目测试命令）+ `commands.json`
  （与 mcp.json 同级，主机审阅；只可加条目，不可弱化内置规则）。
- **参数策略**：解释器只跑 workspace 内脚本文件（`-c`/`-e` 内联代码
  拒绝——文件监狱看不见的逻辑逃逸会绕过沙箱）；`python -m <module>` 跑
  白名单模块（unittest / pytest / venv / compileall / mypy / ruff /
  coverage / json.tool；`commands.json` 的 `pythonModules` 只可追加），
  因为 `python3 -m unittest discover` 正是多数 Python 项目的验证命令；
  git 放行 status/diff/log/show、branch/switch/checkout/restore/stash 与
  add/commit（无网络——push/fetch/pull/clone 返回
  `COMMAND_GIT_NETWORK_REFUSED` 并指向交付面板；无改史——reset/rebase、
  分支删除、stash drop/clear、`-C/--git-dir` 改址全部拒绝）；
  只读工具的路径参数全部过沙箱监狱；任何参数含 shell 语法
  （`;` `&&` `||` `|` `<` `>` 反引号 `$(`）直接拒绝——执行用
  `subprocess` 数组 + `shell=False`，本来就没有 shell 可注入，拒绝是
  政策声明：终端没有 shell，用 shell 语法书写的提议本就不合法。
  （代价：grep 交替用多个 `-e`，不写 `a|b`。）
- **执行**：cwd=workspace/{runId}/，截止默认 120s（参数上限 900s，
  与声明的验证命令同一个上限）；stdout/stderr 合并捕获，保留**开头
  48KB + 结尾 16KB**（测试套件的失败摘要在结尾——只留开头时，一段
  6,983 字的 pytest 输出里模型能看到 0 条失败行；现在是 3/3）；退出码
  与耗时入收据（非零退出码是**确定结果**，不是失败）；子进程环境剥离
  全部 provider 凭据，并注入与沙箱一致的 git 身份（无全局 git config
  的主机也能经终端 commit）。
- **持久终端 `terminal`**：持久的是**会话状态**，不是进程——每次调用起
  一个独立进程组，命令结束后回传 `PWD` 与导出变量，下一条命令从那里
  继续。因此：`cd`/`export` 跨调用保留（shell 局部变量与函数不保留）、
  每条命令都有自己的真截止时间（静默命令超时 2.00 秒即被终止，旧实现
  6.01 秒才返回且不报超时）、超时杀整个进程组且会话继续可用、读 stdin
  的命令立即拿到 EOF、输出归属不会串到下一条命令。macOS 上一律套
  Seatbelt（写入限工作区）；不能隔离的主机在起进程前拒绝
  `TERMINAL_JAIL_UNAVAILABLE`，主机可用 `FCODE_ALLOW_UNJAILED_SHELL=1`
  显式放开。
- **后台任务**：`terminal(run_in_background=true)` 立即返回 `job_id`，
  日志落在 `runs/<id>/terminal-jobs/`（不进工作区、不进补丁）；
  `job_control(job_id, action=status|wait|kill, wait_seconds≤300)` 查看、
  等待或停止。最长 30 分钟、并发 4 个，运行结束全部回收。
- **分类**：默认 consequential；命令注册表标 readonly 的纯读命令
  （ls/cat/grep/find/wc/diff/git status|diff|log|show、`git branch` 的
  列表形式、`git stash list|show`）免审批——与 read_document 同等待遇。
  分类权在主机注册表，不在模型提议。
- **超时 = unknown（本批与治理叙事最强的连接点）**：命令已发出而未
  归——杀整个进程组（不让任何残留继续改工作区），记 `COMMAND_TIMEOUT`
  `outcome: unknown`，读取已计费，**绝不自动重跑**。对账凭据就是工作
  区本身的 git 快照：命令实际改了什么，`git log` / `git diff` 一目
  了然。这与模型侧 unknown（不重发、不退费、凭签名收据对账）同一
  纪律——工具侧的对账通道不是签名收据，而是沙箱的版本化历史。

### 浏览器（playwright-mcp）：导入而非自建

配置步骤（主机操作）：

1. `cp mcp.json.example mcp.json`，保留/裁剪 `playwright` 条目
   （`npx @playwright/mcp@latest --stdio`）；
2. 主机审阅清单：确认信任 `@playwright/mcp` 的包与版本（npx 首次会
   下载包与浏览器内核——这是外部代码进入主机的过程，审阅发生在
   这里）；确认要暴露给模型的 browser_* 工具面；`readonlyTools`
   仅在主机确信某工具只读时标注（默认不标——浏览器动作天然有外部
   副作用）；
3. 重启 console，`/api/mcp` 如实报告导入结果与拒收理由。

诚实边界：浏览器动作的**结果正确性不可独立重算**——runtime 复核的是
调用是否过门控/预算/审批、收据是否完整（参数 + 返回文本摘要 +
时延）；页面真的长什么样、点击真的发生了吗，不可复核，收据
not-verified。这是治理框架对不可验证动作的既定答案。mock stdio
冒烟（`tests/fixtures/mcp_playwright_mock.py`）锁定导入契约：
命名 `mcp__playwright__browser_*`、全部 consequential（server 自述
"read-only" 不被信任）、URL/选择器参数经门控 schema 校验、调用经
桥接往返。

### 诚实边界：受限终端不是系统级沙箱

run_command 的"受限"是**命令级**的：白名单、参数策略、审批、收据、
git 快照。操作者批准的脚本能做其解释器能做的任何事（读工作区外文件、
开连接）——审批界面显示完整命令行、收据记录退出码与输出、工作区
git 快照记录文件效应，这些让"批准什么"可审阅，但不构成 OS 级隔离。
容器/seccomp 级隔离是另一个立项。

## 4c. 运行提问：`ask_operator`（2026-10 第三批）

不会提问的通用 agent 只能猜。这个工具把"停下来问人"做成了一次受治理调用：

- **它是真工具**：进注册表、过权限门控、计一次读预算、和别的调用一样写进签名链。
  它**不**过审批——问一句不是有后果的动作（`before_tool` 只对 `write_file`/
  `edit_file`/`run_command` 生效）。
- **链条自己就是审计**：`tool_started` 的 arguments 是问题，`tool_succeeded` 的
  result 是回答（`{"asked", "answered", "answer"}`）或如实标注的未回答
  （`{"answered": false, "timed_out": true, "reason": …}`）。没有额外事件类型：
  从工具体内部再写事件会破坏 store 的乐观序号（循环持有的是任务快照），而且
  一次工具调用本来就是一个审计单元。
- **人的通道是控制台的，不是内核的**：世界携带一个 `ask` 回调，控制台把它接到
  运行自己的 control 上（与审批等待同一处：同一个 pending 槽、同一个 `_wake`、
  同一个 300 秒超时）。等待中停止运行 = 抛出 `StopRequested`，与审批被停止一致。
- **没有通道就如实说**：CLI demo、离线测试这类没有操作员的部署，工具返回
  `"this deployment has no operator channel"`，模型据此自行判断，而不是挂住。
- **答案回到下一轮**：结果就是工具的 observation，`WorkingMemory` 的摘要器
  **完整保留**回答（唯一不截断的字段——丢了它模型会把同一个问题问第二遍）。
  单元测试直接在 provider 收到的第二个 context 里断言回答可见。
- **提问不是逃生门**：通用域指令同时写明"问了没人答而仍然无法完成时，把已知
  信息与缺口如实写进产出文件"，避免模型转头去提议未注册的工具（那会被门控
  拒绝并终止整个运行——真实运行里发生过两次）。

端点：`POST /api/runs/{id}/answer {questionId, text}`（或 `{questionId, skip: true}`），
与 `/decision` 同形；前端把问题渲染成与审批卡同一位置的卡片（线程尾部=实时边沿），
回答后在同一轮次里留下 Q&A 块。

验收：`tests/test_ask_operator.py`（12 项：工具形状、无通道、超时、跳过、预算、
计划步骤、答案进下一轮 context）；一次脚本化 provider 的活运行
（`work/kimi-e2e/ask-operator-live/`）：问题与回答是一次链上工具调用，浏览器里
的卡片提交后运行继续到 6 轮，产物文件里的内容证明回答进入了模型下一轮的上下文。

## 4d. 目标驱动的交付门（Project Convergence 01）

通用能力不再把“写出一个脚本/网页/报告”等价为完成用户任务。准入时宿主从用户原话推导并冻结
`spec.goalContract`（视频、音频、图片、文档、数据、网页或显式命名文件）；运行中每轮
`goal_status` 告诉模型缺少什么，完成时 `GeneralWorld.verify_completion()` 用
`tools/general/artifact_probe.py` 直接检查工作区字节（容器头/文本结构/JSON 可解析等），
而不是信任文件名或模型叙述。纯目标缺口先进入有界续跑（`goal_repair_requested` +
`goal_feedback`），产物有进展时允许渲染脚本→执行→校验的多步链路；停滞或预算耗尽时以
`GOAL_DELIVERABLE_MISSING` 诚实失败，保留中间产物并标明未验收。成功结果在
`terminal.result.goal` 绑定宿主探针证据；详见 [goal-delivery.md](goal-delivery.md)。
探针不依赖外部二进制（无 ffmpeg 也可识别容器头），且不针对鹈鹕、Canvas 或特定文件名写规则。

## 5. 验收与证据

- 第二批离线测试：`tests/test_capability_baseline.py`（edit_file 唯一
  匹配/歧义行号/锚不存在/不存在的文件/行数上限/删除语义/预览不落盘；
  run_command 白名单外拒绝、python -c/-e/-m 拒绝、注入姿势拒绝、
  路径参数监狱、git 子命令与全局 flag 拒绝、readonly 分类、真实执行
  与退出码、非零退出为确定结果、超时→unknown 且进程组被杀、输出
  截断、timeout 参数边界、经终端的 git commit 落进沙箱仓库；脚本
  委托全流程 Loop 成功 + 双验证（当前盘上/git 历史）、超时路径
  tool_unknown 只派发一次；commands.json 只加不减；playwright mock
  stdio 冒烟：命名空间导入、全部 consequential、server 自述不被信任、
  URL 参数门控校验、调用往返、主机 readonly 标注生效）。当前全量
  307 项测试通过。
- 离线测试：`tests/test_general_capabilities.py`（沙箱逃逸矩阵、SSRF
  各地址段、DNS 重绑定、钉住连接、超时→unknown、前置拒绝为 confirmed、
  1 MiB 上限、重定向再校验、收据字段与 not-verified、门控效果类、
  超限内容门控拒绝、planner、文件状态验证、全流程 Loop 成功、篡改
  失败、tool_unknown 只执行一次）、`tests/test_mcp_bridge.py`（真实
  子进程 stdio 全链路：握手、导入命名、schema 校验、主机分类、调用、
  isError confirmed、超时 unknown、进程死亡降级、坏 server 不遮蔽好
  server）。当前全量 395 项测试通过。
- 里程碑演示（录屏/截图）：viewer 创建通用委托"调研公开主题，写
  research.md"→ fetch_url 真实抓取收据 → write_file 真实 diff 审批
  （键盘放行）→ 预算走表 → `verify_trace` 通过 → 工作区文件存在且
  哈希与收据一致。见仓库 `flowcredit/viewer/docs/` 下演示截图。

## 6. 遗留风险

- fetch_url 的正文抽取是 stdlib HTML 解析（与 connectors 共用），
  对重度脚本渲染的页面只能拿到静态文本；这是诚实边界，不是缺陷。
- MCP 工具在本期不进入通用计划的默认蓝图（模型可提议、门控可放行，
  但 mock 蓝图只含 fetch/write）；真实 provider 提议 MCP 工具的端到端
  验证留给有真实模型的批次。
- 工具侧 unknown 目前是终态（不重发、等操作者重启新委托）；带签名
  收据的工具级对账通道未发明。
- `runs/{runId}/workspace` 与运行目录同生命周期；工作区导出/归档策略
  未定。
