# FCode 开发基线 BASE-04

日常开发使用仓库根目录的 `main`，核心代码位于 `flowcredit/`。复现 [1.0.0](CHANGELOG.md) 使用标签 `v1.0.0`。主线后续可以前进，历史标签保持不变。版本号相同也要核对提交和工作区。

BASE-03 在本地 `work/development-baselines/BASE-03/` 留存独立开发快照、恢复验证记录与清单；BASE-02、BASE-01 及其历史标签保持原样，仅供对照。

在仓库根目录运行以下命令。第一条离线检查当前提交和工作区，第二条再核对标签、远端主线与本机服务。开始新开发后，标签或远端落后属于预期差异，可按需要单独指定参数。

```bash
python3 -B flowcredit/scripts/check_baseline.py
python3 -B flowcredit/scripts/check_baseline.py --ref v1.0.0 --remote --port 8683
```

退出码 0 表示请求的检查均通过。服务检查比较启动时记录的工作区路径、运行内核、HTTP 服务、前端和审计程序摘要。摘要绑定本机路径，不能跨目录直接比较。测试结果需另查对应提交的 CI 和本地记录。

## 开发与研究

- 每项工作记录起始提交和涉及文件。需要并行隔离时使用仓库外的临时 Git worktree，避免从历史候选目录启动或复制整个项目。
- 测试使用临时 HOME、独立的状态目录和空闲端口。保留现有日常状态，勿把配置、对话、账本、实验原始数据或凭据加入提交。
- 以 Git 提交和标签复现交付版本。BASE-01 仅供历史对照。05R 和上下文热修经过后续产品集成，补缺前先检查现行实现与回归用例。
- 恢复实验时保留原快照，另建目录。原始快照和日志只在创建它们的设备上可用。

## 协作指引与快照

仓库根目录的 [AGENTS.md](../../AGENTS.md) 是协作入口。运行 `python3 -B flowcredit/scripts/check_docs.py` 可检查文档链接，并用运行时读取器确认指引能完整加载。详细操作流程放在对应文档，避免超过单文件上下文限制。

当前脚本创建的开发快照收录根目录 `AGENTS.md`，排除本机分工记录和工作区状态。旧快照保持原始内容，可能缺少这份指引。复核历史版本时按原清单核对摘要并恢复，另行查阅相应提交的协作规则。

从 BASE-03A 起，快照包含根目录贡献指引、英文首页，以及首页引用的两个归档索引和七个公开基准样例文件。后两类按文件路径逐一列入。其他运行证据和本地状态不随包分发。恢复到新目录后，从恢复树运行 `python3 -B flowcredit/scripts/check_docs.py`，再运行关键回归，分别检查内容完整性与可用性。

## 历史快照 BASE-01

唯一主开发树为仓库根目录，运行项目在 `flowcredit/`。BASE-01 固定 2026-12-13 主树的磁盘内容，包含在途源码与测试。Git 的父提交只能说明起点。当前服务版本、研究候选、上线资格各自独立。

## 核验和恢复

在主仓库的 `flowcredit/` 下运行。使用 Python 3.11 以上版本。核对原始 BASE-01 的 SHA-256 `01ecf9dab2b6cb525ba157bd6991caf8d1d9e4d7e54f2b58e12e6fc4993ee8ba`，再把它填入环境变量 `PIN`。本地留存的 `SHA256SUMS` 可用于复核。

```sh
D=work/development-baselines/BASE-01
S=scripts/development_baseline.py
python3 -B "$S" verify "$D/source.zip" "${PIN:?请先设置 PIN}"
python3 -B "$S" compare "$D/source.zip" "$PIN"
python3 -B "$S" restore "$D/source.zip" "$PIN" "$D/review"
```

`verify` 校验归档和每个文件。主树后续开发不影响它。`compare` 比对当前主树与封存内容的新增、移除、改动（含执行位），有差异返回 1。恢复时选一个不存在的目录，父目录需已存在且使用物理路径。恢复目录只含源码，进入其中的 `flowcredit/` 后再运行测试。测试使用临时 HOME、FCODE_CONFIG_DIR 和 FCODE_RUNS_DIR。保留主服务和真实配置。

维护者需要另存新版本时，可用 `python3 -B scripts/development_baseline.py capture 新目录/source.zip`。目录应在源码范围之外且已存在。核实输出摘要、恢复和测试结果后再由负责人更新基线指针，保留旧版。

## 范围与研究候选

- 清单来自 Git 跟踪文件和未忽略的新文件。收录开发目录中允许的源码、测试、固定样例、配置示例、依赖和锁文件、文档、桌面端、站点和 CI，保留可执行位。另带文档引用的 DR06 历史补丁。具体路径及摘要见压缩包内的 `manifest.json`。
- 不恢复 Git 历史或暂存区、协作账本、原型归档、基准运行产物、数据库、模型配置、依赖安装目录及整套研究副本。路径筛选无法识别写进源码的敏感内容。归档只在本机留存，不随 Git 分发。
- `candidates.json` 给出本次研究目录索引和源码差异。仅比较同口径路径。候选缺失文件可能来自裁剪，不能直接据此删除主树内容。Governance R5、认知 R2-B 和 Coding 05C 分别保留，集成前逐项审查交集并在隔离副本复测。
- 同目录 `validation.md` 记录本轮实际验证。恢复出的快照和项目克隆不自带本机证据目录。
