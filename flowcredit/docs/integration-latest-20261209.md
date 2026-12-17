# 最新版集成记录（UI-01–06 / DR-01–06）

> 日期 2026-12-10。分支 `fix/chain-safe-tool-scores`，基线 HEAD `71267cb`。
> 集成对象：ChatGPT 累计前端补丁（本地留存）
> （SHA-256 `b819687879a16709be7bc964dac4a32cbde10e077e2ceda750cb20f63b749177`）。
> 本文件记录**集成状态**，不是生产发布批准；R2 / REFORM-01B-5 仍未启动。

## 1. 范围与边界

- 只把候选补丁应用到当前工作树的前端文件，**没有使用候选目录覆盖 R1 内核**；
  候选 `test-checkout/` 的后端未进入本树。
- 应用前工作树与 `~/fcode-evidence/R1-final/` 基线逐字一致；应用后未
  `reset / clean / stash`，原未提交资产全部保留。
- 当前未提交状态：**289 条**（184 modified / 105 untracked）；累计
  **12,852 insertions / 2,524 deletions**（以 `git diff --stat` 为准，快照见
  `work/integration-evidence-20261209/git-*.txt`）。
- 未推送、未合并、未重启 8642。8642 仍是集成前的生产进程（PID 50548）。

## 2. 冲突与取舍

补丁基于更早的 FCode 品牌与旧测试夹具，不能机械应用。逐项处理如下：

| # | 冲突 | 取舍 |
|---|---|---|
| 1 | 补丁使用 `FCode`，当时工作树使用 `FixAccept`；RC-A 明确 **FCode 为主产品品牌，FixAccept 为缺陷修复与独立验收能力** | 最终 UI/README 统一为 FCode；`FixAccept` 只保留在能力描述、历史仓库名、配置目录与内部兼容标识中，不做机械重命名 |
| 2 | `artifact.css` 被放到 `theme-dark.css` 之后，暗色主题令牌被覆盖 | 恢复为先 `artifact.css` 后 `theme-dark.css`；`design-tokens` 门禁重新通过 |
| 3 | 新 `localShot()` 只接受 `/api/browser/artifact`，把既有 `computer_act` 的 `/api/runs/<run>/computer-frame` 截图判为不可信 | 扩展为两条严格路由；仍要求单参数 `path`、PNG、无绝对路径/`..`/反斜杠/哈希 |
| 4 | `gov-bots` 摘要从 Phase C 文案改成六项指标；旧 Node 测试断言旧标记 | 更新测试为六项指标与“常驻角色不代表实时在线端点”，断言数量未减少 |
| 5 | `gov-workbench` 摘要改为“发现总数/发现…”，发现表 `role=list → group` | 更新测试并保留计数、选中态、转义断言；新增高严重度指标断言 |
| 6 | `live-sessions` append 测试直接手写 `s.trace`，绕过版本化快照握手 | 测试先发 `snapshot(version=1)`，再发 `append(version=2)`；保留 delta/pending 断言 |
| 7 | `gov-team` 浏览器用例断言已删除的 Phase C 文案 | 改为断言“累计运行”和端点说明，仍校验三名角色与头像 |
| 8 | 编排 E2E 直接把 `parent_run_id` 写进新运行，绕过 R1 family grant | 该运行会被 `SUBAGENT_AUTHORIZATION_MISSING` 正确拒绝；用例改为真实 spawn，并在账本验证子行徽章 |
| 9 | 编排 E2E 只批准 spawn，不批准父运行随后的 `write_file` | 补上第二道审批；这是产品语义，不是测试放宽 |
| 10 | 默认父预算 120k 被两个子代理的默认授权吃满，父运行无法收尾 | 用例显式给出 260k 父预算，保留父编排余量；R1 守恒策略不动 |

## 3. 集成中补齐的产品阻断

### 3.1 服务端有界读取（RC-A）

浏览器 `artifact-workspace.js` 的 512 KiB 只是末端保护；第一版修复仍是
`stat()` 后 `read_bytes()`，ChatGPT 已复现文件在两者之间增长时实际读到约
2 MiB 才拒绝的竞态。RC-A 改为真正的有界读取：

- `viewer/bounded_io.read_bounded()` 只请求 `max_bytes + 1` 字节；预读
  `stat` 仅作快速拒绝，循环本身执行上限，读取后再用 `stat` 检查边界增长。
- `WorkspaceSandbox._read_limited()` 使用同一算法；`read(path, max_bytes=)`
  返回的 `sha256/bytes` 只覆盖实际读取的有界内容，默认不带上限的工具路径不变。
