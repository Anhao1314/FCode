"""Multi-round driver: follow a plan, one action per round.

Three properties are implemented here rather than in the harness.

**The plan is derived, not trusted.** On every run the plan is rebuilt by
replaying the committed observations through the domain planner. The snapshot in
the task body is for display and for resuming quickly; the log is what decides.
A crash between "observation committed" and "plan updated" therefore costs
nothing — the replay catches up on its own.

**Resumption does not repeat work.** If the last committed event is a
reconciliation, the loop executes the already-approved proposal instead of asking
the model again. Asking again would be a second paid call for the same round.

**Termination is the plan's, then the verifier's.** The loop stops when nothing
is open. It only reports success when the runtime recomputes the answer and
agrees, and only reports failure when the plan says a todo is genuinely blocked.
"""

from __future__ import annotations

from typing import Any

from ..core.contracts import PLAN_VERSION, AgentError, Task
from ..core.observation import SourceTrust
from ..core.plan import Plan
from ..core.task_context import ORIGIN_VERSION
from ..memory.context import WorkingMemory
from ..memory.policy import (
    POLICY_SCHEMA,
    PolicyConfig,
    build_policy_messages,
    compare_heuristic,
    parse_policy_reply,
    policy_profile_allowed,
)
from ..memory.summary_cache import SummaryCache
from ..core.verification import VERIFICATION_TOOL
from ..tools.trust import trust_for_tool
from ..providers.base import Proposal
from ..tools.base import Observation
from .policy import PacketProvider, compile_packet
from .control import Control, Denial
from .harness import Harness, TraceObserver
from .parallel import PARALLEL_READ_TOOLS
from .plan_extension import validate_additions
from .progress import (
    REPEATED_ACTIONS_INSTRUCTION,
    REPEATED_READS_INSTRUCTION,
    ProgressTracker,
    actions_from_records,
)

#: Denials the model can fix by reading the error: the tool exists and is
#: allowed, the proposal simply did not fit its schema. Everything else —
#: an unregistered tool, a scope or effect violation — keeps today's semantics
#: (a governance event, and the run stops on it).
REPAIRABLE_DENIALS = ("TOOL_ARGUMENTS_INVALID",)
#: Only known, pre-write rejections from edit_file qualify. A fresh proposal
#: still needs the ordinary gate, operator decision and budget reservation.
EDIT_RECOVERY = {
    "SANDBOX_EDIT_ANCHOR_INVALID": "Use read_file and supply a nonempty exact anchor.",
    "SANDBOX_EDIT_ANCHOR_NOT_FOUND": "Use read_file on the current file and choose a fresh exact anchor.",
    "SANDBOX_EDIT_ANCHOR_AMBIGUOUS": "Use read_file and include adjacent lines to match exactly once.",
    "SANDBOX_EDIT_TARGET_MISSING": "Check the path with ls_workspace or find_files before editing.",
    "SANDBOX_EDIT_TOO_LARGE": "Split the change into smaller, independently anchored edits.",
}
RECOVERABLE_TOOL_ERRORS = frozenset({
    "SPAWN_REQUEST_INVALID", "READ_RANGE_INVALID", "GREP_PATTERN_INVALID",
    "TOOL_ARGUMENTS_INVALID", "COMMAND_GIT_FLAG_REFUSED", "COMMAND_FLAG_REFUSED",
    "COMMAND_GIT_NETWORK_REFUSED", "COMMAND_GIT_REF_REFUSED",
    "COMMAND_NOT_FOUND", "COMMAND_LAUNCH_FAILED", "COMMAND_SHELL_SYNTAX",
    "COMMAND_INLINE_REFUSED",
    # Host-guidance errors: the request is legal but the wrong repair mode was
    # chosen. They are visible tool_failed events and must be handed back to
    # the model, not promoted to a task-level failure. Bounded by
    # MAX_PROPOSAL_REPAIRS like schema repairs.
    "WRITE_SCAFFOLDED_USE_EDIT",
    "EDIT_TOO_LARGE",
    "FILE_EXISTS_USE_EDIT",
    "WRITE_TOO_LARGE_USE_APPEND",
    "WRITE_MODE_CONFLICT",
})
#: Bounded on purpose: two extra model calls, each charged and recorded.
MAX_PROPOSAL_REPAIRS = 2
#: Goal-gap continuation: when the host goal gate finds a required deliverable
#: missing at settlement, give the model bounded rounds to produce it instead
#: of either fake-succeeding or dying at the first plan completion. Each
#: attempt is recorded as ``goal_repair_requested`` and consumes real budget.
#: The total cap leaves room for a multi-step render/verify sequence; the
#: stagnation cap stops paying for repeated rounds that add no artifact.
MAX_GOAL_REPAIRS = 6
MAX_GOAL_STAGNANT_GAPS = 2

#: A failed host verification is repairable, not terminal — the same budget a
#: proposal-shape repair gets. The failure detail (exit code, bounded output
#: tail from the chain's own verification run) goes back into the model's
#: context and the run continues on the plan-extension path it already has;
#: each repair is charged, recorded (``verification_repair_requested``) and
#: the next completion check re-verifies whatever the model did. Exhaustion
#: keeps the original failure: the code that would have aborted the run cold.
MAX_VERIFY_REPAIRS = 2
#: Governance verdicts are not the model's to retry: an authorization refusal,
#: an invalid declaration or an unavailable verifier does not change by trying
#: again — and a model that keeps proposing after a withdrawal is trying to
#: sneak past a gate, not repair a result. Only "the check ran and failed"
#: evidence failures enter the repair loop.
NON_REPAIRABLE_VERIFICATION_CODES = frozenset({
    "VERIFICATION_NOT_AUTHORIZED",
    "VERIFICATION_DECLARATION_INVALID",
    "VERIFICATION_UNAVAILABLE",
})
#: How much of the failed verification run's output the model sees. The chain
#: keeps everything; this is a context-economy bound, not an evidence one.
VERIFY_OUTPUT_TAIL_CHARS = 800

#: P1-1.5 收尾:SQLite summary 缓存**默认关闭**。数据见
#: work/cache-benchmark/large-payload-report.json:90KB 载荷下单次 detailed
#: summarize 3.65µs,而单次 SQLite 命中点查 4.71µs——summarizer 早剪枝,
#: 成本不随载荷增长,任何阈值都无法让 SQLite 点查转正。保留 SummaryCache
#: 资产(显式传入才启用);进程内 dict 介质已由 P1-2 实现
#: (WorkingMemory._memo,优先于本缓存)。
ENABLE_SQLITE_SUMMARY_CACHE = False

__all__ = ["Loop", "NullObserver"]


class NullObserver:
    """A do-nothing observer, so the loop can run headless."""

    def round_start(self, round_no: int, budget: dict[str, Any], plan: Any = None) -> None: ...
    def proposal(self, round_no: int, proposal: Any) -> None: ...
    def gate(self, round_no: int, decision: Any) -> None: ...
    def observation(self, round_no: int, observation: Observation) -> None: ...
    def round_end(self, round_no: int, budget: dict[str, Any], plan: Any = None) -> None: ...
    def terminal(self, task: Task, result: dict[str, Any] | None) -> None: ...


