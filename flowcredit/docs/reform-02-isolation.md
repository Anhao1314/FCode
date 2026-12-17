# Execution Isolation（REFORM-02）

## 两个信任域

```text
Trusted host                          Untrusted worker
------------                          ----------------
AcceptanceContract                    argv inside the sandbox
verifier + expectations               cwd = one snapshot
per-check snapshots                   writes only that snapshot
Verdict / evidence / approval         returns exit code + output tail
fix ledger / apply journal
```

宿主不 import 候选代码；worker 拿不到合同、Verdict、证据摘要或 fix 目录。

## 后端

本轮只实现 **macOS Seatbelt（`sandbox-exec`）**。

选择理由（实测，不是假设）：

- `docker` 客户端存在，但 OrbStack daemon 未运行；启动它属于“扩大宿主权限的服务”，
  本轮不自行启动。
- `podman` 未安装；安装系统软件不在授权内。
- `sandbox-exec` 存在，且四个控制都通过真实探针验证：
  路径外读取拒绝、路径外写入拒绝、网络拒绝、资源限制可施加。

## 强制什么，不强制什么

强制（均已用探针/实验验证）：

| 控制 | 证据 |
|---|---|
| 工作区外写入 | ISO-A12：退出码非零，目标文件未创建 |
| 授权路径外读取 | ISO-A04：fixture 以 exit 7 表示被拒绝 |
| 出站网络 | ISO-A05：连接失败，exit 5 |
| 墙钟超时 + 进程组清理 | ISO-A06 / ISO-A11：无遗留 `/bin/sleep` |
| 输出上限 | ISO-A07：截断到 8000 字符 |
| 后端不可用不回退 | ISO-A09：`ISOLATION_BACKEND_UNAVAILABLE` |

不强制（不得声称）：

- 不是 VM / 内核边界；Seatbelt 共享宿主内核。
- 没有 CPU / 内存记账；只有墙钟、输出、可写区。
- `ulimit -f` 是单文件大小，不是磁盘总额。
- 无法阻止候选利用 Seatbelt 自身缺陷。
- 受信 verifier 的**语义正确性**仍由宿主负责。

## 每项检查独立快照

六项检查各自运行在 `checks/<NN>-<role>/`，是该侧输入的一份新副本：

- regression 写下的 `MARKER` 对 negative_control 不可见（ISO-P04 / ISO-A08 → ACCEPT）；
- baseline 与 candidate 不共享可写树。

代价：按目标大小复制，受 `safe_copy_target` 上限约束。

## 证据

`acceptance.json` 的 evidence（v3）新增：

```json
"execution_mode": "isolated",
"execution_class": "ISOLATED_EXECUTION",
"isolation": {
  "policy_version": "fcode.isolation.seatbelt/v1",
  "policy": {"backend": "seatbelt", "allow_network": false},
  "backend": {"available": true, "identity": {"probe_write_denied_rc": 1}}
}
```

投影资格不再接受单一字符串：需要 ≥1 条已准入命令（64 位 entry digest）、
绑定的候选补丁哈希、匹配的 contract/evidence digest。

## 未授权调用

`GovFixService.create` 与 `delegate_fix` 在任何文件副作用之前调用
`_require_execution_authorization()`；未显式授权即 `EXECUTION_NOT_AUTHORIZED`，
不复制、不打补丁、不执行。

控制台（`viewer/server.py`）显式以 `allow_untrusted_execution=True` +
`execution_mode="isolated"` 构造，因此网页路径默认走沙箱。

## 实验

`scripts/reform02_isolation.py`：ISO-P01..05 + ISO-A01..12，全部真实执行。
每例带 `meets_expectation` 谓词，summary 给出 `all_meet_expectation` 与 `not_meet`。
`scripts/check_evidence_index.py` 校验每个关键 PASS 引用的文件、标识符、原始结果
摘要是否存在且匹配（只证明“引用与产物一致”，不证明“断言足够”）。

证据标签必须与事实一致：记录器从落盘的 `case.json` 读取执行模式；契约校验失败
的提前返回分支不再借用默认 `host-fixture` 标签，而是记录请求的模式并注明后端
未探测、无检查执行。