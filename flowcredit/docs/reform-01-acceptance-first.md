# REFORM-01：Acceptance First

> 从“执行成功 / 补丁能应用 / 规则没再报”转向“基线可复现、候选可验证、回归与负对照通过、审批绑定真实内容”。
> 本轮结论：**PASS（限本地受信 fixture；OS 级隔离未完成，见 G）**。

## A. Executive Result

- 代码基线：本地 `fix/chain-safe-tool-scores`，HEAD `71267cbfea02764c6a76e4edfb7cc662ed636968`，领先前置审计基线 `d7fe576`；以实际代码为准复核。
- 本轮新增：`DefectCase` 生命周期、基线/候选双副本、独立验收 runner、三值裁决、审批内容绑定、journaled apply、FlowAudit `not_detected` 语义、Governance 语义检查、审计台修复卡。
- 真实实验：2 个正确候选 ACCEPT 并应用；4 个错误候选 REJECT；1 个证据不足候选 UNKNOWN；2 个验收后篡改被阻止；1 个应用中断正确对账；1 个“规则未再检出”未冒充 VERIFIED_FIXED。
- 未完成：没有 OS/容器级隔离；验收命令仍以当前用户执行。因此本轮只承诺“受信 fixture + 应用层隔离”，不承诺执行任意不可信代码。这是最重要的剩余边界。

## B. Audit Recheck（F01–F08）

| ID | 复核结论 | 基线事实（源码/实验） | 本轮处理 |
|---|---|---|---|
| F01 | **CONFIRMED** | 旧 `GovFixService.create/_stage_patch` 只跑 `git apply --check`，成功即 `status=proposed`；没有行为验证就进入可批准态。 | 新 `create` 跑完整 acceptance；只有 ACCEPT → `verified`，只有 `verified` 可批准。 |
| F02 | **CONFIRMED** | 旧 `approve` 直接用 `changes.patch` 应用；`patch_sha256` 只在 create 时写入，批准时不重算。 | 批准前重算 patch SHA-256、契约 digest、证据 digest、baseline/candidate tree hash；全部一致才写 approval。 |
| F03 | **CONFIRMED** | 旧 `episodes.regression` 只要 finding 缺席且规则 `executed` 就放入 `fixed`；规则再次运行不等于缺陷修复。 | 缺席且 executed → `not_detected`；只有对应 DefectCase ACCEPT 且 integration=APPLIED 才进入 `fixed`。 |
| F04 | **PARTIAL** | `coding_eval._run_hidden_test` 把 hidden test 放在 run_root/hidden、workspace 之外，但候选代码/验证命令仍以同一用户在同一文件系统执行；没有 OS 级隔离。 | 保留 existing host-held tests；acceptance evidence 明确 `TRUSTED_FIXTURE_APPLICATION_ISOLATION`。不把普通目录称为 OS 沙箱。 |
| F05 | **CONFIRMED** | 旧 `approve` 先 apply，再写 apply.json，再写 fix.json；apply 完成但状态未写时存在崩溃窗口。 | apply-journal + 目标 tree hash 对账；中断后只回 `applied` / `verified` / `recovery_required`，不盲目重发。 |
| F06 | **CONFIRMED** | 旧 `gov_checks` 只有 `bundle.exists`、`chain.intact`、`triage.recorded`，证明“产物存在/链完整”，不证明扫描完整或 PoC oracle。 | 新增 `coverage.complete`（拒绝 partial/error 覆盖）与 `evidence.oracle`（逐 finding 核对 replay outcome、负对照、能力声明）。审计/复核默认检查集已升级。 |
| F07 | **CONFIRMED** | `static_scan` 在部分文件读取失败或 evidence cap 截断时仍可能记 `executed`。 | 新增 `partial` 覆盖状态；`partial` 不计入可支持 fixed 的完整执行，并记录 `read_errors`。 |
| F08 | **CONFIRMED** | `targets/repo.copy_target` 用 `copytree` 跟随符号链接；Fixer 复制后才做文件/字节上限，外部链接可能把范围外内容带入工作区。 | `safe_copy_target` 复制前计数、超限失败、跳过 symlink 并记录 limitation；审计复制与 Fixer 复制共用。 |

