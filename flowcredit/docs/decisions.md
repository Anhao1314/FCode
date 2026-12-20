# System One 决策层（实验）

状态：**实验（shadow / advisory）**。它让 FCode 用本地、类型化的 System One 模型
做窄决策，但模型只给建议，不进入裁决链，也不改变运行/审批/工具权限。

## 结构

- `flowagent.decisions.contracts`：可审查的窄契约（`gov_intent`、`action_target_match`），
  只含 `noul` / `choice` / `score` / `box` 类型化问题与候选标签。
- `flowagent.decisions.service`：`DecisionService` + `DecisionProvider` 抽象；
  `SystemOneHttpProvider` 可接本地 Laya、Ollaya 或远程 TypeSafe Jev。
- `scripts/laya_decision_server.mjs`：本地 Laya ONNX 侧车，暴露 Jev 兼容的
  `POST /v1/systemone`（默认 `127.0.0.1:11436`）。
- `GovChatService`：当配置了 `decision_service` 时，在 `_answer` 前跑一次
  `gov_intent` 决策，把 `decision_result` / `decision_error` 事件写入线程链。
  - `shadow`：`applied=false`，只记录，不改变任何行为；
  - `advisory`：高置信（≥ 阈值）且非 chat 时，把 `selected/confidence_bp/threshold_bp`
    作为明确标注的数据提示写入本轮 system prompt（`chat_context.decision_hint`），
    `applied=true`；低置信/chat 不注入。主模型仍可不同意，审批卡仍由操作员确认。
  - `off`：不调用，不产生事件。

## 开关与安全

默认关闭。实验环境：

```bash
FCODE_DECISION_MODE=shadow FCODE_DECISION_PROVIDER=laya \
FCODE_DECISION_ENDPOINT=http://127.0.0.1:11436/v1/systemone \
FCODE_DECISION_MODEL=laya-en
```

- `shadow`：记录事件、不采用；`advisory`：保留给后续调用方采用；`off`：不调用。
- 非 loopback 的决策端点必须额外设置 `FCODE_DECISION_ALLOW_REMOTE=1`；
  远程 Jev 还需要 host 授权与预算，默认实验只用本地 Laya。
- 结果里的概率、置信度、分数全部归一为整数（basis points / milli），
  不把浮点写入 canonical JSON 哈希链；只记录 state/questions 哈希，不在链上存原文。
- 事件字段：`decision_id`、`contract`、`provider`、`model`、`mode`、`answers`、
  `selected`、`confidence_bp`、`threshold_bp`、`below_threshold`、`latency_ms`、
  `cost_microusd`、`raw_response_sha256`、`cached`、`applied`。

## 第一轮结果（2026-12-19，本地 Laya-en ONNX）

下列数字来自本机历史样本。公开样本用示例域名和应用名替换了原始目标，复跑结果可能不同。

数据集：`experiments/decision/gov_intent_eval.jsonl`（67 条标注样本：中文 38 / 英文 29；
audit 17、verify 17、analyze 15、chat 18）。结果见
`experiments/decision/gov_intent_laya_results.json`，可用
`python3 scripts/eval_gov_intent.py --out ...` 复跑。

| 方法 | 总体准确率 | 高置信覆盖（≥0.70） | 覆盖内准确率 | Brier（越低越好） |
|---|---:|---:|---:|---:|
| Laya-en 单独 | 77.61% | 25/67（37.3%） | **100%** | 0.268 |
| 关键词 heuristic | 88.06% | — | — | — |
| **Laya 高置信 + heuristic 兜底** | **91.04%** | 25/67 | **100%** | 0.268 |

- Laya 平均延迟约 **313 ms**（本机 Apple Silicon CPU，模型已加载；冷启动另算）。
- 语言分组：中文 76.32%、英文 79.31%。
- 15 个错误全部在置信度 < 0.70：低置信时不能硬用，必须走兜底/升级。
- `action_target_match` 冒烟：匹配目标约 0.9645 / 动作匹配 0.9524；目标换掉后
  `target_matches_user` 降到 0.0345；但中文“复核被提成审计”仍有误判（0.70），
  证明它只能做 advisory/guardrail，不能做裁决。

**结论：** 这个本地模型的单体准确率还不如规则基线，但它的价值在**置信度门控**：
高置信子集 25/25 全对，和规则兜底组合后把准确率从 88.06% 提到 91.04%，
同时保持 100% 本地、零 API 成本、可入链回放。下一步应扩大真实治理线程标注集、
校准阈值，再决定是否开放 advisory 路由；不要把 `below_threshold` 或任何决策
输出当成事实/裁决。

## Advisory 端到端验证（隔离 8699，真实 Laya）

`FCODE_DECISION_MODE=advisory` 发送 `Verify the latest audit chain`：
`decision_result` 为 `selected=verify`、`confidence_bp=8216`、`threshold_bp=7000`、
`below_threshold=false`、`applied=true`；同线程 `chat_context.detail.decision_hint`
记录同一 hint（`probabilities_bp` 也为整数），答案仍由主模型生成且没有任何直接执行。
中文低置信样例（本机历史记录 5770bp）在 shadow 中
记录、在 advisory 中不注入提示，由主模型自行判断。唯一性/边界测试见
`tests/test_decisions_service.py` 的 `GovernanceAdvisoryTests`。
