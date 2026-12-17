"""子代理编排的纯逻辑层（console 侧）。

治理不变量在这里落地，RunDriver 的 `_spawn_channel` 只做接线：
- 深度硬限 1：子代理不能再 spawn（parent_run_id 已存在的运行拒绝）；
- 数量硬顶 4：乘数是审批卡上明示的承诺；
- 目标是一句话而不是一篇文章（≤600 字），空列表显式拒绝；
- 触发超时把未完成的子运行如实标为 stopped(timeout)，不伪造成功。

S2b 写入子代理（隔离拷贝 + 显式应用）：
- 写子代理拿父工作区的**拷贝**（零共享），改完的文件对父不可见；
- 播种时写基线哈希快照；父要用 `apply_child_changes` 显式应用（write
  effect → 审批），逐文件做冲突检测——父在等待期间改过同一文件即拒绝；
- 删除不自动应用（v1 保守），只报告。

等待/收集循环与墙钟解耦（sleep/now 可注入），单元测试用假时钟覆盖。
"""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from flowagent.core.contracts import AgentError
from flowagent.core.store import TaskStore
from flowagent.runtime.budget import (
    FAMILY_BUDGET_EXCEEDED,
    Budget,
    BudgetLimits,
    open_provider_requests,
    replay_limits,
)

MAX_CHILDREN = 4
MAX_OBJECTIVE_CHARS = 600
#: 阻塞 join 的总上限。超过即请求停止未完成的子运行并如实汇报。
JOIN_TIMEOUT_SECONDS = 600.0
#: 非阻塞模式下一次 join 等待的上限（工具参数另有更小的封底）。
JOIN_WAIT_MAX_SECONDS = 600.0
#: 触发超时后，给子运行响应 stop 请求的宽限。
STOP_GRACE_SECONDS = 30.0
POLL_SECONDS = 2.0

TERMINAL_STATUSES = ("succeeded", "failed", "denied", "stopped", "error")


#: 写扇出的数量硬顶——写入比只读贵，乘数承诺更严。
MAX_WRITE_CHILDREN = 3
#: 应用改动的封底。
MAX_APPLY_FILES = 20
MAX_APPLY_BYTES = 2_000_000
#: 子工作区拷贝的文件数上限（防止拷进巨型目录）。
MAX_SEED_FILES = 2_000

#: 子代理模板里能启动进程的工具。派生它们就是派生 shell 权限——子代理以免
#: 逐条审批的模式运行，所以这件事必须写在 spawn 审批卡上，且不得超过父运行
#: 自己拥有的工具（派生不是提权通道）。
SHELL_TOOLS = frozenset({"terminal", "run_command", "job_control"})
READONLY_CHILD_TEMPLATE = "general-subagent"
WRITER_CHILD_TEMPLATE = "general-subagent-writer"


def child_shell_excess(parent_tools, child_tools) -> set:
    """子代理拿到、而父运行自己没有的命令类工具。非空即拒绝派生。"""
    parent = set(parent_tools or ())
    return {tool for tool in set(child_tools or ()) & SHELL_TOOLS if tool not in parent}


def spawn_approval_preview(arguments: dict[str, Any], scenarios) -> dict[str, Any]:
    """spawn 审批卡的事实：派出几个、能否写、将拥有哪些命令类工具、是否免逐条审批。

    ``scenarios`` 是场景表（``{key: Scenario}``）；查不到子模板时按"未知"如实写，
    不猜。
    """
    objectives = arguments.get("objectives") or []
    write_access = bool(arguments.get("write_access"))
    template = WRITER_CHILD_TEMPLATE if write_access else READONLY_CHILD_TEMPLATE
    scenario = (scenarios or {}).get(template)
    tools = set(getattr(scenario, "allowed_tools", ()) or ())
    return {
        "children": len(objectives) if isinstance(objectives, list) else 0,
        "write_access": write_access,
        "child_template": template,
        "child_shell": sorted(tools & SHELL_TOOLS) if scenario is not None else None,
        "child_approval": "off",
        "note": "子代理在各自的工作区副本里免逐条审批运行；以上是它们将拥有的命令类工具",
    }


