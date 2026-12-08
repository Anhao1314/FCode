<div align="center">

# FCode

**Evidence-Native Agent Runtime**

Intelligence proposes. Evidence decides.

让模型提议，让主机验证，让人保留决定权。

[English](README.en.md) · [快速开始](#quick-start) · [架构与文档](flowcredit/docs/README.md) · [实验与证据](flowcredit/artifacts/README.md)

</div>

---

## 🎯 Why FCode?

模型说“完成了”，不代表工作真的完成。

FCode 研究如何将模型的推理能力转化为受约束、可恢复、可检查的真实行动。它以本地优先的 Agent Runtime 为核心，把任务、授权、预算、工具执行、验证与恢复连接起来。

项目源于缺陷修复验收（FixAccept），现已扩展为通用执行内核与 Work、Governance、Audit 工作台。金融研究只是参考领域，不是系统的唯一用途。

## 🧠 Architecture

```text
User goal
   ├─ Chat → Answer + receipt
   └─ Work → Model proposal
                  ↓
         Host gates: schema / scope / permission / budget / approval
                  ↓
              Tool execution
                  ↓
        Artifact checks / independent verifier
                  ├─ PASS → result + evidence
                  └─ FAIL → bounded repair / honest stop
```

| Layer | Responsibility |
| --- | --- |
| Model | 理解目标、探索路径、提出动作 |
| Runtime | 计划、权限、预算、审批、工具调度与恢复 |
| Capability | 类型化产物契约、阶段门、有界修复与回滚 |
| Evidence | SQLite 事件、哈希链、签名收据、轨迹与独立复核 |
| Human | 授权、拒绝、停止、复核与关键裁决 |

并非每条 Chat 回答都有领域 verifier，也并非所有 Work 任务都能被完全独立验证。完成状态应以对应契约和可用证据为准。

## ⚙️ Capabilities

| 能力 | 说明 |
| --- | --- |
| [Chat & Work](flowcredit/docs/work-mode.md) | 区分问答与执行，实时线程、项目、审批与交付 |
| [Coding](flowcredit/docs/work-coding-benchmark.md) | 工作区契约、隐藏测试、有界验证修复 |
| [Memory](flowcredit/docs/context-management.md) | 事件重建、上下文压缩与授权记忆 |
| [Capability Runtime](flowcredit/docs/capabilities.md) | typed capability、产物驱动阶段、修复票据与最佳 revision |
| [Governance & Audit](flowcredit/docs/audit-methodology.md) | 证据账本、规则、受限重放与独立裁决 |
| [Computer Use](flowcredit/docs/computer-use.md) · [Vision](flowcredit/docs/vision.md) | 显式授权的桌面/浏览器操作和视觉观察，默认关闭 |
| [Providers](flowcredit/docs/openai-compat.md) | mock、本地及 OpenAI 兼容模型；[Kimi](flowcredit/docs/kimi.md) / [DeepSeek](flowcredit/docs/deepseek.md) |

[真实界面截图与历史演示](flowcredit/docs/showcase/README.md) · [能力图谱](flowcredit/docs/capability-map.md)

<a id="quick-start"></a>
## 🚀 Quick start

Python 3.11+。离线演示仅使用标准库，无需 API key。

```bash
git clone https://github.com/Anhao1314/FCode.git
cd FCode/flowcredit
python3 demo.py all
python3 viewer/server.py --repo . --port 8642
```

打开 [本地 Work 控制台](http://127.0.0.1:8642/)。在同一项目目录可运行：

```bash
python3 audit.py audit fixtures/demo-target
```

审计台位于 `#/audit`；授权制品可使用 `--adapter rea`，见 [REA 集成](flowcredit/docs/integration-rea.md)。桌面构建见 [桌面入口](desktop/README.md)。在线模型、浏览器自动化与桌面能力需额外配置或依赖，不属于零依赖离线承诺。

## 🔬 Evidence & evaluation

以下是已提交的历史 **OFFLINE_SCRIPTED** Runtime 基准，不是本次重新运行，也不是真实模型通过率。

| 指标 | 归档结果 |
| --- | ---: |
| 预设案例符合预期 | 19/19 |
| 独立 verifier 通过 | 18/19 |
| SIGKILL 恢复 | 3/3 |
| 未知结果安全处理 | 3/3 |
| 非篡改链回放等价 | 18/18 |
| 越权 / 重复副作用 | 0 / 0 |

一个预置错误交付被 verifier 拒绝，保留在 19 个案例的分母中。原始 [summary.json](flowcredit/artifacts/runtime-benchmark/latest/summary.json) 与 [manifest](flowcredit/artifacts/runtime-benchmark/latest/run_manifest.json) 记录了实际被测版本。

| 评测层 | 入口 |
| --- | --- |
| Runtime 治理与恢复 | [19 项任务](flowcredit/docs/runtime-benchmark.md) |
| 通用任务能力 | [27 项任务](flowcredit/docs/general-benchmark.md) |
| 编码任务能力 | [12 项隐藏测试任务](flowcredit/docs/work-coding-benchmark.md) |
| 工程回归 | [GitHub Actions](https://github.com/Anhao1314/FCode/actions) |

后两类任务集的规模不等于模型通过数。真实模型效果必须按 provider、预算、任务、verifier 与执行类别单独报告。

## 📂 Repository

| Path | Role |
| --- | --- |
| [flowcredit/](flowcredit/README.md) | 当前可运行的 FCode 项目（历史目录名） |
| [src/flowagent/](flowcredit/src/flowagent/README.md) | 通用 Agent Runtime、Provider、工具、记忆、评测 |
| [src/flowaudit/](flowcredit/src/flowaudit/README.md) | 审计领域、规则、证据与复核 |
| [viewer/](flowcredit/viewer/README.md) | Chat / Work / Governance / Audit |
| [desktop/](desktop/README.md) | 根目录 CI 打包入口与内部开发构建说明 |
| [tests/](flowcredit/tests/README.md) · [scripts/](flowcredit/scripts/README.md) | 测试与工程验证 |
| [artifacts/](flowcredit/artifacts/README.md) · [labs/](flowcredit/labs/README.md) · [sft/](flowcredit/sft/README.md) | 实验证据与探索 |
| [docs/](flowcredit/docs/README.md) | 统一技术文档中心 |
| [archive/](archive/README.md) | 冻结 Node.js 原型与 NO_GO 负结果 |

`flowcredit/` 是本仓库历史路径，与独立经济研究项目 FlowCredit 不同。Python 包名仍为 `flowagent`、`flowaudit`，保留运行兼容性。

## 🧭 Boundaries

FCode 以单 Agent Runtime 为主；实验性多 Agent 不等于生产级集群。应用层工具门控不构成操作系统级沙箱；恢复不覆盖任意外部副作用。视觉观察不是最终裁决，Computer Use 仅在明确授权的范围内工作。工程测试通过不能替代真实模型或用户效果评估。

---

<div align="center">

**If it cannot be verified, it is not done.**

[Apache-2.0](LICENSE) · [Agent guidelines](AGENTS.md) · [Contributing](CONTRIBUTING.md)

独立开源研究项目，非第三方模型厂商官方产品。

</div>
