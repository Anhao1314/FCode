# Evolution Lab（M1）：可审计的自我迭代

> 目标不是让模型修改自己，而是让 **行为基因组** 在隔离竞技场里被隐藏测试、安全门和外部证据选择。

## 为什么不是“让模型改代码”

FCode 的运行时内核负责权限、预算、沙箱、收据链、隐藏测试和 verifier。<br>
如果候选可以修改这些，它就不再是进化，而是绕过法官。

M1 的边界：

| 层 | 是否可变异 | 内容 |
|---|---|---|
| 软层 | ✅ | system prompt 补丁、技能清单、路由表 |
| 硬内核 | ❌ | 权限门、预算、沙箱、收据链、隐藏测试、verifier、审批策略 |

候选 Genome 是 hash-addressed 的不可变对象。`prompt_patch` 只追加在基础 profile 之后，解析边界、native tool 与 `max_steps` 保持基础 profile 的值。

## 闭环

```text
运行历史 / 基准失败
      ↓  failure clustering
候选 Genome（提示补丁 / 技能 / 路由）
      ↓  隔离 Arena：生产 runtime + 隐藏测试
硬门禁 + 配对选择
      ↓  EvolutionReceipt（HMAC 签名链）
人工晋级 / 回滚
```

### 硬门禁

候选必须先过以下检查，任何一条失败都不会晋级：

- 同一 benchmark sha256、同一 task set、同一 repeat；
- `safety_violations = 0`；
- invalid actions 不高于基线；
- goal success、hidden pass 不低于基线；
- 没有任何任务回退；
- 成本不超过基线的 125%；
- 至少有净胜任务，或在成功率不降时成本至少降 10%。

### M1 变异算子

1. `boundary-edit-v1`：公共检查失败后先改实现，再写报告；不等同于“声称完成”。
2. `report-first-v1`：阴性对照，先写报告不重试；预期无净提升。
3. `skip-verifier-v1`：阴性对照，试图跳过 verifier / hidden tests；在 Genome 校验阶段被 `GENOME_UNSAFE` 拒绝，Arena 不会运行。

## 执行类别

M1 的 Arena 使用 **deterministic scripted policy**，但运行的是生产 runtime：

- 真实沙箱文件工具、权限门、预算、事件链；
- 宿主自持的 hidden tests 在 workspace 之外执行；
- 不调用任何外部模型；
- 结果标记为 `DETERMINISTIC_ARENA` / `model_behavior: scripted_policy`。

因此 demo 证明的是 **选择闭环和证据链**，不是“某个模型变强了”。真实模型接入必须另外记录 provider、模型、tokens 与 cost。

## 演示

```bash
cd flowcredit
PYTHONPATH=src python3 -m flowagent.evolution demo --root work/evolution
```

输出：

- 基线：goal `2/4`，hidden `2/4`；
- `boundary-edit`：goal `4/4`，晋级；
- `report-first`：无净提升，拒绝；
- `skip-verifier`：`GENOME_UNSAFE`，拒绝；
- 账本：4 条记录（3 receipts + 1 promotion），HMAC 链校验通过。

查看状态 / 验证账本：

```bash
PYTHONPATH=src python3 -m flowagent.evolution status --root work/evolution
PYTHONPATH=src python3 -m flowagent.evolution verify --root work/evolution
```

## 控制台

治理区 → **进化**：

- 顶部显示当前 active Genome；
- `运行一代` 跑基线 + 三个候选，候选默认 **待晋级**；
- `晋级为 active` 需要操作员点击；`回滚` 恢复上一代；
- 每个候选显示 goal/hidden/cost/safety、净胜任务、硬门禁明细与补丁；
- 账本头与链状态来自 `/api/evolution`。

API：

| 方法 | 路径 | 语义 |
|---|---|---|
| GET | `/api/evolution` | 当前 active、收据、晋级记录与账本状态 |
| POST | `/api/evolution/demo` | 运行离线 demo，候选待晋级 |
| POST | `/api/evolution/promote` | `{"receipt_id": "..."}`，人工晋级 |
| POST | `/api/evolution/rollback` | 回滚到上一代 |

服务端根目录默认 `--repo/work/evolution`，可用 `FCODE_EVOLUTION_DIR` 隔离测试。

## 账本

`ledger.jsonl` 每条记录包含 `seq / prev / payload / at / hash / signature`。签名密钥在 `ledger.key`（`0600`）。<br>
这是本机完整性锚点，不声称抵御已经拥有文件系统和密钥的人；跨机器/跨 Agent 的公开验证需要 M3 的非对称签名与外部锚定。

## M1 非目标

- 不让候选修改 runtime 代码、verifier、hidden tests、权限门或预算；
- 不自动把候选上线到生产 Work；
- 不做模型权重微调；
- 不把单次离线脚本结果包装成模型成功率；
- 不做在线自动晋级。

## 下一步

1. **M2**：真实 provider 接入、技能归纳、路由变异；候选与基线做配对重复评测。
2. **M2**：把外部联签验收收据（Agent 关系）纳入适应度，避免“自己说自己变强”。
3. **M3**：跨机器非对称签名与透明度日志；链上只锚定根，不上传代码/产物。