def snapshot_hashes(root: Path) -> dict[str, str]:
    """{相对路径: sha256}；跳过 .git、隐藏元数据与依赖链接。超限直接拒绝。

    依赖目录（node_modules / .venv / venv）是符号链接，指向操作员自己装好的
    包：它们不是子代理的改动，不参与基线比对，也不进 apply 的候选集。
    """
    root = Path(root)
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    from flowagent.tools.general.project import DEPENDENCY_DIRS

    for path in sorted(root.rglob("*")):
        if path.is_symlink() and path.name in DEPENDENCY_DIRS:
            continue
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(".git/") or "/.git/" in rel or path.name == ".DS_Store":
            continue
        if len(out) >= MAX_SEED_FILES:
            raise ValueError(f"工作区文件超过 {MAX_SEED_FILES} 个，拒绝拷贝")
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def snapshot_hashes_single(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def diff_snapshot(baseline: dict[str, str], current: dict[str, str]) -> dict[str, list[str]]:
    """基线 vs 当前：modified / added / deleted。"""
    modified = [rel for rel, digest in current.items()
                if rel in baseline and baseline[rel] != digest]
    added = [rel for rel in current if rel not in baseline]
    deleted = [rel for rel in baseline if rel not in current]
    return {"modified": sorted(modified), "added": sorted(added), "deleted": sorted(deleted)}


def normalize_spawn_request(
    objectives: list[Any], parent_run_id: str | None
) -> list[str]:
    """校验并规整一次 spawn 请求；违规抛 ValueError（HTTP 层转 400）。"""
    if parent_run_id:
        raise ValueError(
            "子代理不能再派生（深度硬限 1）——递归编排是 v1 明确不做的"
        )
    cleaned: list[str] = []
    for raw in objectives or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if len(text) > MAX_OBJECTIVE_CHARS:
            raise ValueError(f"子任务目标最长 {MAX_OBJECTIVE_CHARS} 字")
        if text not in cleaned:
            cleaned.append(text)
    if not cleaned:
        raise ValueError("至少需要一个子任务目标")
    if len(cleaned) > MAX_CHILDREN:
        raise ValueError(f"一次最多派生 {MAX_CHILDREN} 个子代理（审批卡上的乘数承诺）")
    return cleaned


def wait_for_children(
    children: list[dict[str, Any]],
    *,
    get_state: Callable[[str], dict[str, Any]],
    deadline_monotonic: float,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.monotonic,
    request_stop: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """阻塞至全部子运行终态或超时；返回 {timed_out, states}。

    ``get_state(run_id)`` 返回 {finished: bool, status: str, rounds: int}；
    超时路径先对未完成的子运行发起 stop（宽限期内再等），然后如实记账。
    """
    states: dict[str, dict[str, Any]] = {}
    timed_out = False
    while True:
        all_done = True
        for child in children:
            run_id = child["run_id"]
            state = states.get(run_id)
            if state and state.get("finished"):
                continue
            state = get_state(run_id)
            states[run_id] = state
            if not state.get("finished"):
                all_done = False
        if all_done:
            return {"timed_out": False, "states": states}
        if now() >= deadline_monotonic:
            timed_out = True
            break
        sleep(POLL_SECONDS)
    if timed_out:
        grace_end = now() + STOP_GRACE_SECONDS
        for child in children:
            state = states.get(child["run_id"]) or {}
            if not state.get("finished") and request_stop is not None:
                try:
                    request_stop(child["run_id"])
                except Exception:  # noqa: BLE001 — stop 失败如实记账即可
                    pass
        while now() < grace_end:
            pending = False
            for child in children:
                state = get_state(child["run_id"])
                states[child["run_id"]] = state
                if not state.get("finished"):
                    pending = True
            if not pending:
                break
            sleep(min(0.5, max(0.1, grace_end - now())))
        for child in children:
            state = states.setdefault(child["run_id"], {})
            if not state.get("finished"):
                state["status"] = "stopped"
                state["note"] = "join 超时，已请求停止"
    return {"timed_out": timed_out, "states": states}


def build_child_digest(
    *,
    objective: str,
    run_id: str,
    state: dict[str, Any],
    files: list[str],
    summary: str,
) -> dict[str, Any]:
    """单个子代理的回传摘要：结构固定，长度有顶。"""
    status = state.get("status") or "unknown"
    return {
        "run_id": run_id,
        "objective": objective[:MAX_OBJECTIVE_CHARS],
        "status": status,
        "rounds": state.get("rounds"),
        "files": [str(f) for f in files][:20],
        "summary": str(summary or "").strip()[:600] or "（子代理未产出可读摘要）",
    }


#: 子代理每个子运行的预算硬顶——spawn 审批卡上的乘数承诺以这里封底。
#: 2026-12 放宽：旧值（24 次调用 / 20 万 tokens）只够一次简短调查，写子代理
#: 连跑测试都不够；上限仍远低于父运行，放大依旧是有意识的选择。
SPAWN_BUDGET_CEILINGS = {
    "maxCalls": 48,
    "maxReads": 128,
    "maxCostMicrousd": 1_000_000,
    "maxTokens": 400_000,
}

#: Used only when the host has no scenario table (unit fakes / legacy hosts).
#: Real hosts read the child scenario's own limits; these mirror the two
#: internal templates so a grant never falls back to "unlimited".
FALLBACK_CHILD_LIMITS = {
    READONLY_CHILD_TEMPLATE: BudgetLimits(16, 48, 150_000, 100_000),
    WRITER_CHILD_TEMPLATE: BudgetLimits(48, 96, 400_000, 200_000),
}

_BUDGET_KEYS = {
    "calls": "maxCalls",
    "reads": "maxReads",
    "cost_microusd": "maxCostMicrousd",
    "tokens": "maxTokens",
}


def validate_spawn_budget(budget: Any) -> dict[str, int] | None:
    """校验 spawn 请求的每子预算覆盖；违规抛 ValueError，None 原样通过。"""
    if budget is None:
        return None
    if not isinstance(budget, dict):
        raise ValueError("budget must be an object")
    cleaned: dict[str, int] = {}
    key_map = {"maxCalls": "maxCalls", "maxReads": "maxReads",
               "maxCostMicrousd": "maxCostMicrousd", "maxTokens": "maxTokens"}
    for key, ceiling in SPAWN_BUDGET_CEILINGS.items():
        value = budget.get(key)
        if value is None:
            continue
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"budget.{key} must be an integer")
        if value <= 0 or value > ceiling:
            raise ValueError(f"budget.{key} 必须在 1–{ceiling} 之间")
        cleaned[key_map[key]] = value
    if not cleaned:
        return None
    return cleaned


def _requested_budget(arguments: dict[str, Any]) -> dict[str, int]:
    """The explicit per-child request, from the channel form or the raw tool form."""
    raw = arguments.get("budget")
    if isinstance(raw, dict):
        return validate_spawn_budget(raw) or {}
    flat = {
        "maxCalls": arguments.get("budget_max_calls"),
        "maxReads": arguments.get("budget_max_reads"),
        "maxCostMicrousd": arguments.get("budget_max_cost_microusd"),
        "maxTokens": arguments.get("budget_max_tokens"),
    }
    return validate_spawn_budget(
        {key: value for key, value in flat.items() if value is not None}
    ) or {}


def _child_defaults(template: str, scenarios: Any) -> dict[str, int]:
    """The child scenario's own envelope, in ledger dimensions."""
    scenario = (scenarios or {}).get(template)
    limits = getattr(scenario, "limits", None)
    if limits is None:
        limits = FALLBACK_CHILD_LIMITS[template]
    return {
        "calls": int(limits.max_calls),
        "reads": int(limits.max_reads),
        "cost_microusd": int(limits.max_cost_microusd),
        "tokens": int(limits.max_tokens),
    }


class SubagentChannel:
    """一个父运行的编排通道：spawn / status / read。

    治理在这里落地：深度硬限、数量硬顶、子运行经 mgr.create 走与手创
    运行相同的流水线；read 狱到「本运行的子代理」的工作区——父运行
    读不到兄弟或陌生运行的产品。
    """

    def __init__(self, manager, run) -> None:
        self.manager = manager
        self.run = run

    # ------------------------------------------------------- family authority

    def _parent_budget(self) -> tuple[TaskStore, Budget, BudgetLimits, str, str]:
        """The parent's effective envelope, replayed from its own chain.

        The parent's immutable ``binding.budget_base`` plus committed operator
        extensions is the family ceiling. The parent's own counters keep their
        original meaning (its own spend); child grants live in a separate
        ``family:<run>`` scope in the same database, and availability is
        ``ceiling - parent use - earlier grants``.
        """
        db = self.manager.runs_dir / self.run.id / "task.sqlite"
        task_id = str(getattr(self.run, "task_id", "") or f"task-{self.run.id}")
        if not db.is_file():
            raise ValueError(
                "parent task store is missing; refusing to allocate child budget"
            )
        store = TaskStore(db)
        try:
            task = store.load(task_id)
            stored = (task.binding or {}).get("budget_base")
            if not isinstance(stored, dict):
                raise ValueError(
                    "parent has no persisted budget baseline; refusing to allocate "
                    "child budget (no source, no authorization)"
                )
            values = {}
            for field in ("max_calls", "max_reads", "max_cost_microusd", "max_tokens"):
                value = stored.get(field)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(
                        f"parent budget baseline is invalid: {field} must be a "
                        "non-negative integer"
                    )
                values[field] = value
            base = BudgetLimits(**values)
            effective, _diagnostics = replay_limits(
                base, store.events(task_id), allow_legacy_resume=False,
            )
            return (
                store,
                Budget(store, f"family:{self.run.id}", effective),
                effective,
                task_id,
                f"task:{task_id}",
            )
        except Exception:
            store.close()
            raise

    def _remaining(
        self,
        effective: BudgetLimits,
        store: TaskStore,
        base_scope: str,
    ) -> dict[str, int]:
        base = store.budget_row(base_scope)
        family = store.budget_row(f"family:{self.run.id}")
        limits = {
            "calls": effective.max_calls, "reads": effective.max_reads,
            "cost_microusd": effective.max_cost_microusd,
            "tokens": effective.max_tokens,
        }
        columns = {
            "calls": "calls_used", "reads": "reads_used",
            "cost_microusd": "cost_used", "tokens": "tokens_used",
        }
        return {
            dimension: max(
                0,
                limits[dimension] - base[columns[dimension]] - family[columns[dimension]],
            )
            for dimension in columns
        }

    def _allocate(
        self,
        objectives: list[str],
        requested: dict[str, int],
        defaults: dict[str, int],
        remaining: dict[str, int],
    ) -> list[dict[str, int]]:
        """Split the parent's remaining headroom into one grant per child.

        An explicit request is taken as-is (the batch preflight still has the
        final word); a missing dimension gets the child scenario default capped
        by an even share of what is left after all explicit requests. A zero
        share is a refusal, never a silent empty grant.
        """
        count = len(objectives)
        explicit = {
            dimension: int(requested.get(key, 0)) * count
            if key in requested else 0
            for dimension, key in _BUDGET_KEYS.items()
        }
        missing = {
            dimension: count if key not in requested else 0
            for dimension, key in _BUDGET_KEYS.items()
        }
        available = {
            dimension: int(remaining[dimension]) - explicit[dimension]
            for dimension in _BUDGET_KEYS
        }
        share = {
            dimension: (available[dimension] // missing[dimension])
            if missing[dimension] else 0
            for dimension in _BUDGET_KEYS
        }
        allocations: list[dict[str, int]] = []
        for _objective in objectives:
            allocation: dict[str, int] = {}
            for dimension, key in _BUDGET_KEYS.items():
                if key in requested:
                    allocation[key] = int(requested[key])
                else:
                    allocation[key] = min(defaults[dimension], share[dimension])
                if allocation[key] < 1:
                    blocked = {
                        "dimension": dimension,
                        "limit": int(remaining[dimension]) + explicit[dimension],
                        "used": 0,
                        "remaining": int(remaining[dimension]),
                        "requested_reserve": explicit[dimension] or 1,
                        "deficit": 1,
                    }
                    raise AgentError(
                        FAMILY_BUDGET_EXCEEDED,
                        f"family has no allocatable headroom for {dimension}",
                        details={
                            "stage": "family_grant",
                            "provider_request_sent": False,
                            "blocked_dimensions": [blocked],
                        },
                    )
            allocations.append(allocation)
        return allocations

    def _new_run_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        runs = getattr(self.manager, "runs", {}) or {}
        while True:
            candidate = f"run-{stamp}-{secrets.token_hex(2)}"
            if candidate not in runs:
                return candidate

    def preview_allocation(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """Show the per-child amounts the operator is approving (no writes)."""
        objectives = list(arguments.get("objectives") or [])
        write_access = bool(arguments.get("write_access"))
        template = WRITER_CHILD_TEMPLATE if write_access else READONLY_CHILD_TEMPLATE
        scenarios = getattr(getattr(self.manager, "runtime", None), "SCENARIOS", None) or {}
        defaults = _child_defaults(template, scenarios)
        requested = _requested_budget(arguments)
        store, budget, effective, _task_id, base_scope = self._parent_budget()
        try:
            remaining = self._remaining(effective, store, base_scope)
            allocations = self._allocate(objectives, requested, defaults, remaining)
        finally:
            store.close()
        return {
            "count": len(objectives),
            "per_child": allocations,
            "source": "parent-remaining",
            "remaining_before": remaining,
        }

    # ---------------------------------------------------------------- spawn

    def spawn(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import time as _time

        write_access = bool(arguments.get("write_access"))
        objectives = normalize_spawn_request(
            list(arguments.get("objectives") or []),
            (self.run.spec or {}).get("parent_run_id"),
        )
        if write_access and len(objectives) > MAX_WRITE_CHILDREN:
            raise ValueError(
                f"写子代理一次最多 {MAX_WRITE_CHILDREN} 个（写入乘数比只读更贵）"
            )
        if getattr(self.run, "stop_requested", False):
            raise ValueError(
                "parent run is stopping; refusing to authorize new child resources"
            )
        requested = _requested_budget(arguments)
        wait = arguments.get("wait") is not False
        # 子代理拿到的命令类工具不得超过父运行自己的。父运行的场景查不到时
        # （测试替身）无从比较，只能放行——真实宿主总是带着场景表。
        scenarios = getattr(getattr(self.manager, "runtime", None), "SCENARIOS", None) or {}
        parent_scenario = scenarios.get(str(getattr(self.run, "template", "") or ""))
        child_template = WRITER_CHILD_TEMPLATE if write_access else READONLY_CHILD_TEMPLATE
        child_scenario = scenarios.get(child_template)
        if parent_scenario is not None and child_scenario is not None:
            excess = child_shell_excess(parent_scenario.allowed_tools, child_scenario.allowed_tools)
            if excess:
                raise ValueError(
                    f"子代理模板将拥有父运行自己没有的命令类工具 {sorted(excess)}；拒绝派生"
                )
        defaults = _child_defaults(child_template, scenarios)
        # Authorization first, child second. The grants are committed in the
        # parent's own ledger, atomically for the batch, before any child run
        # exists. A crash after this point leaves a charged grant (conservative);
        # a child can never exist before its grant.
        parent_store, parent_budget, effective, parent_task_id, base_scope = (
            self._parent_budget())
        try:
            remaining = self._remaining(effective, parent_store, base_scope)
            allocations = self._allocate(objectives, requested, defaults, remaining)
            child_ids = [self._new_run_id() for _ in objectives]
            parent_budget.reserve_grants(
                [
                    {
                        "grant_id": run_id,
                        "child_run_id": run_id,
                        **{
                            dimension: allocation[key]
                            for dimension, key in _BUDGET_KEYS.items()
                        },
                    }
                    for run_id, allocation in zip(child_ids, allocations)
                ],
                base_scope=base_scope,
                source="subagent-family",
            )
        finally:
            parent_store.close()
        parent_workspace = self.manager.runs_dir / self.run.id / "workspace"
        # A run's workspace is materialised lazily (the first read or write
        # creates it). A parent that only *planned* before spawning has none
        # yet, and copying a missing directory used to crash the child at
        # assembly — the child then looked "created but empty". The honest
        # meaning is "the parent has an empty workspace right now": seed an
        # empty copy and say so in the spec, rather than fabricate content or
        # quietly skip initialisation.
        seeded_from_parent = parent_workspace.is_dir()
        started = _time.monotonic()
        children = []
        for objective, run_id, allocation in zip(objectives, child_ids, allocations):
            child_spec: dict[str, Any] = {
                "mode": "subagent",
                "parent_run_id": self.run.id,
                # The approved envelope, all four dimensions. This is what the
                # child's driver enforces; there is no scenario fallback.
                "budget": dict(allocation),
                "family_grant": {
                    "grant_id": run_id,
                    "parent_run_id": self.run.id,
                    "parent_task_id": parent_task_id,
                    "family_scope": f"family:{self.run.id}",
                    "parent_scope": f"task:{parent_task_id}",
                    # Field-keyed, identical to the ledger meta so the child can
                    # compare its running budget against the committed grant.
                    "limits": {
                        "max_calls": allocation["maxCalls"],
                        "max_reads": allocation["maxReads"],
                        "max_cost_microusd": allocation["maxCostMicrousd"],
                        "max_tokens": allocation["maxTokens"],
                    },
                },
            }
            template = "general-subagent"
            if write_access:
                # 隔离拷贝:子代理拿父工作区的副本改,改完由父显式 apply。
                template = "general-subagent-writer"
            # Every child works on a copy of the parent's workspace. A
            # read-only researcher used to get an *empty* sandbox — it could
            # list no files, so "investigate this sub-question" only worked by
            # the parent pasting content into the objective.
            child_spec["workspace_copy_from"] = str(parent_workspace)
            if not seeded_from_parent:
                child_spec["workspace_copy_absent"] = True
            child = self.manager.create(
                objective=objective,
                template=template,
                # 内部角色:操作者已通过 spawn 审批 consciously 批准了扇出;
                # 子运行的写入被物理限制在自己的沙箱(runs/<child>/workspace),
                # 不碰父工作区——审批挂起只会把 join 拖过超时,无治理增益。
                approval="off",
                spec=child_spec,
                model_key=self.run.model,
                effort=self.run.effort,
                source="subagent",
                run_id=run_id,
            )
            children.append({
                "run_id": child.id,
                "objective": objective,
                "budget": dict(allocation),
            })

        if not wait:
            # Fan-out without blocking the round: the parent gets the child
            # ids and polls with subagent_join / subagent_status.
            return {
                "children": [
                    {
                        "run_id": child["run_id"],
                        "objective": child["objective"],
                        "status": "running",
                        "budget": child["budget"],
                    }
                    for child in children
                ],
                "timed_out": False,
                "waiting": False,
            }
        join = wait_for_children(
            children,
            get_state=self._child_state,
            deadline_monotonic=started + JOIN_TIMEOUT_SECONDS,
            request_stop=self._request_stop,
        )
        digests = [self._digest(child, join["states"]) for child in children]
        return {"children": digests, "timed_out": bool(join.get("timed_out")), "waiting": True}

    # ------------------------------------------------------------------ join

    def join(self, *, wait_seconds: float = 0.0) -> dict[str, Any]:
        """Wait up to ``wait_seconds`` for this run's children, then report.

        Unlike :meth:`spawn`'s blocking join this never stops a child that is
        still working: a caller that ran out of patience gets the honest
        ``running`` state back and can ask again. That is what makes a
        non-blocking fan-out usable across rounds.
        """
        import time as _time

        children = self._children()
        if not children:
            return {"children": [], "all_finished": True, "waiting": False}
        deadline = _time.monotonic() + max(0.0, float(wait_seconds or 0.0))
        while True:
            states = {child["run_id"]: self._child_state(child["run_id"]) for child in children}
            if all(state.get("finished") for state in states.values()):
                break
            if _time.monotonic() >= deadline:
                break
            _time.sleep(min(0.2, max(0.02, deadline - _time.monotonic())))
        digests = [self._digest(child, states) for child in children]
        return {
            "children": digests,
            "all_finished": all(state.get("finished") for state in states.values()),
            "waiting": False,
        }

    def _children(self) -> list[dict[str, Any]]:
        return [
            {"run_id": run.id, "objective": (run.objective or "")[:MAX_OBJECTIVE_CHARS]}
            for run in self.manager.runs.values()
            if (run.spec or {}).get("parent_run_id") == self.run.id
        ]

    # --------------------------------------------------------------- status

    def status(self) -> dict[str, Any]:
        children = [
            run for run in self.manager.runs.values()
            if (run.spec or {}).get("parent_run_id") == self.run.id
        ]
        return {
            "children": [
                {"run_id": c.id, "objective": (c.objective or "")[:200],
                 "status": c.status, "rounds": c.rounds}
                for c in children
            ],
            "count": len(children),
        }

    def family_report(self) -> dict[str, Any]:
        """Read-only family view: grants, child use, unknowns, orphans.

        It is deliberately not an authority: the parent ledger is what
        authorizes, and each child ledger is what proves consumption. The two
        are reported side by side and never summed, because a grant is a
        maximum and a child's spend is only its settled part.
        """
        store, budget, effective, task_id, base_scope = self._parent_budget()
        try:
            scope = budget.scope
            snapshot = budget.snapshot()
            events = store.budget_events(scope)
            granted = {dimension: 0 for dimension in _BUDGET_KEYS}
            grants: list[dict[str, Any]] = []
            grant_ids: list[str] = []
            confirmed = {dimension: 0 for dimension in _BUDGET_KEYS}
            unknown_requests: list[dict[str, Any]] = []
            for event in events:
                if event.get("kind") != "family_grant":
                    continue
                meta = event.get("meta") or {}
                raw = meta.get("limits") or {}
                limits = {
                    "calls": int(raw.get("max_calls") or 0),
                    "reads": int(raw.get("max_reads") or 0),
                    "cost_microusd": int(raw.get("max_cost_microusd") or 0),
                    "tokens": int(raw.get("max_tokens") or 0),
                }
                child_id = str(meta.get("child_run_id") or "")
                grant_id = str(meta.get("grant_id") or "")
                grant_ids.append(grant_id)
                for dimension in granted:
                    granted[dimension] += limits[dimension]
                used = {dimension: 0 for dimension in _BUDGET_KEYS}
                unknown: list[dict[str, Any]] = []
                complete = True
                child_db = self.manager.runs_dir / child_id / "task.sqlite"
                if child_id and child_db.is_file():
                    child_store = TaskStore(child_db)
                    try:
                        child_scope = f"task:task-{child_id}"
                        child_store.verify_budget_ledger(child_scope)
                        row = child_store.budget_row(child_scope)
                        used = {
                            "calls": int(row["calls_used"]),
                            "reads": int(row["reads_used"]),
                            "cost_microusd": int(row["cost_used"]),
                            "tokens": int(row["tokens_used"]),
                        }
                        unknown = open_provider_requests(child_store, child_scope)
                    except Exception:  # noqa: BLE001 — report the gap, do not guess
                        complete = False
                    finally:
                        child_store.close()
                else:
                    complete = False
                for dimension in confirmed:
                    confirmed[dimension] += used[dimension]
                for item in unknown:
                    unknown_requests.append({"child_run_id": child_id, **item})
                grants.append({
                    "grant_id": grant_id,
                    "child_run_id": child_id,
                    "limits": limits,
                    "child_used": used,
                    "unknown": unknown,
                    "unused_authorization": {
                        dimension: max(0, limits[dimension] - used[dimension])
                        for dimension in _BUDGET_KEYS
                    },
                    "child_run_present": (self.manager.runs_dir / child_id).is_dir(),
                    "complete": complete,
                })
            family_granted = {
                "calls": int(snapshot["calls_used"]),
                "reads": int(snapshot["reads_used"]),
                "cost_microusd": int(snapshot["cost_used_microusd"]),
                "tokens": int(snapshot["tokens_used"]),
            }
            parent_row = store.budget_row(base_scope)
            own_used = {
                "calls": int(parent_row["calls_used"]),
                "reads": int(parent_row["reads_used"]),
                "cost_microusd": int(parent_row["cost_used"]),
                "tokens": int(parent_row["tokens_used"]),
            }
            family_used = {
                dimension: own_used[dimension] + family_granted[dimension]
                for dimension in _BUDGET_KEYS
            }
            known_ids = set(grant_ids)
            child_runs = [
                run for run in getattr(self.manager, "runs", {}).values()
                if (run.spec or {}).get("parent_run_id") == self.run.id
            ]
            ungranted = [run.id for run in child_runs if run.id not in known_ids]
            orphans = [
                grant["child_run_id"] for grant in grants
                if not (self.manager.runs_dir / grant["child_run_id"] / "meta.json").is_file()
            ]
            return {
                "parent_run_id": self.run.id,
                "parent_task_id": task_id,
                "family_scope": scope,
                "parent_scope": base_scope,
                "family_limits": effective.to_dict(),
                "family_used": family_used,
                "granted_total": granted,
                "family_granted_counters": family_granted,
                "own_used": own_used,
                "remaining": self._remaining(effective, store, base_scope),
                "confirmed_child_used": confirmed,
                "grants": grants,
                "unknown_child_requests": unknown_requests,
                "orphan_grants": orphans,
                "ungranted_children": ungranted,
                "all_children_complete": all(
                    grant["complete"] for grant in grants) and not ungranted,
            }
        finally:
            store.close()

    # --------------------------------------------------------------- apply

    def apply_changes(self, run_id: str, paths: list[Any] | None = None) -> dict[str, Any]:
        """把子代理的写入**显式**应用到父工作区（write effect，过审批）。

        逐文件冲突检测：父在子代理运行期间改过同一文件（当前哈希 ≠ 播种
        基线）即拒绝该文件并报告冲突——绝不用旧的子版本覆盖父的新改动。
        应用 = 文本写回父沙箱（越狱与大小由 WorkspaceSandbox.write 把关）。
        """
        child = self.manager.runs.get(str(run_id or ""))
        if child is None or (child.spec or {}).get("parent_run_id") != self.run.id:
            raise ValueError("只能应用本运行派生的子代理改动")
        if not child.finished:
            raise ValueError("子代理还在运行——等它终态后再应用")
        child_dir = self.manager.runs_dir / child.id
        baseline_path = child_dir / "workspace_baseline.json"
        if not baseline_path.is_file():
            raise ValueError("该子代理没有隔离拷贝基线（不是写子代理？）")
        import json as _json

        baseline = _json.loads(baseline_path.read_text(encoding="utf-8"))
        child_ws = child_dir / "workspace"
        parent_ws = self.manager.runs_dir / self.run.id / "workspace"
        if not child_ws.is_dir() or not parent_ws.is_dir():
            raise ValueError("工作区缺失，无法应用")

        current_child = snapshot_hashes(child_ws)
        changes = diff_snapshot(baseline, current_child)
        wanted = [str(p).strip() for p in (paths or []) if str(p).strip()]
        candidates = wanted if wanted else sorted(changes["modified"] + changes["added"])
        if len(candidates) > MAX_APPLY_FILES:
            raise ValueError(
                f"一次最多应用 {MAX_APPLY_FILES} 个文件——请用 paths 分批应用"
            )
        # 删除只报告不应用(v1 保守):子代理删的文件不会从父工作区消失。
        deleted_reported = list(changes["deleted"])
        candidates = [rel for rel in candidates if rel not in changes["deleted"]]

        from flowagent.tools.general.sandbox import WorkspaceSandbox

        parent = WorkspaceSandbox(parent_ws)
        applied: list[str] = []
        conflicts: list[dict[str, str]] = []
        unchanged: list[str] = []
        refused: list[dict[str, str]] = []
        total_bytes = 0
        for rel in candidates:
            child_file = child_ws / rel
            if not child_file.is_file():
                refused.append({"path": rel, "reason": "子代理没有这个文件"})
                continue
            child_hash = current_child.get(rel)
            if rel in baseline and baseline[rel] == child_hash:
                unchanged.append(rel)
                continue
            parent_file = parent_ws / rel
            parent_hash = None
            if parent_file.is_file():
                parent_hash = snapshot_hashes_single(parent_file)
            if parent_hash != baseline.get(rel):
                conflicts.append({
                    "path": rel,
                    "reason": "父工作区在子代理运行期间改过该文件（或状态不一致）",
                })
                continue
            data = child_file.read_bytes()
            total_bytes += len(data)
            if total_bytes > MAX_APPLY_BYTES:
                raise ValueError(f"累计应用超过 {MAX_APPLY_BYTES} 字节——请用 paths 分批")
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                refused.append({"path": rel, "reason": "非 UTF-8 文本，v1 不应用二进制"})
                continue
            parent.write(rel, text)
            applied.append(rel)
        return {
            "applied": applied,
            "conflicts": conflicts,
            "unchanged": unchanged,
            "refused": refused,
            "deleted_reported": deleted_reported,
            "child_run_id": child.id,
        }

    # ----------------------------------------------------------------- read

    def read(self, run_id: str, path: str) -> dict[str, Any]:
        child = self.manager.runs.get(str(run_id or ""))
        if child is None or (child.spec or {}).get("parent_run_id") != self.run.id:
            raise ValueError("只能读取本运行派生的子代理工作区")
        from flowagent.tools.general.sandbox import WorkspaceSandbox

        child_sandbox = WorkspaceSandbox(self.manager.runs_dir / child.id / "workspace")
        record = child_sandbox.read(str(path or ""))
        record["child_run_id"] = child.id
        return record

    # -------------------------------------------------------------- helpers

    def _child_state(self, run_id: str) -> dict[str, Any]:
        run = self.manager.runs.get(run_id)
        if run is None:
            return {"finished": True, "status": "error", "rounds": 0}
        return {"finished": bool(run.finished), "status": run.status, "rounds": run.rounds}

    def _request_stop(self, run_id: str) -> None:
        run = self.manager.runs.get(run_id)
        if run is not None:
            with run.lock:
                run.stop_requested = True

    def _digest(self, child: dict[str, Any], states: dict[str, dict[str, Any]]) -> dict[str, Any]:
        state = states.get(child["run_id"]) or {}
        run = self.manager.runs.get(child["run_id"])
        files: list[str] = []
        summary = ""
        if run is not None and run.trace_path:
            import json as _json

            try:
                trace = _json.loads(Path(run.trace_path).read_text(encoding="utf-8"))
                terminal = trace.get("terminal") or {}
                if terminal.get("failure"):
                    summary = f"{terminal['failure'].get('code', '')}: {terminal['failure'].get('message', '')}"
                else:
                    result = terminal.get("result") or {}
                    summary = str(result.get("summary") or result.get("result_truth") or "")
            except Exception:  # noqa: BLE001 — 摘要失败不给父模型编故事
                summary = ""
            workspace = self.manager.runs_dir / child["run_id"] / "workspace"
            if workspace.is_dir():
                files = sorted(
                    p.relative_to(workspace).as_posix()
                    for p in workspace.rglob("*")
                    if p.is_file() and ".git" not in p.parts
                )[:20]
        return build_child_digest(
            objective=child["objective"],
            run_id=child["run_id"],
            state=state,
            files=files,
            summary=summary,
        )
