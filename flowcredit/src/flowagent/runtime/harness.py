"""Single-action mechanics: propose, gate, execute, verify.

This is the smallest unit of the runtime. It knows how to ask a model for one
proposal, how to refuse it, how to run one read, and how to re-derive the final
answer independently. It deliberately knows nothing about *how many* rounds
happen — that is :mod:`flowagent.runtime.loop`.

The split matters for an interview question like "what stops the model from
looping forever?" The answer is not in this file; it is in the loop's round
budget and in the verifier's refusal to accept an unproven result.
"""

from __future__ import annotations

import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any, Callable, Protocol

from ..core.contracts import AgentError, Task, validate_plan
from ..core.context_budget import MODE_ENV, measure_request, policy_from_env
from ..core.receipts import ReceiptStore
from ..core.store import TaskStore
from ..providers.base import Proposal, Provider
from ..tools.base import EFFECT_READ, Observation
from ..tools.registry import ToolRegistry
from ..tools.trust import trust_for_tool
from .budget import Budget, BudgetLimits
from .permissions import GateDecision, Permissions
from .tool_outcome import TOOL_OUTCOME_UNKNOWN, classify as classify_outcome
from .budget import (
    SOURCE_ESTIMATE, USAGE_MISSING, USAGE_PARTIAL, USAGE_PRESENT,
    UsageFacts, classify_usage,
)

__all__ = ["Harness", "TraceObserver"]


class TraceObserver(Protocol):
    """Receives structured signals so the demo can render and record one run."""

    def round_start(self, round_no: int, budget: dict[str, Any]) -> None: ...
    def proposal(self, round_no: int, proposal: Proposal) -> None: ...
    def gate(self, round_no: int, decision: GateDecision) -> None: ...
    def observation(self, round_no: int, observation: Observation) -> None: ...
    def round_end(self, round_no: int, budget: dict[str, Any]) -> None: ...
    def terminal(self, task: Task, result: dict[str, Any] | None) -> None: ...


def _price_missing_cost(facts: UsageFacts, proposal: Proposal) -> UsageFacts:
    """Book a host-priced cost when the provider reported tokens but no price.

    The raw usage block is the only place a provider states its own cost. A
    figure outside it was computed by the host from its reviewed price
    snapshot, so the source says ``estimate`` and the two are never conflated
    — the rule Chat already applies. Without a positive figure the cost stays
    unknown and the reservation stands; a missing price is never booked as 0.
    """
    if (facts.status != USAGE_PARTIAL or facts.tokens is None
            or facts.cost_microusd is not None):
        return facts
    computed = getattr(proposal, "cost_microusd", None)
    if isinstance(computed, bool) or not isinstance(computed, int) or computed <= 0:
        return facts
    return UsageFacts(
        facts.status,
        tokens=facts.tokens,
        cost_microusd=computed,
        source=SOURCE_ESTIMATE,
        reported=tuple(facts.reported) + ("cost(computed)",),
        note="tokens reported; cost computed from the host price snapshot",
    )


def _proposal_usage_facts(proposal: Proposal) -> UsageFacts:
    """Read a proposal's usage the one way every entry does.

    A proposal without a raw usage block but with numbers (the offline mock, and
    older providers) is still a *reported* figure; a proposal that arrived with
    no usage at all is MISSING and keeps its reservation. The verdict is stamped
    back onto the proposal so the receipt states what was believed.
    """
    raw = getattr(proposal, "usage", None)
    if isinstance(raw, dict):
        facts = _price_missing_cost(classify_usage(raw), proposal)
    elif getattr(proposal, "usage_missing", False):
        facts = UsageFacts(USAGE_MISSING, note="reply arrived without a usage block")
    elif proposal.cost_microusd or proposal.tokens:
        facts = UsageFacts(USAGE_PRESENT, tokens=int(proposal.tokens),
                           cost_microusd=int(proposal.cost_microusd),
                           note="provider reported numbers without a raw block")
    else:
        facts = classify_usage({})
    try:
        proposal.usage_status = facts.status
        proposal.usage_source = facts.source
    except Exception:  # noqa: BLE001 — a frozen stub keeps its own defaults
        pass
    return facts


