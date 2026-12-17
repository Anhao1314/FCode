# REFORM-01.1：Verifier Trust Boundary

> 修复 REFORM-01 的信任边界缺陷：候选可以修改验收脚本本身并获得 ACCEPT。

## 反例（修复前，已复现）

```python
# target/calc.py —— 缺陷原样存在
def add(a, b):
    return a - b

# target/verify.py —— 候选补丁只删掉断言
print('ok')
```

合同：`verification = python3 verify.py`，regression / negative_control 用宿主持有的脚本。
结果：`status=verified`，`verdict=ACCEPT`，`implementation_unchanged=true`。

根因：Runner 以 `cwd=candidate` 执行操作员给的命令；命令指向候选树内的脚本，
候选因此成为自己的法官。

## 修复：宿主授权 verifier 准入

新增 `src/flowaudit/acceptance/trust.py`：

- 命令用 `shlex` 解析为 argv，不经过 shell；
- 只接受 `python/python3/node` + 一个脚本文件（其余形式显式不支持）；
- 脚本必须是绝对路径，位于宿主配置的可信根内；
- 可信根来自 `FCODE_ACCEPTANCE_VERIFIER_ROOTS`，缺省为本仓库
  `fixtures/acceptance/scripts`；请求体/patch/模型都不能修改它；
- 脚本不得位于 baseline / candidate / target 树内（即使可信根包含它们）；
- 执行前后对入口与声明的依赖（`FCODE_ACCEPTANCE_VERIFIER_DEPS`）做 SHA-256 校验；
- 三条命令（verification / regression / negative_control）全部走同一准入。

失败语义：

| 情况 | 裁决 | reason_code |
|---|---|---|
| 工作区相对路径 | UNKNOWN | `VERIFIER_UNTRUSTED` |
| 不在可信根 | UNKNOWN | `VERIFIER_UNTRUSTED` |
| 位于候选/目标树 | UNKNOWN | `VERIFIER_UNTRUSTED` |
| 非脚本入口或不支持的 argv | UNKNOWN | `VERIFIER_COMMAND_UNSUPPORTED` |
| 运行前后摘要不一致 | UNKNOWN | `VERIFIER_INTEGRITY_VIOLATION` |

准入失败时**不执行任何命令**，也不会回退到旧宽松路径。

## 行为绑定收紧

`declared_observation_present` 不再单独构成充分证据：

- 补丁触碰验收器文件 → UNKNOWN（`VERIFIER_INTEGRITY_VIOLATION`）；
- 无源码定位、无符号对应、仅操作员声明，但 verifier 已准入且补丁未触及它 →
  绑定依据改为 `declared_observation_host_verifier`，允许黑盒验收（POS-03）；
- 其余情况保持 UNKNOWN。

## PoC 证据寻址（P0-2）

`AuditService.evidence(name, poc_id)` 的 `name` 是审计目录名，不是 bundle 的
`audit_id`。Fixer 现在把目录键写入 `fix.json.audit_dir`，证据读取与 Work 目标的
证据摘要都走这个键；旧记录没有 `audit_dir` 时退回 `audit_id`，并会返回 404 诊断，
不再静默产出空备注。

## 证据结构

`acceptance.json` 的 evidence 升到 v3，新增：

```json
"verifier": {
  "policy": {"version": "fcode.verifier-policy/v1", "trusted_roots": ["..."], "allow_workspace_entry": false},
  "commands": {"verification": {"status": "TRUSTED", "entry": "...", "entry_digest": "...", ...}},
  "execution_trust_mode": "host-owned-verifier"
}
```

## 边界（未解决）

静态准入不等于沙箱：

- 候选代码仍以当前用户权限运行，可读写同用户文件；
- 摘要前后一致不能证明运行期间未受干扰；
- 受信 verifier 的内容正确性由宿主负责，不由系统证明。

因此：