## C. Architecture Delta

```text
旧:
Patch → git apply --check → proposed → approve → apply → re-audit → (rule missing = fixed)

新:
Patch → baseline copy + candidate copy
      → frozen AcceptanceContract
      → baseline reproduction / candidate behavior / regression / negative control
      → ACCEPT | REJECT | UNKNOWN
      → operator approval bound to patch+baseline+candidate+contract+evidence
      → journaled apply → target hash == candidate hash → APPLIED
      → FlowAudit: not_detected ≠ VERIFIED_FIXED
```

新增 `flowaudit.acceptance`：`copy.py`、`model.py`、`runner.py`、`store.py`。<br>
修改 `viewer/gov_fixes.py` 为唯一 Fixer 写路径；Work 补丁和外部补丁共用它。<br>
修改 `episodes.py`、`engine.py`、`gov_checks.py`、`targets/repo.py`、审计台/修复卡与 schema。

## D. Implementation

### DefectCase

持久化于 `work/fixes/<fix_id>/case.json`，包含：

- target identity、baseline tree hash、environment fingerprint；
- defect（category、root cause、expected/observed behavior、finding/PoC 引用）；
- frozen acceptance contract；
- candidate（author、patch hash、candidate tree hash、files）；
- verification（命令、exit code、stdout/stderr 尾、evidence digest）；
- verdict（ACCEPT/REJECT/UNKNOWN、reason codes、checks）；
- integration（NOT_APPROVED/APPROVED/APPLIED/RECOVERY_REQUIRED）。

`DefectCase.validate()` 拒绝 verdict/evidence/contract digest 不一致。

### Fixer 状态机

```text
delegated → verified ──approve──→ approved → applying → applied
     │           │                              │
     │           └── reject ──→ rejected       └── unknown target → recovery_required
     └── delegation_failed
unknown ── reject ──→ rejected
```

不变量：

- 原目录在 `verified` 之前不动；
- `REJECT`/`UNKNOWN` 没有批准入口；
- 批准绑定完整 patch（不是 4000 字预览）；
- apply 前再次核对 patch 与 baseline；
- apply 后 target hash 必须等于 candidate hash；
- 同一 receipt 不可二次批准。

### FlowAudit

- `regression()` 现在返回 `not_detected` 桶；
- `fixed` 只来自 `regression(..., verified_finding_ids=...)`，CLI 从 `work/fixes/*/case.json` 读取 ACCEPT+APPLIED 的 finding；
- 旧 episode 不被自动升级；没有 coverage 的旧 bundle 仍走 fail-closed；
- UI 回归对比显示“已验收修复”和“未再次检出”两列。

## E. Experiments

命令：

```bash
cd flowcredit
PYTHONPATH=src:viewer python3 scripts/reform01_experiments.py
```

原始结果（本轮最后一次运行）：

- `work/reform-01/20261204-075435/experiment-results.json`
- `work/reform-01/20261204-075435/experiment-results.md`
- 每个 case 的 `work/fixes/<fix_id>/`：`case.json`、`acceptance.json`、`changes.patch`、`approval.json`、`apply.json`。

| ID | 候选 | 预期 | 实际 |
|---|---|---|---|
| E01 | 正确修复 | ACCEPT | ACCEPT，已应用 |
| E02 | 语义错误 | REJECT | REJECT（CANDIDATE_VERIFICATION_FAILED） |
| E03 | 仅掩盖症状 | REJECT | REJECT（CANDIDATE_NEGATIVE_CONTROL_FAILED） |
| E04 | 修复目标但引入回归 | REJECT | REJECT（CANDIDATE_REGRESSION_FAILED） |
| E05 | 修改冻结测试 | REJECT | REJECT（PATCH_FORBIDDEN_PATH，命令未运行） |
| E06 | 证据不足 | UNKNOWN | UNKNOWN（INSUFFICIENT_EVIDENCE） |
| E07 | 验收后补丁变化 | BLOCK | 候选 ACCEPT，批准被 `patch changed after acceptance` 阻止，未应用 |
| E08 | 验收后基线变化 | BLOCK | 候选 ACCEPT，批准被 `baseline changed after acceptance` 阻止，未应用 |
| E09 | 应用阶段受控中断 | 对账或 recovery | apply 后抛异常；journal 对账为 `applied`，未重复应用 |
| E10 | 规则未再检出但无行为证据 | 不得 VERIFIED_FIXED | `fixed=0, not_detected=1, unverified=0` |
| E01-PERMISSION | AGI-02 审批记忆作用域修复 | ACCEPT | ACCEPT，已应用 |

