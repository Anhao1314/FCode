# 目标驱动的交付与验收（Project Convergence 01）

**问题**：同一句用户需求「生成一个鹈鹕骑单车的视频」在历史运行中变成了不同的任务定义——
HTML 动画、录制页面、渲染脚本、GIF/MP4 脚本——而 Loop 只要写完 `report.md` 就可能宣告成功。
根因不是某一个工具缺失，而是**用户要求、模型选择的实现、最终产物与独立验收之间没有同一条契约**。

本模块把这条契约变成宿主可检查的事实，而不是提示词里的约定。

## 1. 什么是 Goal Contract

`src/flowagent/goal_contract.py` 从**用户原话**（Chat 委托时按最新有效用户指令解析，保留追问前的目标；
直接 Work 取 objective；确认卡被操作者显式改写时取改写后的目标）确定性推导：

```json
{
  "version": "fcode.goal-contract/v1",
  "statement": "生成一个鹈鹕骑单车的视频",
  "source": "user-goal",
  "deliverables": [
    {
      "id": "video",
      "kind": "video",
      "label": "视频",
      "path": "",
      "required": true,
      "extensions": ["mp4", "webm", "mov", "mkv", "avi", "m4v"],
      "acceptance": "host-probe"
    }
  ]
}
```

规则：

- 只在用户确实要求**最终成果**时生成契约；`修复视频播放 bug`、`创建一个视频播放器` 不会触发视频交付要求。
- 显式输出路径（`输出 out.mp4`、`生成 report.md`）成为该路径的必需交付物；参考/输入文件（`读取 data.csv`、`参考 template.html`）不算。
- 支持类别：视频、音频、图片、文档、数据文件、网页与显式命名文件；依据是通用的交付类型与格式，不含鹈鹕/Canvas/特定文件名判断。
- 契约在准入时冻结进 `task.binding.spec.goalContract`；`GeneralWorld` **不会**在运行后期重新从可变 objective 推导验收要求。
- 模型给出的执行目标（`fcode_action.goal`）不能收窄用户要求；确认卡里操作者显式改写的目标通过 `spec.userGoal` 覆盖旧对话要求。

用户说“继续”或“为什么出错”时沿用先前交付目标。“改成一张图片”替换目标，“再加一张封面”追加目标。明确撤销且无新交付物时，旧提案需要重新确认。这些规则只负责准入，既有运行的冻结契约与事件保持不变。

## 2. 宿主如何判断“真的交付了”

`src/flowagent/tools/general/artifact_probe.py` 直接检查工作区当前字节（不信任文件名或模型叙述）：

| 类别 | 宿主探针 |
| --- | --- |
| video | 容器头、原文件哈希、FFmpeg 解码、非黑画面与帧间变化 |
| audio | MP3/WAV/OGG/FLAC/AAC/M4A 文件头 |
| image | PNG/JPEG/GIF/WebP/BMP/SVG 文件头或 `<svg>` |
| document | 非空文本/Markdown，PDF `%PDF-`，DOCX `PK` 容器 |
| data | JSON 可解析、JSONL 首行 JSON、CSV/TSV 非空、XLSX/XLS 容器 |
| web | 非空 HTML 且含可解析页面标记 |
| file | 存在且非空 |

探针扫描的是实际工作区，不只看 `write_file`/`edit_file` 观察：模型写脚本后通过 `run_command` 生成的 `out.mp4` 同样会被找到并记录 `{path, bytes, sha256, format}`。
同名假文件（例如文本改名为 `.mp4`）状态是 `unverified`，不是通过。

### 0.3.9 视频抽样

宿主使用 `FCODE_FFMPEG` 或 PATH 中的 FFmpeg，通过本地文件解码原片，忽略封面和派生预览。每个文件最多 512 MiB、8 秒，每轮探测总时间预算 12 秒。对片头最多 360 帧取 96×54 亮度样本。至少解码两帧，峰值亮度须大于 19，最大相邻帧平均亮度差至少 0.05。探测前后 SHA-256 须一致。缺少解码器、超时、不可解码、近黑或静止均返回未通过，给下一轮具体原因。事件记录整数微单位的亮度差。

这项技术检查无法识别画面角色或剧情，不能证明整片无损。长静态片头、刻意的黑场或微弱运动可能需要人工复核。历史文件头证据在界面标为画面未验证，原始事件保持不变。

## 3. 完成门与缺口反馈

`GeneralWorld.verify_completion()` 在 Motion / Coding Contract 门之外增加目标门：

- 任一 required 交付物缺失或未通过探针 → 追加 `goal deliverable: ...` 违规；终态不能 succeeded。
- `Loop._succeed()` 将纯目标缺口转为 `GOAL_DELIVERABLE_MISSING` 失败；若只有目标缺口，先触发**有界续跑**：
  - 记录 `goal_repair_requested`（缺失项、已有产物、artifact 计数、尝试次数），把 `goal_feedback` 放进下一轮上下文；
  - 模型每轮还可在上下文看到实时 `goal_status`（required/verified/missing/artifacts）；
  - 产物有进展时允许较长的多步链路（渲染脚本 → 执行 → 校验）；同一产物状态连续停滞超过 `MAX_GOAL_STAGNANT_GAPS=2`、总尝试超过 `MAX_GOAL_REPAIRS=6`、预算/轮次耗尽时停止，返回 `GOAL_DELIVERABLE_MISSING`。
- 无法完成时**诚实失败**：失败事件、`task.failure` 与 trace 都带 `goal` 状态，保留工作区里的中间产物并明确标注“未验收为最终交付物”，不再把脚本/网页/报告当最终成果。
- 成功时 `terminal.result.goal` 绑定宿主探针证据（path、bytes、sha256、format），与 `file_state`、`obligations`、`semantic_truth` 分开呈现。

## 4. 模型可见性

- 每轮通用 context 增加 `goal_status`（仅当存在契约）；空契约任务字节保持不变。
- 被拒的完成尝试在下一轮携带 `goal_feedback`（缺失项 + 已有产物）。
- `general` / `general-fast` / `general-fast-native` 提示词证据规则第 3 条说明：`goal_status.satisfied=false` 或 `goal_feedback` 非空时不得把中间产物当最终结果，应继续产出或如实 `report_blocked`。
- 任务恢复时 `Loop.restore()` 从 `goal_repair_requested` 事件重建 `goal_feedback`，与 `context_compacted` 游标一样属于链上状态。

## 5. 产品呈现

- Chat 运行卡、Work 结果卡、失败卡和交付物卡都渲染宿主返回的 `goal`：
  - 已完成：逐项显示交付物、验证路径/大小/格式；
  - 未完成：显示缺少的必需交付物与工作区已有产物，并明确“未作为最终交付物”。
- `fcode_action` 新增 `open` 模式（模型按目标自主规划），默认仍是 `script` 兼容旧客户端；prompt 要求 `goal` 保留用户原始交付物、格式与关键约束。

## 6. 验收

- `tests/test_goal_contract.py`：历史视频需求、参考输入/产品名反例、显式路径、用户原话优先、确认卡改写、类别验证。
- `tests/test_goal_delivery.py`：真实容器探针、HTML/报告不冒充视频、缺口续跑成功后校验、耗尽后诚实失败与部分产物、显式路径、无契约任务语义不变、链恢复。
- `viewer/tests/goal-status.test.js`：未完成/已完成渲染与转义、Chat 镜像；`tests/test_config_convergence.py`：桌面/CLI 配置统一与旧配置合并。