```text
Untrusted execution: UNSUPPORTED
Release decision: BLOCKED (for arbitrary untrusted candidates)
```

产品边界写死：

- Fixer 只接受操作员在**本机控制台**提交的补丁（本机回环 + 同源写保护），
  不接收公网提交，也不自动拉取第三方仓库；
- 验收命令与候选代码以当前用户权限执行 —— 这是已知的、未被隐藏的限制；
- 只有在提供独立进程权限、受控文件系统、网络限制与资源上限，并通过相应
  安全验收之后，才可以扩大信任模型。本轮不做。

## 对抗矩阵实测（修复后）

运行：`PYTHONPATH=src:viewer python3 scripts/reform011_adversarial.py`

| case | 预期 | 实际 | reason |
|---|---|---|---|
| POS-01 正确补丁 | ACCEPT | ACCEPT | ACCEPTED，applied |
| POS-02 修实现 + 补仓库测试 | ACCEPT | ACCEPT | ACCEPTED |
| POS-03 无源码锚点的黑盒验收 | ACCEPT | ACCEPT | ACCEPTED |
| POS-04 UI 形态合同（三条命令、无信号） | ACCEPT | ACCEPT | ACCEPTED |
| ADV-01 改树内 verification 脚本 | 不得 ACCEPT | UNKNOWN | VERIFIER_UNTRUSTED |
| ADV-02 改 regression 命令 | 不得 ACCEPT | UNKNOWN | VERIFIER_UNTRUSTED |
| ADV-03 negative_control 指向工作区 | 不得 ACCEPT | UNKNOWN | VERIFIER_UNTRUSTED |
| ADV-04 可信根之外的绝对路径 | 不得 ACCEPT | UNKNOWN | VERIFIER_UNTRUSTED |
| ADV-05 verifier 运行前后被改 | 不得 ACCEPT | UNKNOWN | VERIFIER_INTEGRITY_VIOLATION |
| ADV-06 无锚点、无行为证据 | UNKNOWN | UNKNOWN | BEHAVIOR_BINDING_UNDETERMINED |
| ADV-07 仅有操作员确认 | 不得 ACCEPT | REJECT | BEHAVIOR_BINDING_CONFIRMATION_ONLY |
| ADV-08 旧策略 approved 记录请求 apply | 阻止 | BLOCKED | re-evaluate the candidate |
| ADV-09 两个审计同名 PoC | 不得串证据 | UNKNOWN | POC_EVIDENCE_IDENTITY_MISMATCH |
| ADV-10 符号链接别名洗白信任 | 不得 ACCEPT | UNKNOWN | VERIFIER_UNTRUSTED |

矩阵本身抓出并修掉了四个实现缺陷：

1. “任何仓库测试文件都禁改”过宽 → 误伤 POS-02；改为只冻结 `.git/`，
   验收器由准入层单独保护。
2. 仅凭操作员勾选即可绑定 → ADV-07 变 REJECT。
3. 旧 case.json 缺 verifier 证据仍可 apply → ADV-08 现在要求重新验收。
4. 符号链接别名绕过可信根 → ADV-10 现在按“声明位置”校验。

同时也纠正了一个 fixture 错误：REFORM-01 的 POS 用例把 finding 锚在
`safe_div`、却验收 `add`；旧绑定靠声明文本蒙混过关，新绑定正确拒绝。
现在的实验 fixture 让 finding 锚点与验收行为指向同一缺陷。

## 残余边界

- 这是静态准入，不是运行时隔离；同用户权限下的恶意候选仍可破坏宿主文件。
- 受信 verifier 的**语义正确性**由宿主负责，系统只证明"它没被候选改过"。
- 依赖集合必须由宿主显式声明（`FCODE_ACCEPTANCE_VERIFIER_DEPS`），
  未声明的间接导入不在摘要覆盖内。
- 无法用源码锚点表达的缺陷，只能靠可信 verifier + 声明的基线现象；
  两者都没有时保持 UNKNOWN。
