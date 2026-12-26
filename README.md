<p align="center">
  <img src=".github/assets/fcode.svg" width="100%" alt="FCode · 本地优先的 Agent 运行时。两次写入 answer.txt，只有内容正确的一次通过验收。" />
</p>

<p align="center">
  <strong>在本机运行 Agent，控制修改范围，验证交付结果。</strong>
</p>

<p align="center">
  <a href="README.en.md">English</a> · <a href="#快速开始">快速开始</a> · <a href="flowcredit/docs/showcase/README.md">界面</a> · <a href="flowcredit/docs/README.md">文档</a>
</p>

[FCode v1.0.0 更新说明](flowcredit/docs/CHANGELOG.md) · [下载桌面版](https://github.com/Anhao1314/FCode/releases/tag/v1.0.0)

## 两次写入，一次通过验收

任务要求把 `release=verified` 写进 `answer.txt`。两次离线运行的状态都是 `succeeded`。独立验收器打开文件，检查里面究竟写了什么。

| 实际写入（查看差异） | 独立验收 |
| --- | --- |
| [`release=verified`](flowcredit/artifacts/runtime-benchmark/latest/tasks/single-file-modify/workspace.diff) | ✅ [通过](flowcredit/artifacts/runtime-benchmark/latest/tasks/single-file-modify/verifier.json) |
| [`release=wrong`](flowcredit/artifacts/runtime-benchmark/latest/tasks/model-success-verifier-reject/workspace.diff) | ❌ [拒绝](flowcredit/artifacts/runtime-benchmark/latest/tasks/model-success-verifier-reject/verifier.json) |

**写入回执能证明动作发生了。内容是否符合要求，还要看验收条件。** 第二个案例故意写错，用来检查模型声称完成时，验收器能否发现错误。

## 快速开始

使用 Python 3.11+。以下示例只用标准库，克隆后可离线运行，无需 API 密钥。命令适用于 macOS 和 Linux。

```bash
git clone https://github.com/Anhao1314/FCode.git
cd FCode/flowcredit
python3 demo.py crash --fast
```

这次演示会中断一项任务，再从已保存的事件恢复。看到 **`NO REPEAT`** 后，检查末尾的调用轮次和轨迹自检结果。

<details>
<summary><strong>复现首页的两次写入</strong></summary>

在同一目录执行。每次都使用新的临时目录，保留以往结果。

```bash
out="$(mktemp -d)"
PYTHONPATH=src python3 -m flowagent.benchmark --output "$out" \
  --task single-file-modify --task model-success-verifier-reject
cat "$out/summary.md"
```

两行的 `Runtime` 都是 `succeeded`，`Verifier` 分别为 `True` 和 `False`。两行的 `Expected verdict` 都是 `True`，因为第二次拒绝符合预期。

</details>

<details>
<summary><strong>打开本地工作台，或审计示例项目</strong></summary>

在 `flowcredit/` 启动服务。若端口已占用，请换用空闲端口。

```bash
python3 scripts/start_fcode.py
```

打开 [工作台](http://127.0.0.1:8683/) 或 [审计台](http://127.0.0.1:8683/#/audit)。1.0.0 支持分段回看工具调用和模型提供的思考文字，可在对话中审批写入、查看文件回执。体验结束后按 Ctrl+C 停止服务。

也可以直接在命令行审计仓库自带的示例。

```bash
python3 audit.py audit fixtures/demo-target
```

已有授权制品可使用 [REA 适配器](flowcredit/docs/integration-rea.md)（`--adapter rea`）。接入模型请查看 [Provider 配置](flowcredit/docs/openai-compat.md)、[DeepSeek](flowcredit/docs/deepseek.md) 或 [Kimi](flowcredit/docs/kimi.md)。

</details>

## 一项任务如何执行

假设你希望 Agent 修复一个失败的测试，同时保留原有测试文件。你可以用编码任务契约限制可写路径，让宿主执行检查，再根据实际差异决定是否接受修改。

| 阶段 | FCode 做什么 | 你可以检查什么 |
| --- | --- | --- |
| [Chat 与 Work](flowcredit/docs/work-mode.md) | 问答留在对话里，执行任务进入运行线程 | 目标、项目目录、计划与时间线 |
| [工具与权限](flowcredit/docs/threat-model.md) | 模型提出动作，宿主检查参数、范围、预算和审批 | 请求了什么权限，哪些动作被阻止 |
| [编码与验证](flowcredit/docs/work-coding-benchmark.md) | 在配置了检查的任务中执行验证，允许在限额内修复 | 文件差异、退出码和失败原因 |
| [恢复与复核](flowcredit/docs/runtime-benchmark.md) | 从事件和回执恢复进度，副作用未知时先对账 | 哪一步已执行，哪些结果仍未知 |

[Governance](flowcredit/GOVERNANCE.md) 管理问题复核和修复裁决。[Audit](flowcredit/docs/audit-methodology.md) 将发现关联到规则与证据。普通对话和部分任务没有专用验收器，阅读结果时应先确认实际执行了哪些检查。

## 如何读实验结果

下表汇总了[历史基准结果](flowcredit/artifacts/runtime-benchmark/latest/summary.md)，被测版本见[运行清单](flowcredit/artifacts/runtime-benchmark/latest/run_manifest.json)（`71ffadf`）。这组 **OFFLINE_SCRIPTED** 实验由脚本提供动作，运行时真实执行工具。它衡量执行机制的行为，无法据此推算在线模型的编程成功率。

| 检查 | 结果 | 含义 |
| --- | ---: | --- |
| 案例符合预期 | **19/19** | 包括应当拒绝的操作和错误交付 |
| 独立验收通过 | **18/19** | 首页的错误写入保留在分母中 |
| 进程被强制终止后恢复 | **3/3** | 覆盖工具调用前、写入后和结果提交后三个中断点 |
| 未知结果处理 | **3/3** | 对结果不明的操作没有盲目重发 |

[原始数据](flowcredit/artifacts/runtime-benchmark/latest/summary.json) · [通用任务集](flowcredit/docs/general-benchmark.md) · [编码任务集](flowcredit/docs/work-coding-benchmark.md)

## 从哪里读源码

- **执行内核**　[flowagent](flowcredit/src/flowagent/README.md) · [架构](flowcredit/docs/architecture.md) · [上下文与记忆](flowcredit/docs/context-management.md) · [产物验证](flowcredit/docs/capabilities.md)
- **应用与审计**　[Web 工作台](flowcredit/viewer/README.md) · [桌面构建](desktop/README.md) · [flowaudit](flowcredit/src/flowaudit/README.md)
- **实验与贡献**　[测试](flowcredit/tests/README.md) · [实验室](flowcredit/labs/README.md) · [训练资产](flowcredit/sft/README.md) · [贡献指南](CONTRIBUTING.md)

[`flowcredit/`](flowcredit/README.md) 是 FCode 沿用的工程目录，与独立的 FlowCredit 金融项目分开维护。

> **使用边界**　FCode 以单 Agent 为主。应用层权限检查无法替代操作系统沙箱，事件恢复也无法撤销任意外部操作。[桌面操作](flowcredit/docs/computer-use.md) 需明确授权，[视觉观察](flowcredit/docs/vision.md) 只提供参考。

---

[Apache 2.0](LICENSE) · [CI](https://github.com/Anhao1314/FCode/actions) · [协作约定](AGENTS.md) · [历史原型](archive/README.md) · [提交问题](https://github.com/Anhao1314/FCode/issues)