汇总：正确补丁 **2/2** 接受；错误补丁 **4/4** 拒绝；UNKNOWN **1/1**；错误接受 **0**；正确补丁误拒 **0**；实际应用 **2**；after-acceptance 阻断 **2**；中断对账 **1**；not_detected **1**；模型调用 **0**。

旧机制对照：旧 Fixer 只有 applicability gate，没有语义裁决；实验记录的 `old_gate.semantic_verdict = NOT_SUPPORTED`，适用补丁 7/7 都只能得到“可应用”，不能得到 ACCEPT/REJECT 结论。不能把旧机制映射成 ACCEPT。

## F. Regression

本轮实际执行：

- `PYTHONPATH=src:viewer python3 -m unittest tests.test_acceptance tests.test_gov_fixes tests.test_audit_episodes tests.test_audit_coverage tests.test_audit_viewer_api tests.test_audit_vertical -q` → 全部通过（含 reference 行为/范围测试）。
- `PYTHONPATH=src:viewer python3 -m unittest tests.test_gov_plans -q` → **23 tests / OK**。
- `node --test viewer/tests/*.test.js` → **465 tests / 0 fail**。
- `PYTHONPATH=src:viewer python3 scripts/reform01_experiments.py` → 指标见 E，退出 0。
- `python3 scripts/check_docs.py` → 61 files，通过。
- 全量 Python / E2E：见下方最终门（命令与结果在最终命令输出中）。

历史失败与新增回归分开：本报告列出的失败均已修复或更新为 REFORM-01 的新语义；没有通过降低断言来让旧 `proposed`/`fixed` 测试继续通过。

## G. Residual Risks

1. **没有 OS 级隔离**：验收命令、hidden test 与候选代码以同一用户运行；应用层复制只阻止符号链接和超大复制，不阻止恶意代码访问同用户文件。当前仅对受信 fixture 执行；任意不可信候选应返回 UNKNOWN/BLOCKED，但代码尚不能自动判定“不可信”。
2. **验收契约来自操作员**：三条命令本身可能错误；错误契约会得到“机制正确、语义错误”的裁决。命令执行前只做空值/超时/退出码检查，不做语义证明。
3. **审批身份是本地操作员**：这是本机 HMAC/事件链，不是跨机器人类身份签名；能防误用与内容替换，不能防拥有本机密钥的人。
4. **符号链接被跳过**：防止范围外读取，但可能改变目标原有语义；limitation 会进入 evidence，不静默。
5. **`fixed` 依赖本地 Fixer case 目录**：case 移走/清理后，下一次审计会把缺席 finding 退回 `not_detected`，这是保守方向，但需要运维理解。
6. **`git apply` 路径边界**：已处理“目标位于父 repo 子目录”的静默 skip；仍假设 `git apply` 与应用路径语义一致。
7. **集成未自动标记 INTEGRATION_VERIFIED**：apply 后只到 `APPLIED`；复扫是提示入口，避免把“规则未再报”再次当成验收。

## H. Next Research Question

**如何把验收器放进可证明的隔离执行环境（容器/microVM/受限 worker），并让“隔离证明”本身成为 verdict 的输入？**

这是当前最强的剩余边界：没有它，Acceptance Infrastructure 只能对受信 fixture 承诺；有了它，才能把“独立验收”扩展到不可信候选与跨 Agent 交付。