class Harness:
    """Executes exactly one proposal at a time against a durable task."""

    #: Conservative reservation charged before a model call is dispatched.
    RESERVED_TOKENS = 1_000
    RESERVED_COST_MICROUSD = 500

    #: Dispatches per round. The second one exists because truncated JSON,
    #: dropped transports and a structurally invalid plan are transient
    #: model-side failures, not task-level verdicts; it is charged like any
    #: other dispatch and the retry prompt carries the rejection reason.
    PROPOSAL_ATTEMPTS = 2
    RETRYABLE_PROPOSAL_CODES = frozenset({
        "PROPOSAL_MALFORMED",
        "MODEL_CALL_FAILED",
        "BUDGET_EXHAUSTED_REASONING",
        "EMPTY_CONTENT",
        "PLAN_SCHEMA_INVALID",
        "PLAN_ADDITION_INVALID",
        "EVIDENCE_INVALID",
    })

    def __init__(
        self,
        *,
        store: TaskStore,
        registry: ToolRegistry,
        provider: Provider,
        world: Any,
        limits: BudgetLimits,
        receipts: ReceiptStore,
        verifier: Callable[[Observation], dict[str, Any]] | None = None,
        state_fn: Callable[[Any], dict[str, Any]] | None = None,
        instruction: str | None = None,
        prompt_profile: str | None = None,
        plan_extension: bool = False,
        verification: Any = None,
        family_scope: str = "",
        one_call_slack: bool = False,
    ) -> None:
        self.store = store
        self.registry = registry
        self.provider = provider
        self.world = world
        self.limits = limits
        self.receipts = receipts
        #: A top-level run guards its task family: own charges + child grants
        #: share one envelope. Child runs pass no family scope.
        self.family_scope = str(family_scope or "")
        #: Outcome-oriented admission (see ``Budget(one_call_slack=...)``): a
        #: call goes while usage is under the token/cost ceiling, and the run
        #: stops once it has crossed. The host that builds the harness decides
        #: who gets it; child grants and frozen workloads keep the fit rule.
        self.one_call_slack = bool(one_call_slack)
        self.verifier = verifier
        #: The domain's memory state view (see DomainModule.summarize_state);
        #: working memory calls it instead of knowing tool names.
        self.state_fn = state_fn
        #: The domain's protocol wording for the planner (see
        #: DomainModule.instruction). ``None`` keeps the read-only default the
        #: finance reference workload is frozen against.
        self.instruction = instruction
        #: The system-prompt profile this run is bound by (see
        #: :mod:`flowagent.providers.prompt`). ``None`` selects the default and,
        #: more importantly, emits no selector into the context — which is what
        #: keeps finance contexts byte-identical to the frozen SFT set.
        self.prompt_profile = prompt_profile
        #: How many actions one validated proposal may contain. Derived from the
        #: prompt profile so the parser bound and the loop bound cannot drift:
        #: the one-action default stays 1, ``general-fast`` executes all four.
        from ..providers.prompt import PROMPT_PROFILES

        profile = PROMPT_PROFILES.get(prompt_profile or "")
        self.max_steps = profile.max_steps if profile is not None else 1
        #: Fast profiles ask the model to commit to a plan first (native:
        #: submit_plan tool call; JSON: additions field).
        self.plan_tool = bool(profile.plan_tool) if profile is not None else False
        #: Narrow profiles can ask the loop to stop a read-only stall.
        self.stall_guard = bool(getattr(profile, "stall_guard", False)) if profile is not None else False
        #: Native function calling needs the registry schemas at the provider
        #: boundary. They are attached once, outside the prompt context, so the
        #: user message does not duplicate every tool schema on every round.
        self.native_tools = bool(profile.native_tools) if profile is not None else False
        if self.native_tools:
            from ..providers.tool_schema import to_openai_tools

            setter = getattr(provider, "set_native_tools", None)
            if callable(setter):
                setter(to_openai_tools(registry))
        #: Whether the model may propose additional plan todos (see
        #: DomainModule.plan_extension). Carried on the harness so every caller
        #: that builds one — demo, console, tests — gets the domain's own
        #: answer instead of having to repeat it.
        self.plan_extension = plan_extension
        #: The declared result obligation this task must satisfy, or ``None``.
        #: A :class:`~flowagent.runtime.verification.VerificationScope`: the
        #: loop dispatches its obligation through the ordinary gate/budget/event
        #: path and the domain judges the observation. ``None`` means the task
        #: declared no engineering-result obligation, and then the terminal
        #: result must say that only file state was verified.
        self.verification = verification

    # ------------------------------------------------------------------ setup

    def create(
        self,
        *,
        task_id: str,
        objective: str,
        principal: str,
        binding: dict[str, Any],
        allowed_tools: list[str],
        grant: dict[str, Any],
    ) -> Task:
        task = Task(
            id=task_id,
            principal=principal,
            objective=objective,
            binding=binding,
            allowed_tools=list(allowed_tools),
            model_grant=dict(grant),
        )
        return self.store.create(task)

    def record_recall(self, task: Task, hits: list[dict[str, Any]]) -> Task:
        """Freeze the old-case lookup into the chain before the first proposal.

        Memory is a read, but an invisible one would break replay: a resumed
        run would query a different index and see a different prompt. Writing
        the hits as an event makes the recall itself auditable and replayable.
        """
        if not hits:
            return task
        return self.store.save(
            task,
            expected_sequence=task.sequence,
            event_type="memory_recalled",
            detail={"query": task.objective, "hits": list(hits), "count": len(hits)},
        )

    def budget(self, task: Task) -> Budget:
        return Budget(
            self.store, f"task:{task.id}", self.limits,
            family_scope=self.family_scope,
            one_call_slack=self.one_call_slack,
        )

    def permissions(self, task: Task) -> Permissions:
        """The gate for this task: effects come from the grant, not the tool.

        A grant without ``allowed_effects`` keeps the Phase 1 read-only promise;
        naming wider classes there is a host decision recorded in the task
        binding and visible in every trace.
        """
        effects = task.model_grant.get("allowed_effects") or (EFFECT_READ,)
        return Permissions(self.registry, task.allowed_tools, task.model_grant, effects)

    # -------------------------------------------------------------- mechanics

    def propose(self, task: Task, context: dict[str, Any]) -> tuple[Task, Proposal | None]:
        """Ask the configured provider for one proposal."""
        return self._propose(task, context, self.provider)

    def propose_with(
        self,
        task: Task,
        context: dict[str, Any],
        provider: Provider,
    ) -> tuple[Task, Proposal | None]:
        """Ask a specific policy adapter for one proposal.

        Packet mode needs a provider constructed per round (it carries the
        candidate menu). The state-machine, budget and receipt semantics are
        identical to :meth:`propose`.
        """
        return self._propose(task, context, provider)

    def _propose(
        self,
        task: Task,
        context: dict[str, Any],
        provider: Provider,
    ) -> tuple[Task, Proposal | None]:
        """Ask the model for one proposal and commit it as a plan-less round.

        The plan is *not* written into ``task.plan``: in loop mode each round is
        a fresh proposal, and the task-level plan is reserved for the single-shot
        path. Keeping them separate is what lets the store keep enforcing "a
        validated plan is immutable" without blocking round two.

        Returns ``(task, None)`` when the round ended without a usable proposal.
        The caller must treat the returned task as terminal in that case.
        """
        # One identity per *logical* model call. Application-level retries (a
        # new round) mint a new id; transport retries inside one dispatch share
        # it. This is the join key between the chain, the ledger and receipts.
        model_call_id = f"mc-{secrets.token_hex(8)}"
        first = task.status == "created"
        if first:
            task = self._commit(
                task,
                task.advance("planning").with_model(status="started", attempts=task.model.attempts + 1),
                "model_started",
                {"round": context["round"], "model_call_id": model_call_id},
            )
        else:
            # Every round is a fresh call: validated -> started. Keeping the old
            # "validated" state would make a timeout in round two illegal.
            task = self._commit(
                task,
                task.with_model(status="started", attempts=task.model.attempts + 1),
                "model_started",
                {"round": context["round"], "model_call_id": model_call_id},
            )

        intent = self._intent(task, context)
        call_context = {**context, "intent": intent}
        try:
            provider.model_call_id = model_call_id  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — a frozen provider simply does not use it
            pass
        if self.native_tools:
            # Advertise only what this task may actually call. A tool the gate
            # would deny must not appear in the schema list: the model cannot
            # "try" an unjailed terminal just because it is registered.
            from ..providers.openai_compat import SUBMIT_PLAN_SCHEMA
            from ..providers.tool_schema import to_openai_tools

            setter = getattr(provider, "set_native_tools", None)
            if callable(setter):
                schema_allowed = set(task.allowed_tools)
                stage_allowed = context.get("native_tools_allowed")
                if stage_allowed is not None:
                    # A capability may expose fewer schemas for one stage without
                    # mutating the task's immutable authorization grant.
                    schema_allowed &= {str(name) for name in stage_allowed}
                schemas = to_openai_tools(self.registry, allowed=schema_allowed)
                if self.plan_tool:
                    schemas = [*schemas, SUBMIT_PLAN_SCHEMA]
                setter(schemas)

        # One paid retry for transient/parse failures. A truncated JSON body,
        # a dropped transport or a structurally invalid plan is not evidence
        # that the task is unsalvageable; the second dispatch is charged like
        # any other call, the failed first one is never refunded, and the
        # rejection reason travels in the retry context so the model can fix
        # the shape instead of repeating it.
        from ..providers.prompt import prompt_profile_for
        context_policy = None
        if (os.environ.get(MODE_ENV, "off").strip() != "off"
                and not prompt_profile_for(call_context).frozen):
            try:
                context_policy = policy_from_env(os.environ)
            except (ValueError, KeyError) as error:
                raise AgentError("CONTEXT_CONFIG_INVALID", str(error)) from error
        retry_feedback: dict[str, Any] | None = None
        for attempt in range(1, self.PROPOSAL_ATTEMPTS + 1):
            attempt_context = (
                {**call_context, "retry_feedback": retry_feedback}
                if retry_feedback is not None else call_context
            )
            if context_policy is not None:
                adapter = getattr(provider, "context_capacity_request", None)
                if not callable(adapter):
                    task = self.record(task, "context_budget_assessed", {
                        "round": context["round"], "attempt": attempt,
                        "model_call_id": model_call_id, "mode": context_policy.mode,
                        "status": "UNSUPPORTED", "provider_request_sent": False,
                    })
                    if context_policy.mode == "enforce":
                        raise AgentError("CONTEXT_ADAPTER_UNSUPPORTED",
                                         "provider has no context capacity adapter")
                else:
                    messages, tools, completion = adapter(attempt_context)
                    report = measure_request(messages, tools).assess(
                        context_policy.budget(completion), context_policy.mode)
                    task = self.record(task, "context_budget_assessed", {
                        "round": context["round"], "attempt": attempt,
                        "model_call_id": model_call_id, **report,
                    })
                    if report["estimated_overflow_tokens"] and context_policy.mode == "enforce":
                        raise AgentError("CONTEXT_CAPACITY_EXCEEDED",
                                         "estimated request exceeds configured capacity; no request dispatched",
                                         details=report)
            # Charge before dispatch. A provider that never answers still costs.
            # Providers may declare a context-aware upper bound; local providers
            # fall back to the historical constants.
            reserve = getattr(provider, "reserve", None)
            if callable(reserve):
                reserve_tokens, reserve_cost = reserve(attempt_context)
            else:
                reserve_tokens = int(getattr(provider, "reserve_tokens", self.RESERVED_TOKENS))
                reserve_cost = int(getattr(provider, "reserve_cost_microusd", self.RESERVED_COST_MICROUSD))
            reserve_tokens = int(reserve_tokens)
            reserve_cost = int(reserve_cost)
            # The transport retry sink reads these attributes on ``started``.
            # Publish the *context-aware* reservation used for this logical
            # call so a retry is priced with the same estimate, not a stale
            # constructor default.
            try:
                provider.reserve_tokens = reserve_tokens
                provider.reserve_cost_microusd = reserve_cost
            except Exception:  # noqa: BLE001 — a frozen provider simply ignores it
                pass
            self.budget(task).charge_call(
                tokens=reserve_tokens,
                cost_microusd=reserve_cost,
                model_call_id=model_call_id,
                source="work-model",
            )

            try:
                proposal = provider.propose(attempt_context)
            except AgentError as error:
                if attempt < self.PROPOSAL_ATTEMPTS and error.code in self.RETRYABLE_PROPOSAL_CODES:
                    retry_feedback = self._retry_feedback(error)
                    task = self._retry_proposal(task, context, attempt, error)
                    continue
                return self._unknown(task, intent, error), None

            try:
                # The rule lives in Budget.settle_usage. A provider that answered
                # without usage keeps its reservation; a priced reply settles to
                # its reported numbers (overruns included, never clipped).
                facts = _proposal_usage_facts(proposal)
                self.budget(task).settle_usage(
                    facts,
                    reserved_tokens=reserve_tokens,
                    reserved_cost_microusd=reserve_cost,
                    model_call_id=model_call_id,
                    source="work-model",
                )
                plan = validate_plan(proposal.plan)
            except AgentError as error:
                if attempt < self.PROPOSAL_ATTEMPTS and error.code in self.RETRYABLE_PROPOSAL_CODES:
                    retry_feedback = self._retry_feedback(error)
                    task = self._retry_proposal(task, context, attempt, error)
                    continue
                # A response arrived and it was illegal. That is a confirmed failure,
                # not an unknown one: we know exactly what the model said.
                failed = task.with_model(status="failed", receipt=proposal.receipt())
                failed.failure = {"code": error.code, "message": error.message, "retryable": False}
                return self._commit(task, failed.advance("failed"), "model_invalid", {"code": error.code}), None

            updated = task.with_model(
                status="validated",
                proposal=plan.to_dict(),
                receipt=proposal.receipt(),
            )
            if first:
                updated = updated.advance("planned")
            try:
                return self._commit(task, updated, "plan_validated", {"plan": plan.to_dict(), "round": context["round"]}), proposal
            except TypeError as error:
                # The integrity layer rejected the model-authored body (e.g. a
                # float where the runtime requires int micro-units or basis
                # points). The model said it, so this is a confirmed failure,
                # not an unknown outcome — but one retry may still produce a
                # well-formed body.
                if attempt < self.PROPOSAL_ATTEMPTS:
                    error = AgentError(
                        "PROPOSAL_MALFORMED",
                        f"plan body rejected by integrity layer: {error}",
                    )
                    retry_feedback = self._retry_feedback(error)
                    task = self._retry_proposal(task, context, attempt, error)
                    continue
                failed = task.with_model(status="failed", receipt=proposal.receipt())
                failed.failure = {
                    "code": "PROPOSAL_MALFORMED",
                    "message": f"plan body rejected by integrity layer: {error}",
                    "retryable": False,
                }
                return (
                    self._commit(
                        task,
                        failed.advance("failed"),
                        "model_invalid",
                        {"code": "PROPOSAL_MALFORMED"},
                    ),
                    None,
                )
        raise AssertionError("proposal loop must return on its last attempt")

    def _retry_feedback(self, error: AgentError) -> dict[str, Any]:
        """The context block the retry dispatch carries.

        Without this, a plan-shape error is retried with the exact same prompt
        and the model has no reason to answer differently. The block is
        context, not a chain event: the chain already records the
        ``proposal_retry`` with the same code and message.
        """
        if error.code in ("BUDGET_EXHAUSTED_REASONING", "EMPTY_CONTENT"):
            instruction = (
                "Your previous reply produced no tool call. This retry has a "
                "larger completion budget. Reply with exactly one executable "
                "tool call now; do not write prose, a plan, or only reasoning."
            )
        elif error.code == "EVIDENCE_INVALID":
            instruction = (
                "Your previous reply was rejected because its optional `evidence` "
                "field was malformed. Omit `evidence` entirely unless every entry "
                "has claim, tool, path and a real 64-character lowercase hex sha256 "
                "copied from an existing observation; never invent, abbreviate or "
                "use a placeholder hash. Reply again with one valid executable proposal."
            )
        else:
            cap = min(6, max(1, int(self.max_steps or 1)))
            width = "exactly one step" if cap == 1 else f"1-{cap} steps"
            instruction = (
                f"Reply again with one valid proposal ({width}); each step needs "
                "id, tool and an object of arguments. Native mode: call at least "
                "one executable tool; submit_plan alone is not an action. Do not "
                "answer in prose."
            )
        return {
            "reason": "your previous reply was rejected before execution",
            "code": error.code,
            "message": error.message[:300],
            "instruction": instruction,
        }

    def _retry_proposal(
        self,
        task: Task,
        context: dict[str, Any],
        failed_attempt: int,
        error: AgentError,
    ) -> Task:
        """Record one paid retry before dispatching the same round again."""
        return self._commit(
            task,
            task,
            "proposal_retry",
            {
                "round": context["round"],
                "attempt": failed_attempt + 1,
                "cause": error.code,
                "message": error.message,
            },
        )

    def auto_step(
        self,
        task: Task,
        step: dict[str, Any],
        *,
        round_no: int,
        candidate_id: str = "",
        packet_hash: str = "",
    ) -> Task:
        """Commit a host-selected action without a model call.

        Only legal when the Action Compiler found exactly one candidate. It
        still advances the task state machine and writes an ``auto_action``
        event, so replay and audit see why no model was asked.
        """
        detail = {
            "round": round_no,
            "candidate_id": candidate_id,
            "packet_hash": packet_hash,
            "step": dict(step),
        }
        if task.status == "created":
            task = self._commit(task, task.advance("planning"), "auto_planning", detail)
        if task.status == "planning":
            return self._commit(task, task.advance("planned"), "auto_action", detail)
        if task.status in ("planned", "running"):
            return self._commit(task, task, "auto_action", detail)
        raise AgentError("AUTO_STEP_BLOCKED", f"cannot auto-step from {task.status}")

    def reconcile(self, task: Task, receipt_ref: str) -> Task:
        """Resolve an unknown outcome with a signed, matching receipt.

        This is the *receipt* exit from ``recovery_required``; the other is
        :meth:`recover_unknown` with no matching receipt, which explicitly
        re-issues a new round. Neither re-sends the disputed call, refunds the
        reservation, nor accepts a receipt for a different round.
        """
        if task.status != "recovery_required":
            raise AgentError("RECONCILIATION_BLOCKED", f"task is {task.status}, not recovery_required")
        payload = self.receipts.load(receipt_ref)
        intent = payload.get("intent") or {}
        if intent.get("task_id") != task.id:
            raise AgentError("MODEL_RECEIPT_MISMATCH", "receipt belongs to a different task")
        if intent.get("round") != task.model.attempts:
            raise AgentError(
                "MODEL_RECEIPT_MISMATCH",
                f"receipt is for round {intent.get('round')}, task is waiting on round {task.model.attempts}",
            )
        plan = validate_plan(payload["plan"])
        updated = task.with_model(
            status="validated",
            proposal=plan.to_dict(),
            receipt={"provider": payload.get("usage", {}).get("provider", "reconciled"), "external_billing": "not-verified"},
            receipt_ref=receipt_ref,
        )
        updated.failure = None
        return self._commit(task, updated.advance("running"), "model_reconciled", {"receipt_ref": receipt_ref})

    def recover_unknown(self, task: Task, *, operator: str) -> Task:
        """Operator-confirmed exit from a call whose outcome is unknown.

        Two paths, and only two:

        * a **verified receipt** for this exact task/round exists -> the existing
          :meth:`reconcile` path. No new dispatch, no second charge, the old
          round's answer is used as-is.
        * **no receipt** -> an explicit ``model_reissued`` event that names the
          operator, the unknown round, the absent receipt and the risk of
          double billing. The old round stays unknown (it is never refunded or
          guessed successful); the task returns to ``running`` so the loop
          prices and dispatches a brand-new round.

        The guard is intentionally narrow. A ``failed`` task, a tool-side
        unknown, or any other failure code has its own recovery semantics and
        must not be routed through this entry point.
        """
        if task.status != "recovery_required":
            raise AgentError(
                "RECOVERY_BLOCKED",
                f"task is {task.status}, not recovery_required",
            )
        failure = task.failure or {}
        if failure.get("code") != "MODEL_OUTCOME_UNKNOWN":
            raise AgentError(
                "RECOVERY_BLOCKED",
                f"failure is {failure.get('code') or 'none'}, not MODEL_OUTCOME_UNKNOWN",
            )
        unknown_round = int(failure.get("intent_round") or task.model.attempts)
        ref = self.receipts.find_intent(task.id, unknown_round)
        if ref:
            return self.reconcile(task, ref)

        detail = {
            "by": operator,
            "unknown_round": unknown_round,
            "receipt_ref": "",
            "risk": "possible double billing",
        }
        cleared = replace(task, failure=None)
        # unknown -> reissued, then reissued -> started when the next round is
        # priced by the loop. `validated` would claim we had an answer; we do not.
        cleared = cleared.with_model(status="reissued")
        return self._commit(task, cleared.advance("running"), "model_reissued", detail)

    def transition(self, task: Task, status: str, event: str, detail: dict[str, Any] | None = None) -> Task:
        """Move the task to a non-terminal status and record why.

        Used by operator controls for ``paused`` around an approval. The
        transition table still decides what is legal; this method only owns the
        event and the sequence bookkeeping.
        """
        return self._commit(task, task.advance(status), event, detail or {})

    def resume(self, task: Task, *, detail: dict[str, Any] | None = None) -> Task:
        """Return a failed task to running so a new loop can continue it.

        Budget exhaustion is the motivating case: the call counters live in the
        store, so raising the limits and resuming continues from the same round
        instead of replaying the reads that were already paid for.
        """
        if task.status != "failed":
            raise AgentError("RESUME_BLOCKED", f"task is {task.status}, not failed")
        cleared = replace(task, failure=None)
        return self._commit(task, cleared.advance("running"), "task_resumed", detail or {})

    def resume_with_budget(
        self,
        task: Task,
        *,
        resume_detail: dict[str, Any],
        budget_detail: dict[str, Any],
    ) -> Task:
        """Resume and record the approved limits in the same transaction."""
        if task.status != "failed":
            raise AgentError("RESUME_BLOCKED", f"task is {task.status}, not failed")
        cleared = replace(task, failure=None)
        running = cleared.advance("running")
        return self._commit_many(task, running, [
            ("task_resumed", resume_detail),
            ("budget_adjusted", budget_detail),
        ])

    def _intent(self, task: Task, context: dict[str, Any]) -> dict[str, Any]:
        """Describe one call precisely enough that a receipt can only match it."""
        from ..core.hashing import digest

        return {
            "task_id": task.id,
            "round": task.model.attempts,
            "objective": task.objective,
            "state_hash": digest(context.get("state", {})),
        }

    def _unknown(self, task: Task, intent: dict[str, Any], error: AgentError) -> Task:
        """Record an unknown outcome without retrying or refunding."""
        updated = task.with_model(status="unknown")
        updated.failure = {
            "code": "MODEL_OUTCOME_UNKNOWN",
            "cause": error.code,
            "retryable": False,
            "intent_round": intent["round"],
        }
        return self._commit(
            task,
            updated.advance("recovery_required"),
            "model_unknown",
            {"cause": error.code, "message": error.message},
        )

    def gate(self, task: Task, step: dict[str, Any]) -> GateDecision:
        """Ask the host gate about one step. Never raises for a denial."""
        return self.permissions(task).gate(step["tool"], step.get("arguments") or {})

    def execute(self, task: Task, step: dict[str, Any], *, round_no: int = 0) -> tuple[Task, Observation]:
        """Run one gated read and commit the observation.

        The full result is written into the event payload, not just its hash.
        Without that, a process that dies mid-task could not rebuild what it had
        already learned, and resuming would repeat every read.

        A tool that raises with ``details={"outcome": "unknown"}`` was
        dispatched and never answered. That is not a confirmed failure: the
        same discipline as a model-side unknown applies — the read stays
        charged, the step is never re-sent, and the task ends in a state whose
        code says *unknown*, so no downstream reader mistakes it for a clean
        refusal. Reconciliation for tool-side unknowns (a signed out-of-band
        result, as model receipts do) is deliberately not invented here.
        """
        if task.status == "planned":
            task = self._commit(task, task.advance("running"), "execution_started", {})

        tool_call_id = f"tc-{secrets.token_hex(8)}"
        self.budget(task).charge_read(tool_call_id=tool_call_id, source="work-tool")
        task = self._commit(
            task,
            task,
            "tool_started",
            {"tool": step["tool"], "arguments": step.get("arguments") or {},
             "round": round_no, "tool_call_id": tool_call_id},
        )
        try:
            observation = self.registry.execute(step["tool"], step.get("arguments") or {})
        except AgentError as error:
            unknown = classify_outcome(step["tool"], error)
            if unknown is not None:
                # The rule lives in ``runtime.tool_outcome``; this entry only
                # decides where to record it and which transition follows.
                task = self._commit(task, task, "tool_unknown",
                                    unknown.chain_detail(round=round_no))
                failed = task
                failed.failure = {**unknown.failure(), "intent_round": round_no}
                self._commit(task, failed.advance("failed"), "task_failed",
                             unknown.failure())
                raise
            failed = task
            failed.failure = error.to_dict()
            failed = self._commit(failed, failed, "tool_failed", {
                "code": error.code,
                "tool": step["tool"],
                "arguments": step.get("arguments") or {},
                "round": round_no,
            })
            raise
        spec = self.registry.get(step["tool"])
        audit = spec.audit(observation.result) if spec.audit is not None else None
        events: list[tuple[str, dict[str, Any]]] = [
            ("tool_succeeded", self._success_detail(observation, round_no)),
        ]
        if audit is not None:
            events.append((audit.event, audit.detail))
        task = self._commit_many(task, task, events)
        if audit is not None and audit.apply is not None:
            try:
                audit.apply()
            except AgentError:
                raise
            except Exception as error:  # noqa: BLE001 — the chain is committed
                raise AgentError(
                    "BUDGET_APPLY_FAILED",
                    f"the adjustment was recorded but could not be applied: {error}",
                ) from error
        return task, observation

    def complete_started_tool(
        self, task: Task, observation: Observation, *, round_no: int = 0,
    ) -> Task:
        """Complete a tool whose start was committed before a process restart.

        The start was already charged and validated. Only a matching running
        task and the latest identical ``tool_started`` event may use this path;
        no handler, budget charge or second start is repeated.
        """
        events = self.store.events(task.id)
        started = events[-1] if events else {}
        payload = (started.get("payload") or {}).get("detail") or {}
        if (
            task.status != "running"
            or task.model.status != "validated"
            or started.get("type") != "tool_started"
            or payload.get("tool") != observation.tool
            or (payload.get("arguments") or {}) != (observation.arguments or {})
        ):
            raise AgentError(
                "INVALID_TOOL_RECOVERY",
                "the observation does not match the latest committed tool start",
            )
        return self._commit(
            task, task, "tool_succeeded", self._success_detail(observation, round_no),
        )

    @staticmethod
    def _success_detail(observation: Observation, round_no: int) -> dict[str, Any]:
        return {
            "tool": observation.tool,
            "arguments": observation.arguments,
            "result": observation.result,
            "result_hash": observation.result_hash,
            "tool_version": observation.tool_version,
            "round": round_no,
            # P0-2 增量字段:旧链无此键,读取按 EXTERNAL_UNTRUSTED 缺省,
            # 哈希校验不受影响(新事件才携带)。
            "trust": trust_for_tool(observation.tool).value,
        }

    @staticmethod
    def _failure_detail(step: dict[str, Any], error: AgentError,
                        round_no: int) -> dict[str, Any]:
        return {
            "code": error.code,
            "tool": step["tool"],
            "arguments": step.get("arguments") or {},
            "round": round_no,
        }

    def execute_read_batch(
        self,
        task: Task,
        steps: list[dict[str, Any]],
        *,
        round_no: int = 0,
    ) -> tuple[Task, list[tuple[dict[str, Any], Observation | None, AgentError | None]]]:
        """Dispatch a local read-only batch concurrently, commit it in order.

        Governance order is preserved even though the handlers overlap:

        1. the read budget is checked for the whole batch before anything starts;
        2. every step is charged and gets a ``tool_started`` event before dispatch;
        3. handlers run in a bounded pool;
        4. the caller commits outcomes in the original proposal order.

        Only pure local reads use this path (the loop filters the tool set).
        A sibling failure does not erase other completed reads: the caller
        commits every outcome, then applies the normal recovery/abort policy.
        """
        if task.status == "planned":
            task = self._commit(task, task.advance("running"), "execution_started", {})
        budget = self.budget(task)
        if budget.snapshot()["reads_remaining"] < len(steps):
            raise AgentError(
                "BUDGET_EXCEEDED",
                "read budget cannot cover the whole parallel batch",
                details={"dimension": "reads"},
            )
        for step in steps:
            tool_call_id = f"tc-{secrets.token_hex(8)}"
            budget.charge_read(tool_call_id=tool_call_id, source="work-tool")
            task = self._commit(task, task, "tool_started", {
                "tool": step["tool"],
                "arguments": step.get("arguments") or {},
                "round": round_no,
                "tool_call_id": tool_call_id,
            })
        workers = max(1, min(4, len(steps)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fcode-read") as pool:
            futures = [
                pool.submit(self.registry.execute, step["tool"], step.get("arguments") or {})
                for step in steps
            ]
            outcomes = []
            for step, future in zip(steps, futures):
                try:
                    outcomes.append((step, future.result(), None))
                except AgentError as error:
                    outcomes.append((step, None, error))
                except Exception as error:  # noqa: BLE001 — a handler bug is a tool failure
                    outcomes.append((
                        step, None,
                        AgentError("TOOL_EXECUTION_FAILED", str(error)),
                    ))
        return task, outcomes

    def finish_batch_success(self, task: Task, step: dict[str, Any],
                             observation: Observation, *, round_no: int = 0) -> Task:
        return self._commit(
            task, task, "tool_succeeded",
            self._success_detail(observation, round_no),
        )

    def finish_batch_error(self, task: Task, step: dict[str, Any], error: AgentError,
                           *, round_no: int = 0) -> tuple[Task, bool]:
        """Commit one failed sibling; ``True`` means the task is terminal."""
        unknown = classify_outcome(step["tool"], error)
        if unknown is not None:
            task = self._commit(task, task, "tool_unknown",
                                unknown.chain_detail(round=round_no))
            failed = task
            failed.failure = {**unknown.failure(), "intent_round": round_no}
            task = self._commit(task, failed.advance("failed"), "task_failed",
                                unknown.failure())
            return task, True
        failed = task
        failed.failure = error.to_dict()
        return self._commit(
            failed, failed, "tool_failed",
            self._failure_detail(step, error, round_no),
        ), False

    def verify(self, observation: Observation) -> dict[str, Any]:
        """Delegate independent recomputation to the domain module.

        The kernel does not know how to check a number, a file state or an
        external fact; it only knows that a result is not accepted on the
        model's word. The module supplies the recomputation.
        """
        if self.verifier is None:
            raise AgentError("RESULT_INCOMPLETE", "no verifier is configured for this harness")
        return self.verifier(observation)

    # ------------------------------------------------------------------ helper

    def record(self, task: Task, event: str, detail: dict[str, Any] | None = None) -> Task:
        """Persist a non-terminal change (a plan revision, say) as its own event.

        The plan is state the agent acts on, so it belongs in the chain rather
        than in a side table: a revision that is not recorded cannot be audited.
        """
        return self._commit(task, task, event, detail or {})

    def finalize(
        self,
        task: Task,
        status: str,
        *,
        result: dict[str, Any] | None = None,
        failure: dict[str, Any] | None = None,
        event: str = "task_finished",
        detail: dict[str, Any] | None = None,
    ) -> Task:
        """Move a task to a terminal state and commit it.

        Kept public because the loop owns termination policy while the harness
        owns the mechanics of writing it down.
        """
        updated = task.advance(status)
        if result is not None:
            updated.result = result
        if failure is not None:
            updated.failure = failure
        return self._commit(task, updated, event, detail or {})

    def _commit(self, previous: Task, updated: Task, event: str, detail: dict[str, Any]) -> Task:
        """Advance the sequence and write one event plus the new body."""
        expected = previous.sequence
        return self.store.save(updated, expected, event, detail)

    def _commit_many(
        self,
        previous: Task,
        updated: Task,
        events: list[tuple[str, dict[str, Any]]],
    ) -> Task:
        """Commit several events (and one body) in a single transaction."""
        updated.sequence = previous.sequence
        return self.store.save_many(updated, events)
