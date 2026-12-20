# FCode 工程协作

FCode 将模型提议转化为受约束、可验证、可恢复的行动。用实际执行和独立证据判断任务完成度。仓库指引不能授予运行时权限。

## 接手时先定位

从仓库根目录运行以下只读检查，先看实际改动，再决定要做什么。

```sh
git status --short --branch
git log -1 --oneline
git diff --cached --stat
python3 -B flowcredit/scripts/check_baseline.py
```

- 阅读[项目首页](README.md)、[文档索引](flowcredit/docs/README.md)和[当前状态](flowcredit/docs/CURRENT_STATUS.md)。集成分支为 `main`。需要比较标签、远端或服务时，按[基线说明](flowcredit/docs/development-baseline.md)分别检查。工作区有改动会令脚本返回非零，先检查具体字段。相同版本号不能证明相同构建。
- 核心工程是 `flowcredit/` 中的 FCode，保留 `flowagent`、`flowaudit` 包名。独立金融项目另有仓库。两套 desktop 各有构建职责。`archive/` 保存历史与负面结果，排除在日常开发和 CI 之外。
- 先核对已暂存、未暂存和未跟踪文件。多人协作时查本机 `flowcredit/work/ACTIVE.md`，登记负责人、起点、写入范围与状态，重叠部分先协调。新签出可按需创建本机记录。保留他人修改，禁止用旧副本、整树恢复或清理命令覆盖工作区。
- `work/` 仅存本机状态、候选和证据。需要独立环境时使用仓库外的临时 Git worktree。复现未提交改动时逐项核对文件和摘要，新 worktree 默认只含提交内容。

## 沿事实来源定位改动

下表路径相对 `flowcredit/`。跨层修改要核对实时响应、持久记录与重放。

| 问题 | 首先检查 | 验收时观察 |
| --- | --- | --- |
| 对话、审批、停止 | `src/flowagent/chat*.py`、`viewer/console_post_chat.py`、[Chat](flowcredit/docs/chat.md) | 审批归属与单次消费、停止终态、磁盘副作用、重放 |
| Work 与工具 | `viewer/console_run_driver.py`、`src/flowagent/runtime/`、[Work](flowcredit/docs/work-mode.md) | 真实调用、资源账本、目标与独立验收 |
| 交付与预览 | `src/flowagent/delivery.py`、`viewer/server.py`、`viewer/app/`、`viewer/core/` | 历史终态、版本证据、当前文件、浏览器状态 |
| Governance | `src/flowaudit/`、[治理制度](flowcredit/GOVERNANCE.md)、[威胁模型](flowcredit/docs/threat-model.md) | 授权目标、发现依据、修复与独立复验 |

## 必须保持的行为

- 模型只能提议。宿主执行工具注册、参数、范围、权限和预算检查。模型不能自行授权、扩大预算或批准自身成功。应用层约束不能保证系统级隔离。
- 文件审批绑定实际预览和执行前置状态。预览失败或目标漂移时拒绝执行，失效批准不能成为后续授权。停止请求被接收不代表执行已结束。副作用未知时先对账，禁止盲目重试。
- 区分工具回执、运行终态、目标验收、文件一致性和独立验证。现场检查不改写历史。冲突证据要保留，无法判定时明确未知。截图只说明当时的界面。
- 不读取或打印私有密钥、真实配置和运行数据库。不改写事件链、冻结实验或隐藏测试来制造通过。付费调用、外部审计、权限变更、破坏性操作、服务切换和发布遵循用户授权。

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

## 交接与集成

- 记录起点、实际改动、验证命令、通过/失败/跳过数、未覆盖范围和下一步。区分离线脚本、真实模型、用户评估与部署验收。实验固定任务、分母、预算和失败分类，保留失败日志。
- 提交前按文件核对差异和新文件，排除配置、日志、数据库及本机记录。只提交本任务内容，保持可快进，禁止强推、重写历史或移动旧标签。版本号来自 `flowcredit/src/flowagent/__init__.py`。
- 分开报告本地提交、远端提交及其 CI、实际运行构建。按授权推送、切换服务和发布。结束时更新本机记录并释放写入范围。
