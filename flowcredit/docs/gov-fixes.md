# Fixer：独立验收通道（REFORM-01）

Fixer 有两条入口，但只有一条**验收与写路径**：

1. **Work agent 生成补丁**：治理派一个 Work 修复 run，项目是审计目标的隔离副本；
   Work 产出 `changes.patch` 后，Fixer 自动导入。
2. **粘贴外部补丁**：操作员或 Codex/Claude 等外部 agent 产出 unified diff。

无论来源，候选都必须经过同一套宿主验收：

```text
Patch
  → 安全路径检查
  → 基线副本 + 候选副本
  → 冻结验收契约（缺陷复现 / 回归 / 负对照）
  → ACCEPT / REJECT / UNKNOWN
  → 人工批准（绑定所有内容哈希）
  → journaled apply
  → APPLIED
```

## 验收契约

补丁不是“能应用”就能批准。操作员必须提供三条命令：

| 命令 | 期望 |
|---|---|
| 缺陷验证 | 基线 **失败**（证明缺陷存在）；候选 **通过** |
| 回归 | 基线与候选都通过 |
| 负对照 | 基线与候选都通过（防止掩盖症状） |

缺少任一命令、命令超时、环境不可靠，裁决为 **UNKNOWN**，不得批准。

三条命令都在隔离副本中运行；隐藏验收脚本由宿主持有，不在候选可修改的目录内。
补丁默认可修改的目标路径之外，`tests/`、`test_*`、`conftest.py`、`.git/` 属于冻结路径，
命中直接 **REJECT**。

## 三值裁决

- **ACCEPT**：基线复现、候选行为、回归与负对照全部通过，且没有禁用宿主控制。
- **REJECT**：有明确证据表明候选不满足契约（行为错误、掩盖症状、回归、改测试）。
- **UNKNOWN**：证据不足、命令不可执行/超时、基线未复现、契约不完整。

模型说“修好了”不进入裁决输入。`ACCEPT` 只覆盖声明的验收范围，不是对软件无缺陷的保证。

## 审批绑定

批准前重新核对：

- 补丁文件的实际 SHA-256；
- 冻结的验收契约 digest；
- 验收证据 digest；
- 原始目标 tree hash（baseline）；
- 隔离候选 tree hash。

任一变化都阻止应用：旧补丁、旧基线、旧契约、缺失证据、已被消费的审批都不能复用。
批准记录、应用回执与 DefectCase 一起落盘。

## 应用与恢复

应用不是“文件系统和 JSON 天然原子”：

- 应用前写 `apply-journal.json`，状态 `applying`，记录 approval、baseline/candidate hash；
- 应用后用真实 target tree hash 与候选 hash 对账；
- 中断后读取 journal，不盲目重发补丁：
  - target == candidate → 对账为 `applied`；
  - target == baseline → 退回 `verified`；
  - 其他 → `recovery_required`。

受控中断路径有测试覆盖；恢复后不会再次应用同一补丁。

## 执行隔离（REFORM-02）

控制台默认以 `execution_mode="isolated"` 运行验收：六项检查各自一份快照，
在 macOS Seatbelt（`sandbox-exec`）里执行，工作区外写入、路径外读取与网络
默认拒绝，超时杀进程组。未显式授权的调用在任何文件副作用之前被拒绝；后端
不可用时裁决 UNKNOWN，不回退宿主执行。详见
[执行隔离](reform-02-isolation.md)。

## 安全边界

- 只支持**仓库内的源码目录**；artifact 目标拒绝。
- 原目录在批准前不动；验证发生在 `work/fixes/<fix_id>/baseline` 与 `candidate`。
- 补丁上限 200KB；隔离副本上限 5,000 文件 / 100MB，超限在复制前失败。
- 外部符号链接会被跳过并记录 limitation，不把范围外文件引入副本。
- 命令用 `shlex.split` 执行，不经过 shell；验收脚本必须位于宿主可信根
  （`FCODE_ACCEPTANCE_VERIFIER_ROOTS`，缺省 `fixtures/acceptance/scripts`），
  候选树内的脚本不能充当独立验收器。详见
  [验收器信任边界](reform-01-1-verifier-trust.md)。
- 这是**策略隔离**，不是 VM 或内核边界：Seatbelt 共享宿主内核，不提供
  CPU/内存记账，也不承诺抵御任意恶意程序。控制台默认走 `isolated`；
  `host-fixture` 只用于历史基线与离线测试，证据里以 `execution_class`
  明确区分，不会冒充 `ISOLATED_EXECUTION`。

## API

- `POST /api/gov/fixes` `{audit_id, finding_id, patch, verification, regression, negative_control}`
  → 隔离验收，返回 `fix`（`verified` / `rejected` / `unknown`）与 `case`。
- `POST /api/gov/fixes` `{audit_id, finding_id, verification, regression, negative_control}`
  → 派 Work 修复；补丁回来后自动走同一验收。
- `GET /api/gov/fixes?limit=` 只读返回最近修复记录与 DefectCase。使用旧接口轮询的客户端需迁移到下面的刷新接口。
- `GET /api/gov/fix-index` 读取最近至多 200 条记录的摘要。浏览器按审计目录和发现编号筛选历史。
- `GET /api/gov/fixes/<id>` 只读打开指定记录，不启动验证或对账。
- `POST /api/gov/fixes/<id>/refresh` 仅推进指定修复的独立验证或恢复对账。派发后浏览器串行轮询该编号，离开页面后停止轮询。重新打开历史时需点「继续核验此修复」。超时或失联时保留未知状态，不能据此判断补丁已经应用。
- `POST /api/gov/fixes/<id>/approve` → 仅接受 `verified`；复核全部哈希后应用。
- `POST /api/gov/fixes/<id>/reject` → 拒绝；原目录不变。

## UI

审计台 → 发现详情 → 「修复补丁」：

1. 填三条命令，粘贴 unified diff（或派 Work 修复）；
2. 「验证补丁」显示 ACCEPT / REJECT / UNKNOWN、逐项 exit code、baseline/candidate/patch/contract/evidence 哈希；
3. 只有 ACCEPT 显示「批准并应用」；
4. 应用后显示 apply receipt 与复扫入口；中断显示 `RECOVERY_REQUIRED`。

`fixed` 不再由“规则未再命中”产生。FlowAudit 回归对比把“未再次检出”记为
`not_detected`；只有对应 DefectCase 达到 ACCEPT 且成功应用，才进入 `fixed`。