- 统一接入：`/api/runs/<id>/workspace/<path>`（512 KiB）、
  `/api/chat/workspace-file`（64 KiB）、`/api/browser/artifact`、
  `workspace-media`、`quality-frame`、`computer-frame`、`vision-frame`
  （均 20 MiB）。路径 resolve/授权与 404/413 语义保持不变。
- 竞态回归：`tests/test_bounded_reads.py` 让 `Path.stat` 对 2 MiB 文件谎报
  1 字节，断言读取器只检查到 `max + 1` 字节（1025）并拒绝，且不调用
  `Path.read_bytes()`；HTTP 413 与限额内正常读取继续覆盖。

### 3.2 动态组件协议

`viewer/core/dynamic-components.js` 本来就是受控渲染器，但真实模型 prompt 从未
声明 `fcode-ui`，等于死 UI。修复：

- `CHAT_SYSTEM_PROMPT` 声明只读 `fcode-ui` v1 的四种类型与字段边界，并明确
  **不执行 HTML/JS、不代表 Runtime 状态或证据链**；RC-A 同步 FCode 身份后为
  2031 bytes / `f2ae400a…`。
- 渲染器保持固定模板 + 全转义；未知类型、额外字段、越界数值、超 16 KiB
  均降级为惰性文本。
- 普通代码块超过 64 KiB（含未闭合块）只渲染前 64 KiB，避免超长开放围栏
  把整段内容塞进 DOM。
- 回归：`viewer/tests/dynamic-components.test.js` 8 项；真实 DeepSeek 调用
  输出 `fcode-ui` 表格并被真实渲染器接受（见
  `work/integration-evidence-20261209/real-model-fcode-ui-final.json`）。

### 3.3 spawn 审批缺口

`general-research` 的 `approval_tools` 漏了 `spawn_subagents`，导致
consequential 档位下模型可以直接派生带独立预算的子代理。已加入；spawn
审批卡在浏览器用例中重新出现，父运行随后的写动作仍需第二道批准。

### 3.4 命名统一（RC-A）

- **FCode 是主产品品牌**：控制台标题、侧栏、空态、输入框、通知、运行诊断、
  报告工作底稿、README 与当前架构文档统一为 FCode。
- **FixAccept 是能力名**：只用于“缺陷修复与独立验收”能力描述，以及历史仓库名、
  `Application Support/FixAccept` 配置目录、内部兼容标识。
- 非冻结 prompt 的模型身份行同步为 FCode，并按“prompt 改动必须 bump”纪律更新
  版本与快照；finance v10 冻结字节未动。
- 不机械重命名代码符号、环境变量 `FCODE_*`、仓库 URL 或历史验收文档。

### 3.5 对话模型卡（Kimi Code 复刻）

真实浏览器复现：对话模型菜单里的“管理模型配置…”会抛
`ReferenceError: activateSettingsSection is not defined`，设置页不打开，导致
没有可用 provider 时用户无法进入配置；菜单本身只剩 offline-mock。

- 修复：`app.js` 从 `createSettings()` 解构 `activateSettingsSection`，菜单入口
  现在能直达“模型与工具 → 全局模型目录”。
- 浏览器回归：Playwright“对话模型菜单：当前模型可见，管理配置入口可达”，
  门禁从 67 项变为 68 项。
- 模型卡按 Kimi Code 的卡片语言重做：深色浮层、模型主副标题、右侧当前勾选、
  底部分隔行、左侧二级“思考强度”菜单（标准/进阶/极致）。
- 强度只在模型目录声明 `supportsEffort` 时启用；前端随 send/edit/regenerate
  发送 `effort`，`ChatProviderConfig` 新增 `reasoning_effort`，只有支持强度的
  provider 才把 `reasoning_effort` 写进请求体；DeepSeek/本地显示“该模型不支持”。
- 选择链路实测（8656，操作员真实配置，不发送模型请求）：默认 deepseek-flash →
  选择 Kimi → 徽章 kimi-k2.6 → 拦截 `/api/chat/send` 看到 `model: "kimi"`、
  `effort: "high"` → 刷新后选择仍在。见
  `work/integration-evidence-20261209/chat-model-selection.json` 与
  `kimi-model-card.png`。

## 4. 门禁与实测证据

