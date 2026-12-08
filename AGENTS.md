# AGENTS.md — FCode collaboration guidelines

目标：将模型提议转化为受约束、可验证、可恢复的行动。问题优先于预设实现，证据优先于完成声明。

## Repository boundaries

先读 [README](README.md)、[文档索引](flowcredit/docs/README.md) 和 [当前状态](flowcredit/docs/CURRENT_STATUS.md)，核对真实 commit 与工作区。当前运行主体为 `flowcredit/`，保留历史路径及 `flowagent` / `flowaudit` 包标识。根 desktop 与内部 desktop 有不同构建职责，不能直接合并。archive 是冻结的负结果，不参加当前 CI。

## Authority and evidence

- 模型可以提议，不可自行授权、扩大预算、执行越权操作或批准自身成功；工具调用必须经过注册、schema、范围、权限和预算门。
- 未知副作用不得盲目重试；恢复依赖真实事件、收据与对账。不得回写事件链、掩盖失败、放宽隐藏测试或用自报成功取代 verifier。
- 区分 Chat 收据、Runtime 终态、产物检查、独立验证、审批与真实任务成功。缺证据保持未知或阻塞；视觉输出只是观察。
- 审计与修复遵守 [治理制度](flowcredit/GOVERNANCE.md) 和 [威胁模型](flowcredit/docs/threat-model.md)；本文件不替代运行时操作员授权。
- 不修改历史实验工件或冻结原型来改善展示。评测分别报告 OFFLINE_SCRIPTED、LIVE_MODEL/ONLINE_MODEL、用户评估与部署验收；固定任务、分母、成本及失败类型。

## Development

保持已有本地改动，不读取或打印私有密钥、配置与运行数据库。未经独立授权不得付费调用、访问无授权审计目标、执行破坏性操作、改变生产服务或扩大 Computer Use 权限。应用层约束不等同 OS 沙箱。

从 `flowcredit/` 执行：
```bash
python3 scripts/check_docs.py
python3 -m unittest discover -s tests -q
node --test viewer/tests/*.test.js
python3 demo.py all
```

按影响范围选择验证；完整本地门见 `python3 scripts/gate.py`（浏览器依赖需另行配置）。不得将未跑的门标为通过。普通提交采用 fast-forward；禁止强推与历史改写。交付列出基线、实际变化、验证及剩余风险。
