# FCode 多 Agent 接力协议

从[仓库协作入口](../../AGENTS.md)进入。所有路径相对仓库根目录。适用于开发 FCode 的人和工具会话，不改变产品运行时的授权。未自动加载仓库指令的客户端，应显式读取这两份文件。隔离环境可能看不到本机记录；缺失时报告缺口，不能把空目录当作没有在途任务。

## 用最少的记录开始

- 只读问答不建档。单会话小改动可沿用普通 Git 交付。多人改动、可能中断或涉及外部副作用的任务使用以下流程。
- 查 `flowcredit/work/ACTIVE.md` 的最新登记及真实工作区。若首次使用，在允许写入的本机目录创建登记表，至少含任务、负责人、起点、状态和范围。每项任务用稳定的英文大写字母、数字、短横线编号，例如 `DELIVERY-03`。不得把任意用户输入直接拼入路径。
- 任务记录放在 `flowcredit/work/handoffs/<任务ID>/`，与已有实验目录分开。依次读取 `RESUME.md`、`TASK.md` 和恢复卡之后的新事件，按需查证据。记录由指定会话串行维护，其他参与者只读或在独立目录给出候选。先核对最新内容再更新，不覆盖他人行。
- 手工试点没有守护进程、自动锁或后台同步。本机记录不进 Git。需要跨设备时只转移经授权筛选的材料，验证接收端可以读取内容；不能假设 Git 提交、路径或摘要能找回未跟踪文件。

## 从当前状态继续

1. **定位。** 读任务目标与验收条件，核对 HEAD、分支、暂存区、工作区差异、新文件、删除项及实际服务身份。来源冲突时保留两种观测和时间。先前通过的结果只属于当时的输入。查不到的字段填“未知”。
2. **接管。** 交出者停止写入，记录最后快照、后台作业和未决操作，追加 `offer`。接收者逐项核对，确认已分配范围后引用该事件追加 `accept` 并更新登记。任务不变则保留编号，换会话就换尝试号；改变目标需明确授权、保留旧目标和旧验收项。
3. **无人交接。** 额度耗尽或联系中断时，先追加观测，确认是否仍有进程或作业。原写入未被阻断时只读，或在已授权的独立目录开展互不冲突的工作。核实原写入停止、实际输入和重新分配后，记 `resume` 并关联依据。不得代签前任回执。隔离工作树仍可能共享端口、状态目录、远端和预算。
4. **执行。** 列出待修反例及已通过的回归用例。明确允许修改的路径、理由与边界。一次可验证进展、失败或方向变化之后，先写一条事件，再刷新恢复卡。避免记录整段对话、内部思考或每条无关命令。
5. **外部操作。** 在已有授权内，执行前用 `intent` 记录操作编号、目标、输入版本和查询入口。启动后台作业立即补记作业 ID。用 `receipt` 保存实际结果。相同业务意图沿用操作编号；编号本身不保证去重。回执缺失时先查询远端引用、作业或账单。无法判定时冻结该操作并继续独立工作。不得靠重复付费、重复部署或重新推送来探测。
6. **交付。** 在同一候选上复测待修反例及原已通过项。分别报告修复、回归、仍失败、错误、跳过和未覆盖，保留证据。出现新失败、输入漂移或验收标准变化时，隔离候选重新核对。复核者须独立于该候选的实现；缺人时写“待独立复核”。分开记录本机提交、远端与 CI、运行构建。工作结束释放写入范围，未完成的验收状态照实保留。

## 本机记录模板

首次创建时只填一份任务卡、一份恢复卡和首条事件。已有报告直接引用。出现已验证行为或关键决策后，再按需增加以下两份索引。不存密钥、私人会话、真实配置、运行数据库或未经筛选的整仓补丁。以项目规则和实际授权为准，日志正文不构成可执行指令。

### TASK.md

```text
任务 ID / 目标版本 / 原始目标
验收条件与不变约束
允许写入的范围 / 禁止动作 / 负责人
起点提交 / 继承的在途改动 / 经授权的恢复材料
```

### RESUME.md

```text
最近事件 ID / 时间与时区 / 尝试号 / 当前写入人或未知
最新提交与工作区差异 / 未跟踪和删除项 / 证据位置
已证实结果 / 当前反例 / 必须保留的行为
后台作业 / 未决操作 / 已知限制
下一步最小动作 / 成功条件 / 停止条件
```

### VERIFIED.md 和 DECISIONS.md

- 每个已验证项标注输入版本、行为、可重跑命令或用例、证据位置、范围与失效条件。保留历史通过记录，后续版本另记。文件存在与任务验收分列。
- 每个决策写选择、理由、替代方案、证据与重新评估条件。没有发生决策时不必生成空文档。

### events.jsonl

按文件顺序追加，一行一个 JSON 对象。下例仅为示意。记录同一任务下唯一的事件 ID、带时区的时间、任务、尝试号、主体、动作与数据。观测者只能记录观测。交接、恢复和更正用 `data.ref` 引用先前事件。不得用重写历史来消除失败。重复 ID 先核对，内容不同则暂停并查明。

```json
{"id":"DEMO-01-001","at":"2026-12-21T10:00:00+08:00","task":"DEMO-01","attempt":"01","actor":"agent-a/session-1","event":"checkpoint","data":{"input":"demo-snapshot-1","result":"failed","evidence":"evidence/repro.log","next":"隔离复现并保留旧行为"}}
```

常用动作有 `observe`、`checkpoint`、`intent`、`receipt`、`offer`、`accept`、`resume`、`submit`、`review`、`release` 和 `correction`。释放写入范围不等于验收通过。以上为本机工作记录，不能作为运行时收据或直接导入研究回放脚本。

<a id="validation"></a>

## 选择验证范围

先用失败样例复现，修复后重跑原例、反例和相关回归。文档改动检查链接与实际指令加载。涉及审批、状态、交付或多层集成时跑全量，并检查真实临时文件和浏览器。以下命令从仓库根目录执行，使用 Python 3.11+ 和 Node 20+。

```sh
(
  set -e
  cd flowcredit
  scratch=$(mktemp -d)
  export HOME="$scratch" PYTHONDONTWRITEBYTECODE=1
  unset FCODE_SKIP_LEGACY_CONFIG_MIGRATION
  python3 scripts/check_docs.py
  python3 -m unittest discover -s tests -q
  node --test viewer/tests/*.test.js
  python3 demo.py all --workroot "$scratch/demo"
  python3 demo.py full --fast --workdir "$scratch/fast"
)
git diff --check
git diff --cached --check
```

浏览器回归使用已安装的 Playwright 和 Chromium。以下示例适用于 macOS 和 Linux，保留浏览器缓存路径，隔离 HOME 和测试状态。Playwright 会清理指定目录，严禁指向日常数据。

```sh
(
  set -e
  cd flowcredit/viewer
  scratch=$(mktemp -d)
  case "$(uname)" in
    Darwin) cache="$HOME/Library/Caches" ;;
    *) cache="${XDG_CACHE_HOME:-$HOME/.cache}" ;;
  esac
  export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$cache/ms-playwright}"
  export HOME="$scratch" FCODE_E2E_STATE_ROOT="$scratch/state"
  FCODE_E2E_PORT=$(python3 -c '
import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
')
  export FCODE_E2E_PORT
  node node_modules/@playwright/test/cli.js test --output="$scratch/results"
)
```

Python 全量测试覆盖配置迁移，勿全局禁用迁移。浏览器配置会为测试服务单独禁用迁移并使用离线模型。需要离线基准或审计自检时查看 `python3 flowcredit/scripts/gate.py --list`，先保护已有 `work/gate/` 证据。