| 门 | 结果 | 证据 |
|---|---|---|
| Node（viewer 全量） | **496 / 496 通过，0 失败** | `work/integration-evidence-20261209/node-final.log` |
| Playwright（隔离 8610，离线 mock） | **68 / 68 通过** | `work/integration-evidence-20261209/playwright-final.log` |
| Python 全量 | **2,200 运行 / 2,187 通过 / 13 跳过 / 0 失败**（`OK (skipped=13)`，exit 0） | `work/integration-evidence-20261209/python-full.log` |
| 文档检查 | **77 文件通过**（exit 0） | `work/integration-evidence-20261209/docs-final.log` |
| 真实模型 smoke | DeepSeek 1.71 s 输出合法 `fcode-ui` table（FCode 身份 prompt） | `work/integration-evidence-20261209/real-model-fcode-ui-final.json` |
| 对话模型选择 | Kimi 风格卡片；Kimi → `model: "kimi"`、`effort: "high"`；刷新保留 | `work/integration-evidence-20261209/chat-model-selection.json`、`kimi-model-card.png` |
| 有界读取竞态 | `stat` 谎报 1 字节时，2 MiB 文件只读到 `max+1`（1025）即拒绝；HTTP 413 与限额内读取通过 | `tests/test_bounded_reads.py` |
| 60 s soak | 730 / 730 succeeded；链验证 730 / 730；p95 344 ms；RSS 33.7→76.0 MB | `work/integration-evidence-20261209/soak-60s.json` |
| 312 s 连续运行 | 724 / 724 succeeded；RSS 31.8→71.0 MB（≈54 KB/run，尾段 53.6 KB/run）；同历史重启空闲 34.9 MB，10 s 增长 0 MB | `work/integration-evidence-20261209/rss-continuous.json` |
| 60 s 空闲观察 | 724 条历史：36.4→27.4 MB（净 −9.0 MB），无空闲增长 | `work/integration-evidence-20261209/rss-idle.json` |
| 断网 + 双标签 | 离线 2.5 s 后恢复；两标签各 7 个线程项，链验证 15 events，无 page error | `work/integration-evidence-20261209/network-reconnect-latest.json` |
| 审批跨重启 | pending `apv-1-700f53` 重启后恢复；批准后 succeeded；12 events 链完整 | `work/integration-evidence-20261209/approval-restart-latest.json` |

soak 与断网实验都跑在隔离的最新代码服务上；**不是 8642 生产流量**。真实模型
smoke 只发一次请求，未打印或保存凭据。

## 5. 当前服务

- 最新代码预览：`http://127.0.0.1:8651`（隔离 runs/config，默认离线 mock，
  pace 0.2，启动时零运行记录）。
- soak 产生的 730 条运行目录已移出服务状态，保存在
  `work/integration-evidence-20261209/soak-runs-8651/`；服务本身保持干净。
- 8642：保持原进程，未重启；仍加载集成前的 Python/前端资产。
- 候选作者自己的 8652 live-preview 未改动。

## 6. 明确未做 / 仍未解决

1. **Artifact 草稿仍是会话内副本**：没有写回 API，关闭对话框即丢弃；UI 已如实
   标注，本轮不扩展为持久化草稿或自动写回。
2. **没有推送 / 合并 / 生产切换**：需要操作员单独批准。
3. **没有 R2、REFORM-01B-5、回收未使用 family grant**。
4. **连续运行 RSS 不收敛，但不是空闲泄漏**：312 s / 724 次运行从 31.8 MB 涨到
   71.0 MB（≈54 KB/run，尾段仍 53.6 KB/run）；**同一历史重启后空闲仅 34.9 MB，
   10 s 内增长 0 MB**。这说明增长主要不是持久化运行记录（重载只多约 3 MB），
   而是活跃进程里每个已完成运行的 retained 状态/缓存；与 `Run.snapshot` 保留
   完整 trace（本实验平均 17 KB JSON/run）方向一致。另做 60 s 空闲观察：同一
   724 条历史服务从 36.4 MB 回落到 27.4 MB（净 −9.0 MB），没有空闲增长，说明
   活跃期内存可被回收，不是持续泄漏。RC-A 只记录，不扩大为缓存策略改造；后续
   应限制历史 snapshot 或改为按需从磁盘读取。
5. **真实模型只验了一条声明**，不代表所有 provider 都会稳定遵守 `fcode-ui`
   字段；渲染器对不合规输出 fail-closed。
6. **6 个残留风险**（结算可能超过上限、远端账单未验证、8642 仍是旧进程等）
   继续以 `docs/architecture-v2-r0-r1.md` 的“尚未解决的风险”为准。

## 7. RC-A 可恢复基线

候选冻结在仓库外 `~/fcode-evidence/RC-A-20261210/`：

- `tracked.patch`：全部已跟踪未提交改动
- `untracked.tar.gz`：294 个未跟踪源资产
- `manifest.sha256`：1,629 个源文件
- 恢复验证：干净 HEAD detached worktree 中 apply + 解包 + `shasum -c`，
  **1,629/1,629 OK**
- 具体哈希以该目录 `BASELINE.json` 为准（避免文档与归档互相引用造成漂移）
- 验收记录：同目录 `ACCEPTANCE.md`，含 ChatGPT 独立验收（40 项回归、27 项集成
  摘要、4 项 R1 关键摘要）与 RC-A 门禁/实验。