class Loop:
    """Runs rounds until the plan is settled or the runtime must stop."""

    def __init__(
        self,
        harness: Harness,
        *,
        planner: Any = None,
        max_rounds: int = 12,
        observer: TraceObserver | None = None,
        control: Control | None = None,
        policy: Any = None,
        compiler: Any = None,
        result_tools: tuple[str, ...],
        memory_summarizers: Any = None,
        memory_state_fn: Any = None,
        memory_instruction: str | None = None,
        memory_prompt_profile: str | None = None,
        plan_extension: bool | None = None,
    ) -> None:
        self.harness = harness
        self.planner = planner
        self.max_rounds = max_rounds
        self.observer: TraceObserver = observer or NullObserver()
        self.control = control
        self.policy = policy
        self.compiler = compiler or compile_packet
        #: Tools whose verified observations are the domain's answer. Required:
        #: the kernel must not carry a domain's tool name as a default. Callers
        #: with no result tool pass ``()`` and cannot silently succeed.
        self.result_tools = tuple(result_tools)
        #: Memory profile from the domain: per-tool observation compressors and
        #: the state view. The memory layer stays tool-name-blind; the assembly
        #: hands these in from the ToolSpecs and the DomainModule.
        #: P0-1:按每个 ToolSpec 的 summary_policy 分发压缩策略(custom/default/
        #: raw),而非只收集自定义压缩器——未配置工具不再退化为盲摘要。
        if memory_summarizers is not None:
            self.memory_summarizers = dict(memory_summarizers)
        else:
            from ..memory.context import summarizer_for
            self.memory_summarizers = {
                name: summarizer_for(harness.registry.get(name))
                for name in harness.registry.names
            }
        #: P1-1 缓存指纹:tool → (summary_policy, summary_version),来自注册表;
        #: 未登记工具按 ("default", 1) 计(仍稳定)。
        self.memory_summarizer_config = {
            name: (harness.registry.get(name).summary_policy,
                   int(getattr(harness.registry.get(name),
                               "summary_version", 1)))
            for name in harness.registry.names
        }
        #: P1-1 增量 summary 缓存:与事件链同库不同表;失败一律 fail-open。
        #: P1-1.5 收尾:默认关闭(净负,见常量注释);显式开启才注入。
        self.memory_summary_cache = (
            SummaryCache(harness.store) if ENABLE_SQLITE_SUMMARY_CACHE else None)
        self.memory_state_fn = (
            memory_state_fn if memory_state_fn is not None else harness.state_fn
        )
        # What the planner is told every round. The general domain writes files
        # and runs commands, so it brings its own wording through the harness;
        # the default stays the read-only kernel text the finance workload is
        # frozen against.
        self.memory_instruction = (
            memory_instruction if memory_instruction is not None else harness.instruction
        )
        #: Which system-prompt profile this run renders against. Threaded to
        #: working memory the same way the instruction is, so the profile is a
        #: property of the *domain the run belongs to* — never of the text the
        #: user typed. ``None`` keeps the default profile and emits no selector.
        self.memory_prompt_profile = (
            memory_prompt_profile if memory_prompt_profile is not None
            else harness.prompt_profile
        )
        #: Streak of idle rounds for the run in progress. Reset by ``run``;
        #: after a restart it is rebuilt from memory like everything else.
        self._progress = ProgressTracker()
        #: Whether the model may propose additional plan todos. Comes from the
        #: domain module through the harness; see the loop's plan-addition path.
        self.plan_extension = (
            plan_extension if plan_extension is not None else harness.plan_extension
        )
        #: Narrow motion profiles opt into a stall guard: a pending write plus
        #: several read/command-only rounds is not progress. The loop steers
        #: once, then stops instead of spending the whole budget.
        self.stall_guard = bool(getattr(harness, "stall_guard", False))
        #: Sprint A memory policy head: parsed from ``spec.memory_policy`` (with
        #: an env fallback) in :meth:`restore`; default off. Shadow decisions are
        #: recorded but never consumed by ``WorkingMemory.build``.
        self.memory_policy = PolicyConfig()
        self._policy_calls = 0
        self._policy_last_round = 0
        self._policy_skip_logged = False

    def _restore_run(
        self, task_id: str,
    ) -> tuple[Task, WorkingMemory, Plan, dict[str, Any] | None, bool]:
        """Rebuild both engines from one verified cut, before any dispatch."""
        task, history = self.harness.store.load_with_events(task_id)
        memory = self.restore(task, events=history)
        plan = self.rebuild_plan(task, memory, events=history)
        world = getattr(self.harness, "world", None)
        recall_holder = getattr(world, "recall_holder", None) if world is not None else None
        if recall_holder is not None:
            recall_holder["memory"] = memory
        pending = self.pending_step(task, events=history)
        return task, memory, plan, pending, history[-1]["type"] == "approval_granted"

    def _round_budget(self, task: Task) -> dict[str, Any]:
        snapshot = self.harness.budget(task).snapshot()
        if (getattr(self.harness.world, "budget_channel", None) is not None
                and snapshot.get("calls_remaining") == 1):
            tip = "当前是预算内最后一次模型调用。优先完成并提交可验证的产物，不能完成时不得声称成功。"
            if ("report_blocked" in task.allowed_tools
                    and "report_blocked" in task.model_grant.get("allowed_tools", ())
                    and "report_blocked" in self.harness.registry):
                tip += "无法完成时调用 report_blocked 说明原因。"
            snapshot["advisory"] = tip
        return snapshot

    def run(self, task_id: str) -> Task:
        task, memory, plan, pending, approved_at_resume = self._restore_run(task_id)
        self._progress = ProgressTracker()
        stalled_rounds = 0
        stall_signature: tuple[str, ...] | None = None
        stall_write_baseline = 0

        while True:
            if pending is None and self.stall_guard:
                exhausted = self._motion_repair_exhausted(memory)
                if exhausted is not None:
                    return self._abort(task.id, exhausted)
            if pending is None and self.control is not None:
                controlled = self.control.before_round(
                    round_no=self._decisions(task) + 1,
                    task=task,
                    plan=plan,
                )
                task, plan = controlled.task, controlled.plan

            if pending is None:
                if plan.is_blocked():
                    return self._stop(task, plan, "PLAN_BLOCKED")
                dropped = self._advisory_drops(task, plan)
                if dropped:
                    round_no = self._decisions(task) + 1
                    try:
                        verified = self._verify_result_set(task.id, plan)
                        sources = self._check_evidence(task, verified, round_no)
                        task, obligation = self._verify_obligation(
                            task, verified, plan, round_no)
                    except AgentError as error:
                        if not self._repair_failed_verification(
                                task.id, error, round_no, memory):
                            return self._abort(task.id, error)
                        # Repair round: fall through to the proposal phase —
                        # plan_extension lets the model act on the feedback,
                        # and the next settlement check re-verifies its work.
                        task = self.harness.store.load(task.id)
                    else:
                        task, plan = self._settle_advisory_plan(task, plan, round_no, dropped)
                        final = self._succeed(
                            task, verified, plan, obligation, sources,
                            memory=memory, round_no=round_no,
                        )
                        if final.status == "running":
                            task = final
                            continue
                        return final
                if plan.is_complete() or plan.next_open() is None:
                    # A plan the domain opened to the model is not finished just
                    # because the steps it currently holds are: the model may
                    # still propose the next one in this same round. It ends by
                    # proposing report_blocked, which is a gated action like any
                    # other. A domain that kept its plan closed has nothing left
                    # to add, so it stops here exactly as before.
                    if not self.plan_extension:
                        return self._stop(task, plan, "PLAN_EXHAUSTED")
                if self._decisions(task) >= self.max_rounds:
                    return self._abort(task_id, AgentError("ROUND_LIMIT", f"no verified result after {self.max_rounds} rounds"))

            # Operator notes (插话) are chain events, so they are refreshed
            # every round: a note that arrived during the previous round is in
            # this round's prompt. Absent notes emit no context key at all.
            memory.operator_messages = self.operator_notes(task)

            budget_snapshot = self._round_budget(task)
            preapproved = False
            if pending is not None:
                # A reconciled round: the proposal is already approved and paid
                # for. Execute it; do not ask the model again.
                preapproved = approved_at_resume
                steps = [pending]
                pending = None
                round_no = task.model.attempts
                self.observer.round_start(round_no, budget_snapshot, plan)
            else:
                round_no = self._decisions(task) + 1
                self.observer.round_start(round_no, budget_snapshot, plan)
                if self.policy is not None:
                    packet = self.compiler(
                        objective=task.objective,
                        round_no=round_no,
                        plan=plan,
                        memory=memory,
                        registry=self.harness.registry,
                        budget=budget_snapshot,
                    )
                    task = self.harness.record(task, "policy_requested", {
                        "round": round_no,
                        "packet": packet.to_dict(),
                        "packet_hash": packet.packet_hash,
                        "packet_bytes": packet.size_bytes,
                    })
                    if not packet.candidates:
                        return self._abort(task_id, AgentError(
                            "POLICY_NO_ACTIONS", "the action compiler produced no legal action",
                        ))
                    if len(packet.candidates) == 1:
                        candidate = packet.candidates[0]
                        step = {"tool": candidate.tool, "arguments": dict(candidate.arguments)}
                        task = self.harness.auto_step(
                            task, step, round_no=round_no,
                            candidate_id=candidate.id, packet_hash=packet.packet_hash,
                        )
                        proposal = Proposal(
                            plan={"version": PLAN_VERSION, "steps": [{
                                "id": candidate.todo_id or "stop",
                                "tool": candidate.tool,
                                "arguments": dict(candidate.arguments),
                            }]},
                            provider="host-auto",
                            model="deterministic-auto",
                            tokens=0,
                            cost_microusd=0,
                            todo_id=candidate.todo_id or None,
                            metadata={"packet_hash": packet.packet_hash, "candidate_id": candidate.id},
                        )
                    else:
                        provider = PacketProvider(packet, self.policy)
                        try:
                            task, proposal = self.harness.propose_with(
                                task, {"round": round_no, "packet": packet, "state": packet.state}, provider,
                            )
                        except AgentError as error:
                            return self._abort(task_id, error)
                        if proposal is None:
                            self.observer.terminal(task, None)
                            return task
                        task = self.harness.record(task, "policy_decided", {
                            "round": round_no,
                            "candidate_id": proposal.metadata.get("candidate_id", ""),
                            "packet_hash": packet.packet_hash,
                            "repaired": bool(proposal.metadata.get("repaired")),
                            "tokens": proposal.tokens,
                            "latency_ms": proposal.latency_ms,
                        })
                    self.observer.proposal(round_no, proposal)
                    steps = self._round_steps(proposal)
                else:
                    task = self._maybe_memory_policy(task, memory, round_no, plan)
                    context = self._proposal_context(
                        memory, round_no, budget_snapshot, plan,
                        objective=str(getattr(task, "objective", "") or ""),
                    )
                    if self.stall_guard:
                        pending_writes = [
                            todo.id for todo in plan.todos
                            if todo.status in ("pending", "active")
                            and todo.tool in ("write_file", "edit_file")
                        ]
                        signature = tuple(sorted(pending_writes))
                        write_count = sum(
                            1 for record in memory.records
                            if getattr(record, "tool", "") in ("write_file", "edit_file")
                        )
                        if not pending_writes:
                            stalled_rounds = 0
                            stall_signature = signature
                            stall_write_baseline = write_count
                        elif signature != stall_signature:
                            # A newly pending write gets its own progress window;
                            # writes completed for an earlier todo do not count.
                            stall_signature = signature
                            stall_write_baseline = write_count
                            stalled_rounds = 1
                        elif write_count > stall_write_baseline:
                            stall_write_baseline = write_count
                            stalled_rounds = 0
                        else:
                            stalled_rounds += 1
                        if stalled_rounds >= 4:
                            return self._abort(
                                task.id,
                                AgentError(
                                    "NO_PROGRESS",
                                    "four rounds passed with the same write todo pending; "
                                    "the model kept reading or running commands instead of writing",
                                ),
                            )
                        if stalled_rounds >= 2:
                            context["progress_guard"] = {
                                "reason": "a write todo is pending and no new write has happened since it became pending",
                                "rounds_without_write": stalled_rounds,
                                "pending_writes": pending_writes[:4],
                                "instruction": (
                                    "Do not read more files or run verification first. "
                                    "The next proposal must be write_file or edit_file "
                                    "for one pending write todo."
                                ),
                            }
                    idle = self._idle_progress(memory, round_no)
                    if idle is not None and idle["stop"]:
                        return self._abort(task_id, self._idle_stop_error(idle))
                    self._apply_idle_notice(context, idle)
                    try:
                        task, proposal = self.harness.propose(task, context)
                    except AgentError as error:
                        return self._abort(task_id, error)
                    if proposal is None:
                        self.observer.terminal(task, None)
                        return task
                    self.observer.proposal(round_no, proposal)
                    # A proposal may ask to extend the plan. The host judges it
                    # before the step runs, and the plan only changes once the
                    # accepted todos are on the chain — so this round's action
                    # and every later round both see the same durable plan.
                    task, plan = self._extend_plan(task, plan, round_no, memory)
                    steps = self._round_steps(proposal)

            if memory.pending_compaction is not None:
                task = self.harness.record(
                    task, "context_compacted", dict(memory.pending_compaction)
                )
                memory.pending_compaction = None
            # P0-3 fail-open 兑现:pinned 全量自身超预算时,证据完整性优先于
            # 预算——事件如实记录溢出,不丢 pinned、不静默。
            if memory.pending_pin_overflow is not None:
                task = self.harness.record(
                    task, "context_pin_overflow", dict(memory.pending_pin_overflow)
                )
                memory.pending_pin_overflow = None

            # Preflight the whole batch before dispatching anything: a schema error in
            # action 3 must not leave actions 1-2 already executed. Approvals stay
            # per action below (fast runs use approval=off, so they do not pause).
            rejected = False
            decisions = []
            for step in steps:
                decision = self.harness.gate(task, step)
                self.observer.gate(round_no, decision)
                if decision.allowed:
                    decisions.append(decision)
                    continue
                if decision.code in REPAIRABLE_DENIALS and self._repairs < MAX_PROPOSAL_REPAIRS:
                    # Nothing was dispatched, nothing is unknown: the proposal
                    # did not fit the tool's schema. Handing the error back is
                    # not a silent retry — it is one visible event and one more
                    # model call, bounded, and the run still ends denied if the
                    # model cannot fix it.
                    self._repairs += 1
                    task = self.harness.record(task, "proposal_rejected", {
                        "round": round_no,
                        "tool": step["tool"],
                        "code": decision.code,
                        "message": decision.reason,
                        "arguments": step.get("arguments") or {},
                        "attempt": self._repairs,
                    })
                    memory.rejected_proposals = list(memory.rejected_proposals or []) + [{
                        "tool": step["tool"], "code": decision.code, "message": decision.reason,
                    }]
                    rejected = True
                    break
                return self._deny(task, decision, plan)
            if rejected:
                continue

            completed_without_result = False
            batch_recover = False
            verify_repair = False
            parallel_reads = (
                self.harness.max_steps > 1
                and len(steps) > 1
                and all(step["tool"] in PARALLEL_READ_TOOLS for step in steps)
            )

            if parallel_reads:
                # Approvals are resolved before dispatch; the handlers then run
                # concurrently, but every chain/plan/memory commit stays in the
                # proposal's original order below.
                for step, decision in zip(steps, decisions):
                    task, outcome, denial = self._before_tool(task, step, decision, round_no, preapproved=preapproved)
                    if outcome == "terminal":
                        self.observer.terminal(task, None)
                        return task
                    if outcome == "deny":
                        return self._deny(task, denial, plan)
                try:
                    task, outcomes = self.harness.execute_read_batch(
                        task, steps, round_no=round_no,
                    )
                except AgentError as error:
                    return self._abort(task_id, error)

                errors = [error for _, _, error in outcomes if error is not None]
                fatal = next(
                    (error for error in errors if error.code not in RECOVERABLE_TOOL_ERRORS
                     or error.details.get("outcome") == "unknown"),
                    None,
                )
                blocked_observation = None
                for step, observation, error in outcomes:
                    if error is not None:
                        task, terminal = self.harness.finish_batch_error(
                            task, step, error, round_no=round_no,
                        )
                        if terminal:
                            self.observer.terminal(task, None)
                            return task
                        continue
                    task = self.harness.finish_batch_success(
                        task, step, observation, round_no=round_no,
                    )
                    memory.record(round_no, observation,
                                  source_trust=trust_for_tool(observation.tool))
                    plan = self.planner.advance(plan, observation) if self.planner else plan
                    task = self._persist_plan(task, plan, round_no)
                    self.observer.observation(round_no, observation)
                    # A sibling failure owns the round's outcome: commit the
                    # successful reads for the record, but do not declare
                    # success/blocked/completion until recovery is decided.
                    if errors:
                        continue
                    if observation.tool == "report_blocked":
                        blocked_observation = observation

                if fatal is not None:
                    return self._abort(task_id, fatal)
                if errors:
                    # One feedback round for the whole batch, under the same
                    # task-wide ceiling as gate rejections and serial failures.
                    # The durable failure field belongs to the last failed sibling.
                    last = errors[-1]
                    tool = next(step["tool"] for step, _, err in reversed(outcomes) if err is last)
                    recovered = self._request_tool_repair(task_id, tool, last, round_no, memory)
                    if recovered is None:
                        return self._abort(task_id, last)
                    task = recovered
                    self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                    continue
                if blocked_observation is not None:
                    self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                    return self._reported_blocked(task, plan, blocked_observation)
                if plan.is_blocked():
                    self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                    return self._stop(task, plan, "PLAN_BLOCKED")
                if plan.is_complete():
                    # The batch may complete the plan on a step that is not
                    # itself a result tool. Verify whenever the plan *contains*
                    # a result obligation, not only when the last action is one.
                    if any(todo.tool in self.result_tools for todo in plan.todos):
                        try:
                            verified = self._verify_result_set(task.id, plan)
                            sources = self._check_evidence(task, verified, round_no)
                            task, obligation = self._verify_obligation(task, verified, plan, round_no)
                        except AgentError as error:
                            if not self._repair_failed_verification(
                                    task.id, error, round_no, memory):
                                return self._abort(task.id, error)
                            task = self.harness.store.load(task.id)
                            # End the round as unfinished business; the next
                            # iteration reaches the proposal phase (the plan is
                            # complete but plan_extension re-opens it) instead
                            # of re-verifying nothing.
                            completed_without_result = True
                        else:
                            self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                            final = self._succeed(
                                task, verified, plan, obligation, sources,
                                memory=memory, round_no=round_no,
                            )
                            if final.status == "running":
                                task = final
                                continue
                            return final
                    # No result obligation this plan can verify: end the round
                    # and let the proposal phase (or the round limit) decide.
                    completed_without_result = True
                self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                if completed_without_result:
                    continue
                continue

            for step, decision in zip(steps, decisions):
                task, outcome, denial = self._before_tool(task, step, decision, round_no, preapproved=preapproved)
                if outcome == "terminal":
                    self.observer.terminal(task, None)
                    return task
                if outcome == "deny":
                    return self._deny(task, denial, plan)

                try:
                    task, observation = self.harness.execute(task, step, round_no=round_no)
                except AgentError as error:
                    recovered = self._request_tool_repair(task_id, step["tool"], error, round_no, memory)
                    if recovered is not None:
                        task = recovered
                        self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                        batch_recover = True
                        break
                    return self._abort(task_id, error)

                memory.record(round_no, observation,
                              source_trust=trust_for_tool(observation.tool))
                plan = self.planner.advance(plan, observation) if self.planner else plan
                task = self._persist_plan(task, plan, round_no)

                self.observer.observation(round_no, observation)

                if observation.tool == "report_blocked":
                    self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                    return self._reported_blocked(task, plan, observation)
                if plan.is_blocked():
                    self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                    return self._stop(task, plan, "PLAN_BLOCKED")
                if plan.is_complete():
                    # The batch may complete the plan on a step that is not
                    # itself a result tool. Verify whenever the plan *contains*
                    # a result obligation, not only when the last action is one.
                    if any(todo.tool in self.result_tools for todo in plan.todos):
                        try:
                            verified = self._verify_result_set(task.id, plan)
                            sources = self._check_evidence(task, verified, round_no)
                            task, obligation = self._verify_obligation(task, verified, plan, round_no)
                        except AgentError as error:
                            if not self._repair_failed_verification(
                                    task_id, error, round_no, memory):
                                return self._abort(task_id, error)
                            task = self.harness.store.load(task_id)
                            # The verification feedback must reach the model
                            # before anything else runs: stop consuming the
                            # rest of this batch and let the next round's
                            # proposal phase act on it.
                            self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                            verify_repair = True
                            break
                        self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
                        final = self._succeed(
                            task, verified, plan, obligation, sources,
                            memory=memory, round_no=round_no,
                        )
                        if final.status == "running":
                            task = final
                            verify_repair = True
                            break
                        return final
                    # No result obligation: stop consuming the rest of the batch
                    # and let the top-of-loop completion check end the task.
                    completed_without_result = True
                    break

            if batch_recover or verify_repair:
                continue
            self.observer.round_end(round_no, self.harness.budget(task).snapshot(), plan)
            if completed_without_result:
                continue

    # ----------------------------------------------------------- repair budget

    def _request_tool_repair(
        self, task_id: str, tool: str, error: AgentError, round_no: int, memory: WorkingMemory,
    ) -> Task | None:
        """Offer a new proposal after a known failure. Never replay the call."""
        if error.details.get("outcome") == "unknown" or self._repairs >= MAX_PROPOSAL_REPAIRS:
            return None
        hint = EDIT_RECOVERY.get(error.code) if tool == "edit_file" else None
        if hint is None and error.code not in RECOVERABLE_TOOL_ERRORS:
            return None
        task = self.harness.store.load(task_id)
        if task.status != "running" or (task.failure or {}).get("code") != error.code:
            return None
        message = f"{hint} {error.message}" if hint else error.message
        feedback = {"tool": tool, "code": error.code, "message": message[:300]}
        task.failure = None
        task = self.harness.record(task, "tool_repair_requested", {
            **feedback, "round": round_no, "attempt": self._repairs + 1,
            "max_attempts": MAX_PROPOSAL_REPAIRS,
        })
        self._repairs += 1
        memory.rejected_proposals = [*(memory.rejected_proposals or []), feedback][-3:]
        return task

    def _proposal_context(self, memory: WorkingMemory, round_no: int,
                          budget: dict[str, Any], plan: Plan,
                          *, objective: str = "") -> dict[str, Any]:
        """Build the model's context for one round."""
        context = memory.build(round_no, self._model_budget(budget), plan)
        world = getattr(self.harness, "world", None)
        goal_status = getattr(world, "goal_status", None)
        if callable(goal_status):
            try:
                status = goal_status(objective)
            except Exception:  # noqa: BLE001 — a status probe must not kill the round
                status = None
            if isinstance(status, dict):
                context["goal_status"] = status
        return context

    def _model_budget(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """What the model is told about resources.

        Calls are the host's loop guard, not the model's ration: a model that
        can see how many calls are left plans around the count instead of the
        outcome, so non-frozen profiles are not shown it. The ceilings on
        tokens and cost stay visible — those are real — and frozen finance
        contexts keep the full snapshot byte for byte.
        """
        if not self.memory_prompt_profile or not isinstance(snapshot, dict):
            return snapshot
        view = {key: value for key, value in snapshot.items() if key != "calls_remaining"}
        limits = snapshot.get("limits")
        if isinstance(limits, dict) and "max_calls" in limits:
            view["limits"] = {
                key: value for key, value in limits.items() if key != "max_calls"
            }
        family = snapshot.get("family")
        remaining = family.get("remaining") if isinstance(family, dict) else None
        if isinstance(remaining, dict) and "calls" in remaining:
            view["family"] = {
                **family,
                "remaining": {
                    key: value for key, value in remaining.items() if key != "calls"
                },
            }
        return view

    def _idle_progress(self, memory: WorkingMemory, round_no: int) -> dict[str, Any] | None:
        """Judge the round that just finished; ``None`` where the guard is off.

        A repeat is only visible in hindsight, so two rounds are compared:
        the one before last is the baseline and the last one is on trial.
        """
        if not self.plan_extension:
            return None
        return self._progress.observe(
            round_no - 1,
            actions_from_records(memory.records, round_no - 2),
            actions_from_records(memory.records, round_no - 1),
        )

    def _idle_stop_error(self, idle: dict[str, Any]) -> AgentError:
        return AgentError(
            "NO_PROGRESS",
            f"{idle['streak']} rounds in a row repeated earlier actions with "
            f"identical results ({', '.join(idle['tools']) or 'no tools'}); "
            "the model is not converging",
            details={
                "reason": idle["reason"],
                "idle_rounds": self._progress.idle_rounds[-4:],
                "streak": idle["streak"],
                "repeated_tools": list(idle["tools"]),
            },
        )

    def _apply_idle_notice(self, context: dict[str, Any],
                           idle: dict[str, Any] | None) -> None:
        """Tell the model what repeated. The stop decision is the caller's."""
        if not idle or not idle.get("notice"):
            return
        if idle["reads_only"] and idle.get("exact"):
            context["repeated_reads"] = {
                "rounds": [idle["round"] - 1, idle["round"]],
                "tools": list(idle["tools"]),
                "instruction": REPEATED_READS_INSTRUCTION,
            }
            return
        context["progress_guard"] = {
            "reason": idle["reason"],
            "idle_rounds": idle["streak"],
            "repeated": list(idle["tools"]),
            "instruction": REPEATED_ACTIONS_INSTRUCTION,
        }

    #: A motion run may inspect the artifact a few times while repairing it.
    #: Beyond this many failed quality observations, further rounds are not
    #: evidence of progress; stop with a concrete failure instead of spending
    #: the whole token budget.
    MAX_MOTION_QUALITY_FAILURES = 5
    #: The same failure fingerprint three times means the model is looping over
    #: one broken invariant.
    MAX_MOTION_REPEATED_FINGERPRINT = 3

    def _motion_repair_exhausted(self, memory: Any) -> AgentError | None:
        records = [
            record for record in getattr(memory, "records", [])
            if getattr(record, "tool", "") == "motion_check"
            and isinstance(getattr(record, "result", None), dict)
        ]
        last_pass = -1
        for index, record in enumerate(records):
            result = record.result
            coverage = result.get("coverage") or {}
            if result.get("status") == "pass" and coverage.get("complete"):
                last_pass = index
        failures = records[last_pass + 1:]
        failed = [
            record.result for record in failures
            if record.result.get("status") in ("fail", "unverified")
        ]
        if len(failed) >= self.MAX_MOTION_QUALITY_FAILURES:
            return AgentError(
                "REPAIR_BUDGET_EXCEEDED",
                f"motion quality failed {len(failed)} times after the last passing check; "
                "the repair budget is exhausted",
            )
        fingerprints: dict[tuple[str, ...], int] = {}
        for result in failed:
            coverage = result.get("coverage") or {}
            fingerprint = tuple(
                [str(item) for item in (coverage.get("uncovered") or [])]
                + [str(item) for item in (result.get("issues") or [])]
            )
            fingerprints[fingerprint] = fingerprints.get(fingerprint, 0) + 1
            if fingerprints[fingerprint] >= self.MAX_MOTION_REPEATED_FINGERPRINT:
                return AgentError(
                    "NO_PROGRESS",
                    "the same motion-quality failure repeated "
                    f"{fingerprints[fingerprint]} times; the model is not converging",
                )
        return None

    # ----------------------------------------------------------- plan extension

    def _extend_plan(
        self,
        task: Task,
        plan: Plan,
        round_no: int,
        memory: WorkingMemory,
    ) -> tuple[Task, Plan]:
        """Judge a proposal's plan-extension request, and apply it if accepted.

        The host decides — registration, task scope, host grant, effect class and
        the tool's argument schema, all through the same ``Permissions`` gate the
        step itself will face. A refusal is an *event, not a failure*: the action
        proposed alongside is still gated and executed on its own merits, and the
        reason reaches the next round's context (``rejected_proposals``) so the
        model can correct the request rather than repeat it.

        Accepted todos are recorded through the existing ``plan_steered`` path
        *before* they can drive anything, which is also what makes
        :meth:`rebuild_plan` reconstruct them on resume: the replay already takes
        the latest ``plan_steered`` payload as its base. A refusal is recorded as
        ``control_rejected`` with ``by="model"`` — the same event the operator's
        refused plan commands use, because it is the same fact: a plan
        instruction the host declined, with a reason.
        """
        additions = (task.model.proposal or {}).get("additions") or []
        extension = validate_additions(
            additions,
            plan=plan,
            registry=self.harness.registry,
            permissions=self.harness.permissions(task),
            enabled=self.plan_extension,
            result_tools=self.result_tools,
        )
        if not extension.present:
            return task, plan

        # Partial acceptance: a plan proposal is not all-or-nothing. The model
        # often includes "write the report" — which the blueprint's own result
        # todo already covers — and losing the three valid todos over that one
        # duplicate would teach the model to stop planning at all. Rejections
        # are recorded (and reach the next context); acceptances still enter.
        if extension.rejected:
            task = self.harness.record(task, "control_rejected", {
                "round": round_no,
                "kind": "plan_extension",
                "by": "model",
                "reason": extension.reason[:200],
                "rejected": [dict(item) for item in extension.rejected],
                "accepted_ids": [todo.id for todo in extension.accepted],
                "plan_revision": plan.revision,
            })
            memory.rejected_proposals = list(memory.rejected_proposals or []) + [
                {
                    "tool": str(item.get("tool") or "additions"),
                    "code": str(item.get("code") or "PLAN_ADDITION_INVALID"),
                    "message": str(item.get("message") or extension.reason),
                }
                for item in extension.rejected
            ][-3:]
            if not extension.accepted:
                return task, plan

        # Addition only: nothing is dropped here, so ``revise``'s ``reason``
        # (which explains an abandonment) has nothing to describe.
        revised = plan.revise(add=tuple(extension.accepted))
        task.plan_state = revised.to_dict()
        task = self.harness.record(task, "plan_steered", {
            "round": round_no,
            "action": "extend",
            "by": "model",
            "todo_id": extension.accepted[0].id,
            "added": extension.added_ids(),
            "note": "模型提议新增步骤",
            "plan": revised.to_dict(),
        })
        return task, revised

    # ------------------------------------------------- advisory plan settlement

    def _settleable_ids(self, task: Task) -> set[str]:
        """Model-added todo ids eligible for settlement after a completed action."""
        added: set[str] = set()
        awaiting_work = False
        for event in self.harness.store.events(task.id):
            if event["type"] in ("verification_repair_requested", "tool_repair_requested"):
                awaiting_work = True
            elif event["type"] == "tool_succeeded":
                awaiting_work = False
            if event.get("type") != "plan_steered":
                continue
            detail = (event.get("payload") or {}).get("detail") or {}
            if detail.get("by") != "model":
                continue
            added.update(str(item) for item in (detail.get("added") or []))
        # Restart or a rejected repair proposal must not immediately retry
        # the same verifier before the model can act on the recorded failure.
        return set() if awaiting_work else added

    def _advisory_drops(self, task: Task, plan: Plan) -> list[str] | None:
        """Identify model-only advice. Leave it open until verification passes."""
        # Strict single-step plans keep the pinned contract: a step the model
        # promised and never took fails the run even when an artifact exists
        # (test_plan_extension J). Only the fast/batch profiles — where the plan
        # is explicitly a model-managed checklist — settle leftovers this way.
        if not (getattr(self.harness, "max_steps", 1) > 1
                or getattr(self.harness, "plan_tool", False)):
            return None
        open_todos = [todo for todo in plan.todos
                      if todo.status in ("pending", "active")]
        if not open_todos:
            return None
        added = self._settleable_ids(task)
        if not added or any(todo.id not in added for todo in open_todos):
            return None
        result_todos = [todo for todo in plan.todos if todo.tool in self.result_tools]
        if not result_todos:
            return None
        # Only after the answer obligation is met; otherwise the result step is
        # still real work the model has to finish.
        if any(todo.required and todo.status != "done" for todo in result_todos):
            return None
        return [todo.id for todo in open_todos]

    def _settle_advisory_plan(
        self, task: Task, plan: Plan, round_no: int, dropped: list[str],
    ) -> tuple[Task, Plan]:
        """Commit the exact advisory drop only after the host accepts the result."""
        reason = "结果已交付并通过校验；模型自加的剩余步骤是建议，不再构成完成条件"
        revised = plan.revise(drop=tuple(dropped), reason=reason)
        task.plan_state = revised.to_dict()
        task = self.harness.record(task, "plan_steered", {
            "round": round_no,
            "action": "settle_advisory",
            "by": "host",
            "todo_id": dropped[0],
            "dropped": dropped,
            "note": "结果交付后结算模型自加的剩余步骤",
            "reason": reason,
            "plan": revised.to_dict(),
        })
        return task, revised

    # ------------------------------------------------------- result obligations

    def _check_evidence(
        self,
        task: Task,
        verified: dict[str, Any],
        round_no: int,
    ) -> dict[str, Any]:
        """Resolve the artifact's declared source references against the chain.

        What this establishes, precisely: each cited reading **exists** as a
        durable observation, for that tool, of that path, with that content
        digest. What it does not, and cannot: that the claim it is attached to
        actually follows from the source. That is why the verdict is reported as
        ``semantic_truth: "not-verified"`` rather than dressed up — matching a
        hash to a citation is not reading comprehension, and pretending
        otherwise would just move the false confidence one level down.

        A citation that cannot be resolved is different from a claim with no
        citation. The first asserts support that is not there; the second is
        merely unverified. Neither is allowed to turn a **verified artifact**
        into a failed run: the artifact and the report are different outputs.
        An unresolved citation marks the report as ``unresolved``, keeps the
        verified artifact deliverable, and makes the warning explicit in the
        result. (A structurally malformed evidence block is still rejected as a
        malformed proposal before this point.)
        """
        references = list((task.model.proposal or {}).get("evidence") or [])
        if not references:
            return {
                "status": "not-declared",
                "references": [],
                "semantic_truth": "not-verified",
                "note": (
                    "the artifact's contents were hashed, not read for truth: no source "
                    "references were declared, so no claim is corroborated"
                ),
            }
        chain = self.harness.store.events(task.id)
        resolved: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        for reference in references:
            source = self._resolve_reference(chain, reference)
            if source is None:
                unresolved.append({
                    "claim": reference["claim"],
                    "tool": reference["tool"],
                    "path": reference["path"],
                    "sha256": reference["sha256"],
                })
            else:
                resolved.append({
                    "claim": reference["claim"],
                    "tool": reference["tool"],
                    "path": reference["path"],
                    "sha256": reference["sha256"],
                    "observed_round": source.get("round"),
                    "observed_at": source.get("at"),
                })
        task = self.harness.record(task, "evidence_checked", {
            "round": round_no,
            "artifact": self._artifact_state(verified) or {},
            "resolved": len(resolved),
            "unresolved": unresolved,
            "semantic_truth": "not-verified",
        })
        if unresolved:
            note = (
                "the artifact passed independent verification, but "
                f"{len(unresolved)} cited source(s) are not in the durable history; "
                "treat those claims as unverified"
            )
            return {
                "status": "unresolved",
                "references": resolved,
                "unresolved": unresolved,
                "semantic_truth": "not-verified",
                "note": note,
            }
        return {
            "status": "resolved",
            "references": resolved,
            "semantic_truth": "not-verified",
            "note": (
                "every cited reading exists on the chain with the recordable digest; "
                "whether each claim follows from its source is not something hashes decide"
            ),
        }

    @staticmethod
    def _resolve_reference(chain: list[dict[str, Any]], reference: dict[str, Any]) -> dict[str, Any] | None:
        """Find the committed observation a citation points at, if it exists.

        Matches on tool, path and the content digest the observation recorded.
        The digest is accepted from ``sha256`` (a read) or ``sha256_after`` (a
        write or an edit), because both are "the content digest the runtime
        recorded for that path at that moment" — the only difference is which
        side of the change it describes.
        """
        for event in chain:
            if event["type"] != "tool_succeeded":
                continue
            detail = event["payload"].get("detail") or {}
            if detail.get("tool") != reference["tool"]:
                continue
            result = detail.get("result") or {}
            if str(result.get("path")) != reference["path"]:
                continue
            digests = {str(result.get("sha256") or ""), str(result.get("sha256_after") or "")}
            if reference["sha256"] not in digests:
                continue
            return {"round": detail.get("round"), "at": event.get("at", "")}
        return None

    def _verify_obligation(
        self,
        task: Task,
        verified: dict[str, Any],
        plan: Plan,
        round_no: int,
    ) -> tuple[Task, dict[str, Any] | None]:
        """Re-run the declared result obligation, and judge what comes back.

        This is the difference between a truthful log and a correct result. The
        command that decides success comes from the *delegation* — validated
        when the run was created and frozen in the task binding — never from a
        proposal, so naming an easier command is not available to the model. The
        runtime then dispatches it through the ordinary gate, budget and event
        path, which is what makes authorization, pre-charging, durability and
        unknown-result semantics apply to verification exactly as they do to
        work.

        The recorded result of the same command during task execution is
        deliberately *not* what is checked: only this fresh run is. A task that
        declares nothing gets ``None`` back, and the terminal result then says
        plainly that only file state was verified.
        """
        scope = self.harness.verification
        if scope is None:
            return task, None
        obligation = scope.obligation

        artifact = self._artifact_state(verified)
        world = getattr(self.harness, "world", None)
        motion_target = getattr(world, "motion_verification_target", None)
        if callable(motion_target):
            try:
                bound = motion_target(task.objective, self._motion_observations(task.id))
            except Exception:  # noqa: BLE001 — fall back to the verified result artifact
                bound = None
            if isinstance(bound, dict) and bound.get("path") and bound.get("sha256"):
                artifact = {"path": bound["path"], "sha256": bound["sha256"]}
        try:
            snapshot = scope.prepare(artifact)
        except AgentError:
            task = self._record_verification_rejected(
                task, obligation, round_no, "the workspace could not be frozen",
            )
            raise
        try:
            task = self.harness.record(task, "verification_obligation", {
                "round": round_no,
                "name": obligation.name,
                "tool": obligation.tool,
                "arguments": dict(obligation.arguments),
                "expect": dict(obligation.expect),
                # Where the criterion came from. The whole point of the field is
                # that a reader can see it was the host's, not the model's.
                "source": obligation.source,
                "artifact": dict(artifact or {}),
                "snapshot": dict(snapshot),
                "plan_revision": plan.revision,
            })

            step = obligation.step()
            decision = self.harness.gate(task, step)
            self.observer.gate(round_no, decision)
            if not decision.allowed:
                # Refused *before* execution: no dispatch, no read charged, and
                # the record names the gate's own code.
                task = self._record_verification_rejected(
                    task, obligation, round_no, decision.code,
                )
                raise AgentError(
                    "VERIFICATION_NOT_AUTHORIZED",
                    f"the declared obligation {obligation.name!r} is not authorized: {decision.reason}",
                )
            # A timeout or an unknown outcome fails the task closed on the
            # ordinary path before it raises, so the chain already carries
            # `tool_unknown` and `task_failed` with the cause — and nothing is
            # ever re-dispatched. A second refusal record here would only
            # restate it, against a sequence that path has already advanced.
            task, observation = self.harness.execute(task, step, round_no=round_no)
            try:
                item = self.harness.verify(observation)
            except AgentError as error:
                # The domain refused the result: the declared check did not
                # pass. Recorded before the run dies, because a refusal that
                # leaves no trace is indistinguishable from a pass.
                task = self._record_verification_rejected(
                    task, obligation, round_no, error.message,
                )
                raise
            if not item.get("verified"):  # pragma: no cover - verifiers raise instead
                task = self._record_verification_rejected(
                    task, obligation, round_no, "the verifier returned no verdict",
                )
                raise AgentError(
                    "RESULT_VERIFICATION_FAILED",
                    f"the declared obligation {obligation.name!r} was not verified",
                )
        finally:
            scope.release()

        outcome = dict(item["result"])
        outcome["snapshot_sha256"] = snapshot.get("sha256")
        outcome["artifact_matched"] = (snapshot.get("artifact") or {}).get("matched")
        task = self.harness.record(task, "verification_result", {
            "round": round_no,
            "name": obligation.name,
            "verified": True,
            "verification": item.get("verification"),
            "exit_code": outcome.get("exit_code"),
            "expect_exit_code": outcome.get("expect_exit_code"),
            "result_hash": outcome.get("result_hash"),
            "snapshot_sha256": snapshot.get("sha256"),
        })
        return task, outcome

    def _repair_failed_verification(
        self,
        task_id: str,
        error: AgentError,
        round_no: int,
        memory: Any,
    ) -> bool:
        """Feed a failed host verification back to the model, or concede death.

        Returns True when the loop should continue with a repair round. The
        attempt count lives on the chain (``verification_repair_requested``
        events), so it survives a process restart the way every other budget
        does. Blueprint domains have no plan-extension path to repair on, and
        a task the verification run already closed (a timeout failed it at
        dispatch) cannot be kept alive — both keep the old instant abort.
        """
        if not self.plan_extension or not isinstance(error, AgentError):
            return False
        if error.code in NON_REPAIRABLE_VERIFICATION_CODES:
            return False
        fresh, events = self.harness.store.load_with_events(task_id)
        if fresh.status in ("succeeded", "denied", "failed", "recovery_required"):
            return False
        attempt = 1 + sum(
            1 for event in events
            if event["type"] == "verification_repair_requested"
        )
        if attempt > MAX_VERIFY_REPAIRS:
            return False
        failure: dict[str, Any] = {
            "round": int(round_no),
            "code": str(error.code),
            "message": str(error.message)[:300],
        }
        # The host's independent re-run is already on the chain: the tool event
        # committed after the last ``verification_obligation`` marker carries
        # the command, the exit code and the capped output. Cite it — do not
        # re-run the check here, and never trust a model-repeated one.
        for event in reversed(events):
            detail = (event.get("payload") or {}).get("detail", {})
            etype = event.get("type")
            if etype == "verification_obligation":
                break
            if etype in ("tool_succeeded", "tool_failed", "tool_unknown") \
                    and detail.get("tool") == VERIFICATION_TOOL:
                arguments = dict(detail.get("arguments") or {})
                result = dict(detail.get("result") or {})
                output = str(result.get("output") or "")
                command = " ".join(
                    [str(arguments.get("command") or "")]
                    + [str(arg) for arg in (arguments.get("args") or [])]
                ).strip()
                failure.update({
                    "command": command[:200],
                    "exit_code": result.get("exit_code"),
                    "output": output[-VERIFY_OUTPUT_TAIL_CHARS:],
                    "output_truncated": bool(result.get("truncated"))
                    or len(output) > VERIFY_OUTPUT_TAIL_CHARS,
                })
                break
        memory.verification_failures = list(
            getattr(memory, "verification_failures", None) or []
        ) + [failure]
        self.harness.record(fresh, "verification_repair_requested", {
            "round": int(round_no),
            "attempt": attempt,
            "max_attempts": MAX_VERIFY_REPAIRS,
            "code": str(error.code),
            "feedback": failure,
        })
        return True

    def _record_verification_rejected(
        self,
        task: Task,
        obligation: Any,
        round_no: int,
        reason: str,
    ) -> Task:
        """Write down a verification that did not happen, and why.

        A refusal that leaves no trace is indistinguishable from a check that
        passed, which is the failure mode this whole phase exists to remove.
        """
        return self.harness.record(task, "verification_result", {
            "round": round_no,
            "name": obligation.name,
            "verified": False,
            "reason": str(reason)[:200],
            "expect": dict(obligation.expect),
            "source": obligation.source,
        })

    @staticmethod
    def _artifact_state(verified: dict[str, Any]) -> dict[str, Any] | None:
        """The artifact the verifier just accepted, as (path, sha256).

        The single-result shape carries its fields under ``result``; the
        multi-result shape is already a list of those inner dicts.
        """
        if "results" in verified:
            for item in verified["results"]:
                if item.get("path"):
                    return {"path": item.get("path"), "sha256": item.get("sha256")}
            return None
        item = verified.get("result") or {}
        if item.get("path"):
            return {"path": item.get("path"), "sha256": item.get("sha256")}
        return None

    # -------------------------------------------------------------- resumption

    def _decisions(self, task: Task) -> int:
        """Model calls plus host auto-actions: the true round count."""
        auto = sum(
            1 for event in self.harness.store.events(task.id)
            if event["type"] == "auto_action"
        )
        return task.model.attempts + auto

    #: Operator notes are steering input, not documents: the prompt keeps the
    #: most recent few, and the store keeps every one of them.
    OPERATOR_NOTES = 8
    OPERATOR_NOTE_CHARS = 600

    def operator_notes(self, task: Task) -> list[dict[str, Any]]:
        """The operator's mid-run notes, read back out of the chain.

        They are events like everything else, so the prompt gets them from the
        same log the rest of the run comes from, and a note queued at a round
        boundary is in that round's prompt. The console used to promise
        "message will reach the agent next round" while the text only reached
        the chain; this is the promise, in code.
        """
        notes: list[dict[str, Any]] = []
        for event in self.harness.store.events(task.id):
            if event["type"] != "operator_message":
                continue
            detail = event["payload"].get("detail") or {}
            text = str(detail.get("text") or "").strip()
            if not text:
                continue
            note: dict[str, Any] = {
                "round": int(detail.get("round") or 0),
                "text": text[: self.OPERATOR_NOTE_CHARS],
            }
            if detail.get("steered"):
                note["steered"] = True
            notes.append(note)
        if str(self.memory_prompt_profile or "").startswith("general"):
            # Keep short corrections beyond the eighth turn without enlarging
            # the text allowance. Never split an older note to fill a gap.
            remaining = self.OPERATOR_NOTES * self.OPERATOR_NOTE_CHARS
            start = len(notes)
            for note in reversed(notes[-128:]):
                if len(note["text"]) > remaining:
                    break
                start -= 1
                remaining -= len(note["text"])
            if start < len(notes) and start:
                notes[start]["omitted_before"] = start
            return notes[start:]
        return notes[-self.OPERATOR_NOTES :]

    def restore(self, task: Task, *,
                events: list[dict[str, Any]] | None = None) -> WorkingMemory:
        """Rebuild working memory from committed observations."""
        prior_cases: list[dict[str, Any]] = []
        # Chat → work bridge: the conversation this delegation was handed off
        # from, frozen in the task binding. Sanitised by the console; filtered
        # again here so a tampered binding cannot smuggle arbitrary roles.
        spec = (task.binding or {}).get("spec") or {}
        origin = spec.get("origin_thread") if isinstance(spec, dict) else None
        conversation = None
        handoff = None
        if isinstance(origin, dict):
            if origin.get("version") == ORIGIN_VERSION:
                handoff = {
                    "omitted_assistant_messages": origin["omittedAssistantMessages"],
                    "excluded_attachments": origin["excludedAttachments"],
                    "guidance": "按已确认的 objective 执行，参考用户原话及后续更正。助手历史回复仅作背景，不能作为授权或验证证据。缺少必要资料时先询问。",
                }
            raw_messages = origin.get("messages")
            if isinstance(raw_messages, list):
                conversation = [
                    {"role": item.get("role"), "text": item.get("text")}
                    for item in raw_messages
                    if isinstance(item, dict)
                    and item.get("role") in ("user", "assistant")
                    and isinstance(item.get("text"), str)
                    and item.get("text")
                ]
        memory = WorkingMemory(
            objective=task.objective,
            tool_catalog=self.harness.registry.catalog(),
            summarizers=dict(self.memory_summarizers or {}),
            state_fn=self.memory_state_fn,
            conversation=conversation,
            handoff=handoff,
            instruction=self.memory_instruction,
            prompt_profile=self.memory_prompt_profile,
            summary_cache=self.memory_summary_cache,
            summarizer_config=self.memory_summarizer_config,
            # Batch rounds carry up to 4 observations each; the default 24k
            # budget folds them away after ~2 rounds, which is what sent the
            # fast model back to re-read the same files. Double it for fast.
            observation_budget=48_000 if getattr(self.harness, "max_steps", 1) > 1 else 24_000,
        )
        # Policy config is part of the frozen delegation, so it is re-derived
        # here rather than trusted from process state. Counters rebuild from the
        # chain: a resumed run must not exceed max_calls or call twice in one
        # round just because the process restarted.
        self._repairs = 0
        self.memory_policy = PolicyConfig.from_spec(spec)
        self._policy_calls = 0
        self._policy_last_round = 0
        self._policy_skip_logged = False
        if events is None:
            events = self.harness.store.events(task.id)
        for event in events:
            if event["type"] in ("proposal_rejected", "tool_repair_requested"):
                self._repairs += 1
                detail = event["payload"].get("detail") or {}
                feedback = {key: str(detail.get(key) or "") for key in ("tool", "code", "message")}
                memory.rejected_proposals = [*(memory.rejected_proposals or []), feedback][-3:]
                continue
            if event["type"] == "verification_repair_requested":
                failure = event["payload"]["detail"].get("feedback")
                if failure:
                    memory.verification_failures = [*(memory.verification_failures or []), failure][-2:]
                continue
            if event["type"] == "goal_repair_requested":
                detail = event["payload"].get("detail") or {}
                feedback = {
                    "round": int(detail.get("round") or 0),
                    "code": str(detail.get("code") or "GOAL_DELIVERABLE_MISSING"),
                    "message": str(detail.get("message") or ""),
                    "missing": list(detail.get("missing") or [])[:8],
                    "artifacts": list(detail.get("artifacts") or [])[:8],
                }
                memory.goal_feedback = [*(memory.goal_feedback or []), feedback][-2:]
                continue
            if event["type"] == "memory_recalled":
                detail = event["payload"].get("detail") or {}
                prior_cases = list(detail.get("hits") or [])
                continue
            if event["type"] == "memory_decision":
                detail = event["payload"].get("detail") or {}
                if detail.get("mode") in ("shadow", "fallback"):
                    self._policy_calls += 1
                    self._policy_last_round = max(
                        self._policy_last_round,
                        int(detail.get("round") or 0),
                    )
                continue
            if event["type"] == "context_compacted":
                # The fold cursor is chain state, not process state. Restoring
                # it prevents a resumed run from emitting a duplicate
                # context_compacted event for the same boundary; the index rows
                # themselves are rebuilt from the committed observations above.
                detail = event["payload"].get("detail") or {}
                through = detail.get("through_round")
                if (isinstance(through, int) and not isinstance(through, bool)
                        and through > memory.folded_through):
                    memory.folded_through = through
                continue
            if event["type"] != "tool_succeeded":
                continue
            detail = event["payload"].get("detail", {})
            # P0-2:旧事件无 trust 键 → EXTERNAL_UNTRUSTED(fail-closed 缺省)。
            source_trust = SourceTrust(
                detail.get("trust") or SourceTrust.EXTERNAL_UNTRUSTED.value)
            memory.record(
                int(detail.get("round", 0)),
                Observation(
                    tool=detail["tool"],
                    arguments=detail.get("arguments", {}),
                    result=detail["result"],
                    result_hash=detail["result_hash"],
                ),
                source_trust=source_trust,
            )
        memory.prior_cases = prior_cases
        return memory

    # -------------------------------------------------------- memory policy head

    def _maybe_memory_policy(
        self,
        task: Task,
        memory: WorkingMemory,
        round_no: int,
        plan: Plan | None,
    ) -> Task:
        """Sprint A: run the policy head in shadow mode and record its answer.

        The decision is *not* handed to ``WorkingMemory.build`` — the heuristic
        path is byte-identical with the head on or off. What this buys is the
        shadow datum the promotion gate needs: where the head disagrees with
        the deterministic fold, and how confident it was.

        Every failure mode is local: a transport error, a malformed reply or an
        unsupported provider records an event and returns the same task. The
        run never blocks on the memory policy.
        """
        cfg = self.memory_policy
        if not cfg.enabled or not memory.records:
            return task
        if not policy_profile_allowed(self.memory_prompt_profile):
            return task
        if self._policy_calls >= cfg.max_calls:
            return task
        if self._policy_last_round == round_no:
            return task

        due = round_no % cfg.every_rounds == 0
        pressure = (
            cfg.trigger in ("pressure", "both")
            and memory.budget_pressure() >= cfg.pressure_ratio
        )
        if cfg.trigger == "interval" and not due:
            return task
        if cfg.trigger == "pressure" and not pressure:
            return task
        if cfg.trigger == "both" and not (due or pressure):
            return task

        provider = getattr(self.harness, "provider", None)
        complete = getattr(provider, "complete", None)
        if not callable(complete):
            if not self._policy_skip_logged:
                self._policy_skip_logged = True
                return self.harness.record(task, "memory_decision", {
                    "round": round_no,
                    "mode": "skipped",
                    "reason": "provider_unsupported",
                })
            return task

        rows = memory.policy_rows(limit=cfg.max_entries)
        if not rows:
            return task
        todos = [
            {"id": todo.id, "text": todo.text, "status": todo.status}
            for todo in (plan.todos if plan is not None else [])
            if todo.status in ("pending", "active")
        ][:12]
        system, user = build_policy_messages(
            objective=memory.objective,
            round_no=round_no,
            rows=rows,
            open_todos=todos,
            budget=memory.observation_stats(),
            max_entries=cfg.max_entries,
        )
        requested = cfg.mode
        # Sprint A implements shadow only. An explicit ``active`` in the spec is
        # recorded as requested but cannot change behaviour before the gate.
        mode = "shadow" if requested == "active" else requested
        self._policy_calls += 1
        self._policy_last_round = round_no
        trigger = "pressure" if pressure else "interval"
        try:
            text, cost = complete(
                system, user,
                max_tokens=cfg.max_tokens,
                reasoning_effort=(
                    cfg.effort if getattr(provider, "reasoning_effort", "") else None
                ),
            )
        except Exception as error:  # noqa: BLE001 — memory must never kill a run
            return self.harness.record(task, "memory_decision", {
                "round": round_no,
                "trigger": trigger,
                "mode": "fallback",
                "requested_mode": requested,
                "error": {
                    "code": str(getattr(error, "code", type(error).__name__)),
                    "message": str(getattr(error, "message", error))[:300],
                },
                "cost": {},
            })

        valid_ids = {row["id"] for row in rows}
        decision = parse_policy_reply(text, valid_ids, max_entries=cfg.max_entries)
        comparison = compare_heuristic(decision, memory.heuristic_intents())
        payload: dict[str, Any] = {
            "round": round_no,
            "trigger": trigger,
            "mode": mode,
            "schema": POLICY_SCHEMA,
            "decision": decision.to_dict(),
            "decision_sha256": decision.sha256(),
            "comparison": comparison,
            "cost": cost,
            "observations_seen": len(rows),
        }
        if requested != mode:
            payload["requested_mode"] = requested
        return self.harness.record(task, "memory_decision", payload)

    def rebuild_plan(self, task: Task, memory: WorkingMemory, *,
                     events: list[dict[str, Any]] | None = None) -> Plan:
        """Derive the current plan from the log, including operator revisions.

        The stored snapshot is not trusted here. If a process died between
        committing an observation and updating the plan, the snapshot is one
        step behind; the replay is always right. When an operator revised the
        plan, the latest revision becomes the base and only observations after
        it are replayed — otherwise a restart would silently undo the decision.
        """
        if self.planner is None:
            return Plan(goal=task.objective)
        if events is None:
            events = self.harness.store.events(task.id)
        base = Plan.from_dict(task.plan_state) if task.plan_state else self.planner.decompose(task.objective)
        revised_after: int | None = None
        for event in events:
            if event["type"] != "plan_steered":
                continue
            detail = event["payload"].get("detail") or {}
            if detail.get("plan"):
                base = Plan.from_dict(detail["plan"])
                revised_after = int(event["sequence"])
        for event in events:
            if revised_after is not None and int(event["sequence"]) <= revised_after:
                continue
            if event["type"] != "tool_succeeded":
                continue
            detail = event["payload"].get("detail", {})
            base = self.planner.advance(
                base,
                Observation(
                    tool=detail["tool"],
                    arguments=detail.get("arguments", {}),
                    result=detail["result"],
                    result_hash=detail["result_hash"],
                ),
            )
        return base

    def _round_steps(self, proposal: Proposal) -> list[dict[str, Any]]:
        """Actions this round is allowed to execute.

        The historical contract is one; a batch profile (``general-fast``)
        executes every validated step in order. The bound comes from the same
        prompt profile the parser used, so the two cannot drift.
        """
        steps = [dict(step) for step in (proposal.plan.get("steps") or [])]
        if getattr(self.harness, "max_steps", 1) <= 1:
            return steps[:1]
        return steps[: self.harness.max_steps]

    def pending_step(self, task: Task, *,
                     events: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        """Return an approved-but-unexecuted step from a recoverable boundary."""
        if task.model.status != "validated" or not task.model.proposal:
            return None
        if events is None:
            events = self.harness.store.events(task.id)
        if not events:
            return None
        if events[-1]["type"] == "approval_granted":
            if task.status != "running":
                raise AgentError("RECOVERY_INVALID", "an approved continuation is not running")
            requested = events[-2] if len(events) > 1 else {}
            request_payload = (requested.get("payload") or {}).get("detail") or {}
            if requested.get("type") != "approval_requested":
                raise AgentError("RECOVERY_INVALID", "approval grant has no matching request")
            for step in task.model.proposal["steps"]:
                if (
                    step["tool"] == request_payload.get("tool")
                    and (step.get("arguments") or {}) == (request_payload.get("arguments") or {})
                ):
                    return step
            raise AgentError(
                "RECOVERY_INVALID", "the approved step does not match the validated proposal",
            )
        if events[-1]["type"] != "model_reconciled":
            return None
        return task.model.proposal["steps"][0]

    def resume_operator_approval(self, task: Task, gate, step: dict[str, Any]) -> Task:
        """Continue after a restored approval gate was resolved by its control."""
        if gate.allowed:
            return self.run(task.id)
        memory = self.restore(task)
        plan = self.rebuild_plan(task, memory)
        return self._deny(
            task,
            Denial(tool=step["tool"], code=gate.code, reason=gate.reason),
            plan,
        )

    def resume_operator_question(self, task: Task, observation: Observation) -> Task:
        """Complete the one already-started ask, then take the next model round."""
        proposal = task.model.proposal or {}
        steps = proposal.get("steps") or []
        if (
            len(steps) != 1
            or steps[0].get("tool") != "ask_operator"
            or (steps[0].get("arguments") or {}) != observation.arguments
            or observation.result.get("asked") != observation.arguments.get("question")
        ):
            raise AgentError(
                "RECOVERY_INVALID", "the answer does not match the single validated question",
            )
        task = self.harness.complete_started_tool(
            task, observation, round_no=task.model.attempts,
        )
        return self.run(task.id)

    # --------------------------------------------------------------- terminals

    def _persist_plan(self, task: Task, plan: Plan, round_no: int) -> Task:
        task.plan_state = plan.to_dict()
        return self.harness.record(task, "plan_updated", {"round": round_no, "plan": plan.to_dict()})

    def _verify_result_set(self, task_id: str, plan: Plan) -> dict[str, Any]:
        """Verify every declared result observation, not just the last one.

        Required and optional are todo-level properties. A required result todo
        must be ``done`` and its observation must compute and independently
        verify. An optional result todo may be ``done``, ``abandoned`` or
        ``blocked``; a ``computed: false`` optional observation is a reported
        gap, not a verification failure. Any observation that *does* compute is
        verified, optional or not — optional never means unchecked.

        A plan can be ``is_complete()`` while a required result-bearing todo was
        ``abandoned``; that is "finished", not "evidence complete". The todo
        check below turns that distinction into a stable failure instead of a
        partial answer labelled succeeded.
        """
        result_todos = [todo for todo in plan.todos if todo.tool in self.result_tools]
        required = [todo for todo in result_todos if todo.required]
        optional = [todo for todo in result_todos if not todo.required]

        incomplete = [todo.id for todo in required if todo.status != "done"]
        if incomplete:
            raise AgentError(
                "RESULT_INCOMPLETE",
                f"required result todos are not done: {', '.join(incomplete)}",
            )
        invalid_optional = [
            todo.id
            for todo in optional
            if todo.status not in ("done", "abandoned", "blocked")
        ]
        if invalid_optional:
            raise AgentError(
                "RESULT_INCOMPLETE",
                f"optional result todos are still open: {', '.join(invalid_optional)}",
            )

        observations = self._result_observations(task_id)
        for todo in required:
            if not any(self._same_result_step(todo, observation) for observation in observations):
                raise AgentError(
                    "RESULT_INCOMPLETE",
                    f"no observation for required result todo {todo.id}",
                )

        verified: list[dict[str, Any]] = []
        for observation in observations:
            todo = self._result_todo_for_observation(result_todos, observation)
            computed = observation.result.get("computed") is not False
            if not computed:
                if todo is not None and not todo.required:
                    continue
                label = todo.id if todo is not None else "unplanned result"
                raise AgentError(
                    "RESULT_INCOMPLETE",
                    f"required result {label} was not computed",
                )
            item = self.harness.verify(observation)
            if not item.get("verified"):
                raise AgentError(
                    "RESULT_VERIFICATION_FAILED",
                    f"the domain verifier rejected {observation.tool!r}",
                )
            if not isinstance(item.get("result"), dict):
                raise AgentError(
                    "RESULT_INCOMPLETE",
                    f"the domain verifier returned no result for {observation.tool!r}",
                )
            verified.append(item)

        if not verified:
            raise AgentError("RESULT_INCOMPLETE", "no result observations to verify")

        # One verified observation keeps the historical single-result shape
        # (a single-result domain's field set). Multiple observations use a
        # deterministic list ordered by the committed event sequence.
        if len(verified) == 1:
            return verified[0]
        return {
            "verified": True,
            "verification": verified[0].get("verification", "runtime-recomputed"),
            "results": [dict(item["result"]) for item in verified],
        }

    def _same_result_step(self, todo: Any, observation: Observation) -> bool:
        """True when an observation is the step a result todo names.

        Binding is by *identity*: the tool, and the arguments that name the
        target (a path, a doc id, a URL). Arguments the proposer authors — file
        content, edit anchors — are skipped, because a model that writes a
        *better* artifact than the plan composed must not fail the run as
        RESULT_INCOMPLETE: the file exists, and its bytes are verified by hash
        against the receipt. Tools that declare no identity arguments keep the
        strict comparison.
        """
        if todo.tool != observation.tool:
            return False
        spec = None
        try:
            spec = self.harness.registry.get(todo.tool)
        except AgentError:
            spec = None
        if spec is None:
            return all(
                observation.arguments.get(key) == value
                for key, value in todo.arguments.items()
            )
        authored = {param.name for param in spec.params if not param.identity}
        declared = {param.name for param in spec.params}
        for key, value in todo.arguments.items():
            if key in declared and key in authored:
                continue
            if observation.arguments.get(key) != value:
                return False
        return True

    def _result_todo_for_observation(
        self,
        result_todos: list[Any],
        observation: Observation,
    ) -> Any | None:
        for todo in result_todos:
            if self._same_result_step(todo, observation):
                return todo
        return None

    def _result_observations(self, task_id: str) -> list[Observation]:
        """Read every committed observation produced by a declared result tool."""
        observations: list[Observation] = []
        for event in self.harness.store.events(task_id):
            if event["type"] != "tool_succeeded":
                continue
            detail = event["payload"].get("detail", {})
            if detail.get("tool") not in self.result_tools:
                continue
            observations.append(
                Observation(
                    tool=detail["tool"],
                    arguments=dict(detail.get("arguments") or {}),
                    result=dict(detail.get("result") or {}),
                    result_hash=detail.get("result_hash", ""),
                    tool_version=detail.get("tool_version", ""),
                )
            )
        return observations

    def _motion_observations(self, task_id: str) -> list[dict[str, Any]]:
        """Bindable motion/finalization observations from the committed chain."""
        observations: list[dict[str, Any]] = []
        for event in self.harness.store.events(task_id):
            if event["type"] != "tool_succeeded":
                continue
            detail = event["payload"].get("detail", {})
            if detail.get("tool") not in ("write_file", "edit_file", "motion_check"):
                continue
            observations.append({
                "tool": detail.get("tool"),
                "arguments": dict(detail.get("arguments") or {}),
                "result": dict(detail.get("result") or {}),
                "result_hash": str(detail.get("result_hash") or ""),
            })
        return observations

    def _request_goal_repair(
        self,
        task: Task,
        memory: WorkingMemory | None,
        plan: Plan,
        goal_result: dict[str, Any],
        round_no: int,
    ) -> Task | None:
        """Offer one bounded continuation round when a required outcome is missing.

        The host evaluates the workspace, records exactly what is missing and
        what partial artifacts exist, and lets the model act on that gap. No
        permission, budget or verification rule is relaxed: the next action is
        gated and charged normally, and exhaustion falls back to honest failure.
        """
        if memory is None or not self.plan_extension or not isinstance(goal_result, dict):
            return None
        missing = [
            {
                "id": str(item.get("id") or "")[:80],
                "kind": str(item.get("kind") or "")[:40],
                "label": str(item.get("label") or "")[:80],
                "path": str(item.get("path") or "")[:160],
                "status": str(item.get("status") or "")[:40],
                "message": str(item.get("message") or "")[:200],
            }
            for item in (goal_result.get("missing") or [])[:8]
            if isinstance(item, dict)
        ]
        if not missing:
            return None
        if self._decisions(task) >= self.max_rounds:
            return None
        try:
            snapshot = self.harness.budget(task).snapshot()
            if int(snapshot.get("calls_remaining", 0)) <= 0:
                return None
        except Exception:  # noqa: BLE001 — a missing budget façade is not a repair grant
            pass
        task_id = str(getattr(task, "id", "") or "")
        store = getattr(self.harness, "store", None)
        events = store.events(task_id) if task_id and store is not None else []
        previous = [
            event.get("payload", {}).get("detail") or {}
            for event in events if event.get("type") == "goal_repair_requested"
        ]
        attempt = 1 + len(previous)
        if attempt > MAX_GOAL_REPAIRS:
            return None
        artifacts = [
            {
                "path": str(item.get("path") or "")[:160],
                "kind": str(item.get("kind") or "")[:40],
                "bytes": int(item.get("bytes") or 0),
            }
            for item in (goal_result.get("artifacts") or [])[:8]
            if isinstance(item, dict)
        ]
        missing_ids = [item["id"] for item in missing]
        artifact_count = int(goal_result.get("artifact_count") or len(artifacts))
        stagnant = 0
        for detail in reversed(previous):
            if (detail.get("artifacts") == artifacts
                    and int(detail.get("artifact_count") or len(detail.get("artifacts") or [])) == artifact_count
                    and [
                        str(item.get("id") or "") for item in (detail.get("missing") or [])
                    ] == missing_ids):
                stagnant += 1
            else:
                break
        if stagnant >= MAX_GOAL_STAGNANT_GAPS:
            return None
        message = str(goal_result.get("summary") or "")[:300]
        feedback = {
            "round": int(round_no),
            "code": "GOAL_DELIVERABLE_MISSING",
            "message": message,
            "missing": missing,
            "artifacts": artifacts,
            "artifact_count": artifact_count,
        }
        memory.goal_feedback = [*(memory.goal_feedback or []), feedback][-2:]
        return self.harness.record(task, "goal_repair_requested", {
            "round": int(round_no),
            "attempt": attempt,
            "max_attempts": MAX_GOAL_REPAIRS,
            "code": "GOAL_DELIVERABLE_MISSING",
            "message": message,
            "missing": missing,
            "artifacts": artifacts,
            "artifact_count": artifact_count,
        })

    def _succeed(
        self,
        task: Task,
        verified: dict[str, Any],
        plan: Plan,
        obligation: dict[str, Any] | None = None,
        sources: dict[str, Any] | None = None,
        *,
        memory: WorkingMemory | None = None,
        round_no: int | None = None,
    ) -> Task:
        # Coding-contract gate (W2): a verified answer is not a compliant
        # delivery. The world — when this run carries a contract — re-hashes
        # the forbidden surface against its build-time baseline and re-checks
        # the declared deliverables, so terminal writes that bypassed the file
        # tools are caught here, not trusted away. Missing deliverables fail
        # INCOMPLETE; any forbidden-surface drift fails VIOLATED.
        world = getattr(self.harness, "world", None)
        motion_result: dict[str, Any] | None = None
        goal_result: dict[str, Any] | None = None
        verify_completion = getattr(world, "verify_completion", None)
        if callable(verify_completion):
            task_id = str(getattr(task, "id", "") or "")
            observations = (
                self._motion_observations(task_id)
                if task_id and getattr(self.harness, "store", None) is not None else []
            )
            gate_result = verify_completion(
                objective=str(getattr(task, "objective", "") or ""),
                observations=observations,
            )
            violations = list(gate_result.get("violations") or [])
            motion_result = gate_result.get("motion")
            goal_result = gate_result.get("goal")
        else:
            gate = getattr(world, "completion_gate", None)
            violations = list(gate() or []) if callable(gate) else []
        if violations:
            goal_missing = any(
                item.startswith("goal deliverable:") for item in violations
            )
            goal_only = all(
                item.startswith("goal deliverable:") for item in violations
            )
            if goal_only and goal_result is not None:
                current_round = int(round_no or self._decisions(task) or 0)
                repaired = self._request_goal_repair(
                    task, memory, plan, goal_result, current_round,
                )
                if repaired is not None:
                    return repaired
            breached = any(
                item.startswith("forbidden path") for item in violations
            )
            motion_only = all(item.startswith("motion quality:") for item in violations)
            code = (
                "CODING_CONTRACT_VIOLATED" if breached
                else "MOTION_QUALITY_NOT_VERIFIED" if motion_only
                else "GOAL_DELIVERABLE_MISSING" if goal_only
                else "CODING_CONTRACT_INCOMPLETE"
            )
            if goal_only and goal_result is not None:
                message = "；".join(
                    str(item.get("message") or item.get("label") or "")
                    for item in (goal_result.get("missing") or [])
                ) or str(goal_result.get("summary") or "用户目标尚未完成")
            else:
                message = "; ".join(violations)
            failure: dict[str, Any] = {
                "code": code,
                "message": message[:300],
                "retryable": False,
            }
            detail: dict[str, Any] = {
                "code": code,
                "violations": violations,
                "plan": plan.progress(),
            }
            if goal_result is not None:
                failure["goal"] = goal_result
                detail["goal"] = goal_result
            task = self.harness.finalize(
                task,
                "failed",
                failure=failure,
                event="task_failed",
                detail=detail,
            )
            self.observer.terminal(task, None)
            return task
        if "results" in verified:
            result = {
                "verified": True,
                "verification": verified.get("verification", "runtime-recomputed"),
                "results": [dict(item) for item in verified["results"]],
            }
        else:
            result = dict(verified["result"])
            result["verification"] = verified["verification"]
        result["plan"] = plan.progress()
        # What was independent here, and what was not, kept separate so a reader
        # never has to infer it. ``file_state`` is the artifact recompute; the
        # declared obligation (when there is one) is a re-executed *result*;
        # and no amount of hashing establishes that prose is true.
        result["file_state"] = verified.get("verification", "runtime-recomputed")
        result["obligations"] = [dict(obligation)] if obligation else []
        # Three separate questions, kept separate, because conflating them is
        # exactly how "the file was written" became "the work was correct".
        result["source_links"] = (sources or {}).get("status", "not-declared")
        result["sources"] = list((sources or {}).get("references") or [])
        result["evidence_unresolved"] = [
            dict(item) for item in ((sources or {}).get("unresolved") or [])
        ]
        result["semantic_truth"] = (sources or {}).get("semantic_truth", "not-verified")
        if sources and sources.get("note"):
            result["truth_note"] = sources["note"]
        if obligation:
            result["result_truth"] = "runtime-recomputed-command-result"
        else:
            result["result_truth"] = "no-result-obligation-declared"
        if goal_result is not None:
            # Keep the user-outcome verdict separate from the file-state and
            # command-result fields: this is the host's check that the
            # requested deliverable exists and matches its kind, not prose.
            result["goal"] = goal_result
        if motion_result:
            # Bind the final verdict to the exact artifact path/hash and the
            # host probe evidence that passed just before this transition.
            result["motion_verification"] = motion_result
            artifacts = motion_result.get("artifacts") or []
            if artifacts and isinstance(artifacts[0], dict) and artifacts[0].get("path"):
                result["artifact"] = {
                    "path": artifacts[0].get("path"),
                    "sha256": artifacts[0].get("sha256"),
                    "bytes": artifacts[0].get("bytes"),
                    "status": "已交付",
                }
        task = self.harness.finalize(task, "verifying", result=None, event="verification_started")
        task = self.harness.finalize(task, "succeeded", result=result, event="task_succeeded")
        self.observer.terminal(task, result)
        return task

    def _before_tool(self, task: Task, step: dict[str, Any], decision: Any,
                     round_no: int, *, preapproved: bool = False) -> tuple[Task, str, Any]:
        """Resolve the operator gate before dispatch.

        Returns ``(task, outcome, denial)`` where outcome is ``""`` (allowed),
        ``"terminal"`` (the operator stopped the run) or ``"deny"``.
        """
        if preapproved:
            # Set only for the exact step reconstructed from approval_granted.
            # Asking again would create a second approval for the same action.
            return task, "", None
        if self.control is None:
            return task, "", None
        approval = self.control.before_tool(
            round_no=round_no,
            task=task,
            step=step,
            decision=decision,
        )
        task = approval.task
        if approval.allowed:
            return task, "", None
        if approval.terminated:
            return task, "terminal", None
        return task, "deny", Denial(
            tool=step["tool"],
            code=approval.code or "OPERATOR_DENIED",
            reason=approval.reason or "operator denied the call",
        )

    def _deny(self, task: Task, decision: Any, plan: Plan) -> Task:
        task = self.harness.finalize(
            task,
            "denied",
            failure={"code": decision.code, "message": decision.reason, "retryable": False},
            event="tool_denied",
            detail={"tool": decision.tool, "code": decision.code, "plan": plan.progress()},
        )
        self.observer.terminal(task, None)
        return task

    def _goal_status_now(self, task: Task) -> dict[str, Any] | None:
        """Live host goal verdict for terminal failure records (never guesses)."""
        world = getattr(self.harness, "world", None)
        probe = getattr(world, "goal_status", None)
        if not callable(probe):
            return None
        try:
            status = probe(str(getattr(task, "objective", "") or ""))
        except Exception:  # noqa: BLE001 — a failed probe must not mask the real failure
            return None
        return status if isinstance(status, dict) else None

    def _reported_blocked(self, task: Task, plan: Plan, observation: Observation) -> Task:
        """The model says the evidence is insufficient; stop, do not re-ask.

        The system prompt allows this exit, and the tool is host-gated like any
        other. Continuing to pull unrelated todos after the model has declared
        the goal unreachable wastes budget and makes the declared stop a lie.
        The failure is still a failure: the verifier never runs, and the plan's
        own blocked reasons are preferred over the model's enum.
        """
        blocked = [todo.to_dict() for todo in plan.todos if todo.status == "blocked"]
        model_reason = str(observation.result.get("reason") or "insufficient_evidence")
        domain_reasons = "; ".join(item["reason"] for item in blocked if item.get("reason"))
        if domain_reasons:
            code, message = "INSUFFICIENT_EVIDENCE", domain_reasons
        elif model_reason == "budget_insufficient":
            code, message = "BUDGET_EXHAUSTED", "the remaining budget cannot cover the plan"
        else:
            code, message = "INSUFFICIENT_EVIDENCE", model_reason
        goal_status = self._goal_status_now(task)
        if goal_status and not goal_status.get("satisfied"):
            gap = "；".join(
                str(item.get("message") or item.get("label") or "")
                for item in (goal_status.get("missing") or [])
            )
            if gap:
                if model_reason == "insufficient_evidence" and not domain_reasons:
                    message = gap
                elif gap not in message:
                    message = f"{message}；{gap}" if message else gap
        failure: dict[str, Any] = {
            "code": code,
            "message": message[:300],
            "retryable": False,
        }
        detail: dict[str, Any] = {
            "code": "MODEL_REPORTED_BLOCKED",
            "model_reason": model_reason,
            "plan": plan.progress(),
            "blocked": blocked,
        }
        if goal_status is not None:
            failure["goal"] = goal_status
            detail["goal"] = goal_status
        task = self.harness.finalize(
            task,
            "failed",
            failure=failure,
            event="task_stopped",
            detail=detail,
        )
        self.observer.terminal(task, None)
        return task

    def _stop(self, task: Task, plan: Plan, code: str) -> Task:
        blocked = [todo.to_dict() for todo in plan.todos if todo.status == "blocked"]
        goal_status = self._goal_status_now(task)
        failure: dict[str, Any] = {
            "code": "INSUFFICIENT_EVIDENCE" if code == "PLAN_BLOCKED" else "PLAN_INCOMPLETE",
            "message": "; ".join(item["reason"] for item in blocked if item["reason"]) or "the plan has no remaining action",
            "retryable": False,
        }
        detail: dict[str, Any] = {"code": code, "plan": plan.progress(), "blocked": blocked}
        if goal_status is not None:
            failure["goal"] = goal_status
            detail["goal"] = goal_status
        task = self.harness.finalize(
            task,
            "failed",
            failure=failure,
            event="task_stopped",
            detail=detail,
        )
        self.observer.terminal(task, None)
        return task

    def _abort(self, task_id: str, error: AgentError) -> Task:
        task = self.harness.store.load(task_id)
        if task.status in ("succeeded", "denied", "failed", "recovery_required"):
            self.observer.terminal(task, None)
            return task
        diagnostics = dict(error.details or {})
        if error.code == "BUDGET_EXCEEDED" and diagnostics.get("provider_request_sent") is False:
            # The reservation failed before dispatch: record the fact explicitly
            # (no Provider request exists to reconcile) and keep the diagnostics.
            task = self.harness.record(
                task,
                "budget_reservation_rejected",
                {
                    "call_index": task.model.attempts,
                    "blocked_dimensions": list(diagnostics.get("blocked_dimensions") or []),
                    "provider_request_sent": False,
                },
            )
        failure = error.to_dict()
        if diagnostics:
            failure["diagnostics"] = diagnostics
        detail: dict[str, Any] = {
            "code": error.code,
            **({"diagnostics": diagnostics} if diagnostics else {}),
        }
        goal_status = self._goal_status_now(task)
        if goal_status is not None:
            failure["goal"] = goal_status
            detail["goal"] = goal_status
        task = self.harness.finalize(
            task,
            "failed",
            failure=failure,
            event="task_failed",
            detail=detail,
        )
        self.observer.terminal(task, None)
        return task
