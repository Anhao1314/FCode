"""Hard budget: charged before the work, never refunded on doubt.

The interesting property is *when* the charge happens. A call is charged before
it is dispatched, not after it returns, because the failure mode that matters is
a call that was sent and whose result is unknown. Charging afterwards would make
"unknown" free, and a free unknown is an invitation to retry until the budget
runs out.

Phase 1 uses a deterministic mock model, so the numbers are synthetic. The
mechanism is not: the counters live in SQLite next to the task, and they are
read back by the trace so the demo can prove the budget was actually consumed.
"""

from __future__ import annotations

import math
import secrets
from dataclasses import dataclass
from typing import Any, Mapping

from ..core.contracts import AgentError
from ..core.store import TaskStore

__all__ = [
    "BudgetLimits", "Budget", "BUDGET_EXCEEDED", "FAMILY_BUDGET_EXCEEDED",
    "ONE_CALL_SLACK",
    "BudgetAdjustment", "plan_adjustment", "replay_limits", "replay_budget",
    "reconcile_budget", "open_provider_requests", "unfinished_requests", "UsageFacts", "Settlement",
    "classify_usage", "USAGE_PRESENT", "USAGE_PARTIAL", "USAGE_MISSING",
    "USAGE_UNKNOWN", "USAGE_INVALID", "SOURCE_PROVIDER", "SOURCE_ESTIMATE",
    "SOURCE_RESERVED",
]


BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
#: A parent's remaining envelope cannot cover the requested child grants.
FAMILY_BUDGET_EXCEEDED = "FAMILY_BUDGET_EXCEEDED"
#: Ledger marker for a call admitted while usage was under the ceiling even
#: though its worst-case reservation did not fit (``Budget(one_call_slack=True)``).
ONE_CALL_SLACK = "one_call_slack"
#: Dimensions that are counted exactly; over in one of these is never the slack.
_EXACT_DIMENSIONS = ("calls", "reads")


@dataclass(frozen=True)
class BudgetLimits:
    """The ceiling for one task scope."""

    max_calls: int
    max_reads: int
    max_cost_microusd: int
    max_tokens: int

    def to_dict(self) -> dict[str, int]:
        return {
            "max_calls": self.max_calls,
            "max_reads": self.max_reads,
            "max_cost_microusd": self.max_cost_microusd,
            "max_tokens": self.max_tokens,
        }


class Budget:
    """Charges a task scope and refuses to go past its limits."""

    def __init__(
        self,
        store: TaskStore,
        scope: str,
        limits: BudgetLimits,
        *,
        family_scope: str = "",
        one_call_slack: bool = False,
    ) -> None:
        self._store = store
        self._scope = scope
        self._limits = limits
        #: A top-level run's Budget also enforces its task-family commitments:
        #: parent own usage + child grants must fit the same envelope.
        self._family_scope = str(family_scope or "")
        #: Outcome-oriented admission. A model call is admitted while settled
        #: usage is still under the token/cost ceiling, even when its worst-case
        #: reservation does not fit; once usage has crossed, the next call is
        #: refused. The overshoot is bounded by that one call's reported usage,
        #: and the round that crossed still runs its tools. Counts (calls,
        #: reads) are exact either way. Off by default: child grants, frozen
        #: workloads and chat keep the never-exceed rule.
        self._one_call_slack = bool(one_call_slack)

    @property
    def scope(self) -> str:
        return self._scope

    def _combined_row(self, row: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
        """The parent row plus family grants, when this Budget guards a family."""
        if not self._family_scope:
            return row, {}
        family = self._store.budget_row(self._family_scope)
        return (
            {key: int(row[key]) + int(family[key]) for key in row},
            family,
        )

    def _overcommit(
        self, row: Mapping[str, int], *, dimensions: tuple[str, ...] | None = None,
    ) -> dict[str, int]:
        """Dimensions already above the ceiling, before the next action."""
        limits = {
            "calls": self._limits.max_calls,
            "reads": self._limits.max_reads,
            "cost_microusd": self._limits.max_cost_microusd,
            "tokens": self._limits.max_tokens,
        }
        columns = {
            "calls": "calls_used", "reads": "reads_used",
            "cost_microusd": "cost_used", "tokens": "tokens_used",
        }
        return {
            dimension: int(row[columns[dimension]]) - limits[dimension]
            for dimension in (dimensions or tuple(columns))
            if int(row[columns[dimension]]) > limits[dimension]
        }

    def _hard_overcommit(self, row: Mapping[str, int]) -> dict[str, int]:
        """The overage that still stops everything under the one-call slack.

        Tokens and cost may be over by the last admitted call, and the round
        that crossed must still be allowed to run its tools — otherwise the
        call was paid for nothing. Counts are exact and can only be over
        through tampering or a lowered ceiling, so they stay a global stop.
        """
        if not self._one_call_slack:
            return self._overcommit(row)
        return self._overcommit(row, dimensions=_EXACT_DIMENSIONS)

    def _raise_overcommit(self, over: dict[str, int]) -> None:
        """A family (or child) already over its ceiling permits no new action.

        This is a **global** stop, not a per-dimension allowance: if tokens are
        already over, a read that only touches ``reads`` is still part of a run
        that must be reconciled or extended first. An operator extension that
        lifts the ceiling clears the block naturally.
        """
        family = bool(self._family_scope)
        details = {
            "stage": "family_overcommit" if family else "overcommit",
            "provider_request_sent": False,
            "overcommit": dict(over),
            "family_scope": self._family_scope,
            "limits": self._limits.to_dict(),
        }
        dimensions = ", ".join(sorted(over))
        if self._one_call_slack and not set(over) & set(_EXACT_DIMENSIONS):
            # The expected end of a run that used its whole envelope: the last
            # admitted call crossed the line. Not an accounting accident.
            details["admission"] = ONE_CALL_SLACK
            raise AgentError(
                FAMILY_BUDGET_EXCEEDED if family else BUDGET_EXCEEDED,
                f"{dimensions} ceiling reached by the last admitted call "
                f"({', '.join(f'{key}+{value}' for key, value in sorted(over.items()))}); "
                "no new call until extended",
                details=details,
            )
        raise AgentError(
            FAMILY_BUDGET_EXCEEDED if family else BUDGET_EXCEEDED,
            f"budget already overcommitted in {dimensions}; "
            "no new action until reconciled or extended",
            details=details,
        )

    def _settlement_replay_matches(
        self,
        existing: Mapping[str, Any],
        *,
        deltas: dict[str, int],
        model_call_id: str,
        source: str,
        stable_meta: dict[str, Any],
    ) -> bool:
        """Same settlement intent, ignoring only the dynamic family snapshot.

        The family counters legitimately move between the first settlement and
        its replay, so ``family_committed_after``/``family_overcommit`` cannot
        be part of the identity. Every stable fact must still match; a different
        amount, model call or usage verdict is a real conflict.
        """
        if existing.get("kind") != "settle_call":
            return False
        stored_deltas = dict(existing.get("deltas") or {})
        if any(int(stored_deltas.get(key, 0)) != int(value)
               for key, value in deltas.items()):
            return False
        if str(existing.get("model_call_id") or "") != str(model_call_id or ""):
            return False
        if str(existing.get("source") or "") != str(source or ""):
            return False
        stored = existing.get("meta") or {}
        return all(stored.get(key) == value for key, value in stable_meta.items())

    def _family_commitment_meta(
        self, *, extra_tokens: int = 0, extra_cost: int = 0,
    ) -> dict[str, Any]:
        """Ledger metadata for a settlement that may overrun the family ceiling.

        Settlement never clips a real reported figure. If the extra usage puts
        parent + grants above the limit, the overrun is recorded here and the
        guard refuses every later charge; it is not silently normalised away.
        """
        if not self._family_scope:
            return {}
        row = self._store.budget_row(self._scope)
        family = self._store.budget_row(self._family_scope)
        committed = {
            "calls": int(row["calls_used"]) + int(family["calls_used"]),
            "reads": int(row["reads_used"]) + int(family["reads_used"]),
            "cost_microusd": int(row["cost_used"]) + int(family["cost_used"])
            + int(extra_cost),
            "tokens": int(row["tokens_used"]) + int(family["tokens_used"])
            + int(extra_tokens),
        }
        limits = {
            "calls": self._limits.max_calls, "reads": self._limits.max_reads,
            "cost_microusd": self._limits.max_cost_microusd,
            "tokens": self._limits.max_tokens,
        }
        over = {
            dimension: max(0, committed[dimension] - limits[dimension])
            for dimension in committed
        }
        return {
            "family_scope": self._family_scope,
            "family_committed_after": committed,
            "family_overcommit": {
                dimension: value for dimension, value in over.items() if value
            },
        }

    def snapshot(self) -> dict[str, Any]:
        """Return used, remaining and limits for display and for the trace."""
        with self._store.read_snapshot():
            row = self._store.budget_row(self._scope)
            family = self._store.budget_row(self._family_scope) if self._family_scope else None
        over_limit = []
        if row["cost_used"] > self._limits.max_cost_microusd:
            over_limit.append("cost")
        if row["tokens_used"] > self._limits.max_tokens:
            over_limit.append("tokens")
        snapshot = {
            "calls_used": row["calls_used"],
            "reads_used": row["reads_used"],
            "cost_used_microusd": row["cost_used"],
            "tokens_used": row["tokens_used"],
            "calls_remaining": max(0, self._limits.max_calls - row["calls_used"]),
            "reads_remaining": max(0, self._limits.max_reads - row["reads_used"]),
            "cost_remaining_microusd": max(0, self._limits.max_cost_microusd - row["cost_used"]),
            "limits": self._limits.to_dict(),
        }
        if family is not None:
            committed = {
                "calls": int(family["calls_used"]),
                "reads": int(family["reads_used"]),
                "cost_microusd": int(family["cost_used"]),
                "tokens": int(family["tokens_used"]),
            }
            family_remaining = {
                "calls": max(0, self._limits.max_calls
                             - int(row["calls_used"]) - committed["calls"]),
                "reads": max(0, self._limits.max_reads
                             - int(row["reads_used"]) - committed["reads"]),
                "cost_microusd": max(0, self._limits.max_cost_microusd
                                     - int(row["cost_used"])
                                     - committed["cost_microusd"]),
                "tokens": max(0, self._limits.max_tokens
                              - int(row["tokens_used"]) - committed["tokens"]),
            }
            snapshot["family"] = {
                "scope": self._family_scope,
                "committed": committed,
                "remaining": family_remaining,
            }
        # Keep the established prompt/trace shape byte-identical in the normal
        # case; overrun diagnostics appear only when there is something to say.
        if over_limit:
            snapshot.update({
                "cost_over_limit_microusd": max(0, row["cost_used"] - self._limits.max_cost_microusd),
                "tokens_over_limit": max(0, row["tokens_used"] - self._limits.max_tokens),
                "over_limit": over_limit,
            })
        return snapshot

    def charge_call(
        self, *, tokens: int, cost_microusd: int,
        model_call_id: str = "", source: str = "model",
        operation_id: str = "",
    ) -> None:
        """Reserve and immediately consume one model call.

        Called *before* the provider is asked, so a provider that hangs or
        disappears still costs a call. That is the whole point. A refusal here
        proves the Provider request was never sent; the diagnostics say exactly
        which dimensions could not be reserved.

        Under the one-call slack the token and cost gates ask "has usage
        crossed the ceiling?", not "does the worst case still fit?": a run is
        stopped by what it has spent, never by what the next call might cost.
        The reservation is still charged in full, so an unknown outcome keeps
        occupying its worst case.
        """
        operation = operation_id or f"call-{secrets.token_hex(8)}"
        with self._store.transaction():
            # Ledger first: it answers "was this operation already applied?"
            # and takes the baseline before the counter changes. A refusal or a
            # failure below rolls the row back with this transaction.
            appended = self._store.budget_event_append(
                self._scope,
                op_id=operation,
                kind="charge_call",
                deltas={"calls": 1, "cost": cost_microusd, "tokens": tokens},
                model_call_id=model_call_id,
                source=source,
                meta={"admission": ONE_CALL_SLACK} if self._one_call_slack else None,
            )
            if appended.get("duplicate"):
                return
            row, family = self._combined_row(
                self._store.budget_row(self._scope))
            overcommit = self._overcommit(row)
            if overcommit:
                self._raise_overcommit(overcommit)
            blocked = []
            if row["calls_used"] + 1 > self._limits.max_calls:
                blocked.append(self._blocked_dimension(
                    "calls", self._limits.max_calls, row["calls_used"], 1,
                ))
            if self._refused(row["cost_used"], cost_microusd,
                             self._limits.max_cost_microusd):
                blocked.append(self._blocked_dimension(
                    "cost_microusd", self._limits.max_cost_microusd,
                    row["cost_used"], cost_microusd,
                ))
            if self._refused(row["tokens_used"], tokens, self._limits.max_tokens):
                blocked.append(self._blocked_dimension(
                    "tokens", self._limits.max_tokens, row["tokens_used"], tokens,
                ))
            if blocked:
                first = blocked[0]
                legacy_dimension = {
                    "cost_microusd": "cost",
                }.get(str(first["dimension"]), str(first["dimension"]))
                display = {
                    "calls": "call",
                    "tokens": "token",
                    "cost_microusd": "cost",
                }.get(str(first["dimension"]), str(first["dimension"]))
                details = {
                    "stage": "model_call",
                    "provider_request_sent": False,
                    # Established single-dimension fields kept for existing
                    # readers; ``blocked_dimensions`` carries the full picture.
                    "dimension": legacy_dimension,
                    "limit": first["limit"],
                    "used": first["used"],
                    "remaining": first["remaining"],
                    "requested_reserve": first["requested_reserve"],
                    "blocked_dimensions": blocked,
                }
                if any(int(value) for value in family.values()):
                    details.update({
                        "stage": "family_commitment",
                        "family_scope": self._family_scope,
                        "family_committed": {
                            key: int(value) for key, value in family.items()
                        },
                    })
                    raise AgentError(
                        FAMILY_BUDGET_EXCEEDED,
                        f"family {display} budget exhausted "
                        f"({first['used']}/{first['limit']}; "
                        f"next call needs {first['requested_reserve']})",
                        details=details,
                    )
                raise AgentError(
                    BUDGET_EXCEEDED,
                    f"{display} budget exhausted "
                    f"({first['used']}/{first['limit']}; "
                    f"next call needs {first['requested_reserve']})",
                    details=details,
                )
            self._store.budget_add(self._scope, calls=1, cost=cost_microusd, tokens=tokens)

    @staticmethod
    def _blocked_dimension(dimension: str, limit: int, used: int, reserve: int) -> dict[str, int | str]:
        remaining = max(0, int(limit) - int(used))
        return {
            "dimension": dimension,
            "limit": int(limit),
            "used": int(used),
            "remaining": remaining,
            "requested_reserve": int(reserve),
            "deficit": max(0, int(reserve) - remaining),
        }

    def _refused(self, used: int, reserve: int, limit: int) -> bool:
        """Whether the next call is refused in one token/cost dimension.

        The default rule is the never-exceed fit: ``used + worst case ≤ limit``.
        Under the one-call slack a positive ceiling is a line, not a fit: the
        call goes while usage is still under it. A zero ceiling keeps the fit
        rule, so "nothing allowed" and a zero-cost call keep their old meaning.
        """
        if self._one_call_slack and limit > 0:
            return used >= limit
        return used + reserve > limit

    def settle_call(
        self,
        *,
        reserved_tokens: int,
        reserved_cost_microusd: int,
        actual_tokens: int,
        actual_cost_microusd: int,
        model_call_id: str = "",
        source: str = "model",
        operation_id: str = "",
    ) -> None:
        """Replace one answered call's reservation with its reported usage.

        Thin wrapper for callers that already hold concrete numbers; the
        meaning-level entry point is :meth:`settle_usage`.
        """
        self.settle_usage(
            UsageFacts(USAGE_PRESENT, tokens=actual_tokens,
                       cost_microusd=actual_cost_microusd),
            reserved_tokens=reserved_tokens,
            reserved_cost_microusd=reserved_cost_microusd,
            model_call_id=model_call_id, source=source, operation_id=operation_id,
        )

    def settle_usage(
        self,
        facts: UsageFacts,
        *,
        reserved_tokens: int,
        reserved_cost_microusd: int,
        model_call_id: str = "",
        source: str = "model",
        operation_id: str = "",
    ) -> Settlement:
        """The one settlement rule. Every entry calls this; none re-implements it.

        * a **known** figure (PRESENT / PARTIAL) replaces the reservation, so an
          overrun above the reservation is recorded as it is — never clipped;
        * an **unknown** figure (MISSING / UNKNOWN / INVALID) keeps the
          reservation untouched: unknown is not zero, and an illegal block is
          not evidence that nothing was spent;
        * whenever one dimension is known and the other is not, the known one is
          still settled — a missing cost must not throw away a known token count.
        """
        reserved = (reserved_tokens, reserved_cost_microusd)
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in reserved):
            raise AgentError(
                "PROVIDER_USAGE_INVALID",
                "reserved token/cost usage must be non-negative integers",
            )
        if facts.status == USAGE_INVALID:
            raise AgentError(
                "PROVIDER_USAGE_INVALID",
                f"provider usage is not usable: {facts.note or 'illegal values'}",
                details={"usage_status": facts.status, "note": facts.note},
            )
        known_tokens = facts.tokens if facts.status in (USAGE_PRESENT, USAGE_PARTIAL) else None
        known_cost = facts.cost_microusd if facts.status in (USAGE_PRESENT, USAGE_PARTIAL) else None
        # What the ledger must occupy: the exact value when known, otherwise the
        # proven lower bound. A partial block that proves 3000 input tokens
        # occupies 3000, not the 1000 that happened to be reserved.
        # A floor never *lowers* what is already set aside: the ledger occupies
        # the larger of the reservation and the proven lower bound, so a small
        # known figure cannot shrink the reserve, and a large one cannot hide
        # behind it. An exact total replaces the reservation either way.
        token_exposure = None
        cost_exposure = None
        if facts.status in (USAGE_PRESENT, USAGE_PARTIAL):
            if facts.tokens is not None:
                token_exposure = facts.tokens
            else:
                floor = facts.token_floor
                token_exposure = (None if floor is None
                                  else max(floor, reserved_tokens))
            if facts.cost_microusd is not None:
                cost_exposure = facts.cost_microusd
            else:
                floor = facts.cost_floor_microusd
                cost_exposure = (None if floor is None
                                 else max(floor, reserved_cost_microusd))

        token_delta = 0 if token_exposure is None else token_exposure - reserved_tokens
        cost_delta = 0 if cost_exposure is None else cost_exposure - reserved_cost_microusd
        retained_tokens = reserved_tokens if token_exposure is None else 0
        retained_cost = reserved_cost_microusd if cost_exposure is None else 0

        operation = operation_id or f"settle-{secrets.token_hex(8)}"
        stable_meta = {
            "usage_status": facts.status,
            "usage_source": facts.source,
            "reported": list(facts.reported),
            "reserved_tokens": reserved_tokens,
            "reserved_cost_microusd": reserved_cost_microusd,
            "known_tokens": known_tokens,
            "known_cost_microusd": known_cost,
            "token_floor": facts.token_floor,
            "cost_floor_microusd": facts.cost_floor_microusd,
            "retained_tokens": retained_tokens,
            "retained_cost_microusd": retained_cost,
            "note": facts.note,
        }
        deltas = {"cost": cost_delta, "tokens": token_delta}
        # One transaction owns the whole decision: lookup, stable-fact
        # comparison, append and counter update. Two connections racing on the
        # same operation_id serialize on BEGIN IMMEDIATE; the second re-reads
        # the committed event, sees identical stable facts and returns the
        # replay without touching the ledger. Dynamic family metadata is never
        # rewritten.
        with self._store.transaction():
            replayed = False
            if operation_id:
                existing = self._store.budget_event_get(self._scope, operation)
                if existing is not None:
                    if not self._settlement_replay_matches(
                        existing, deltas=deltas, model_call_id=model_call_id,
                        source=source, stable_meta=stable_meta,
                    ):
                        raise AgentError(
                            "BUDGET_EVENT_CONFLICT",
                            f"settlement {operation!r} was already recorded "
                            "with different facts",
                        )
                    replayed = True
            if not replayed:
                if token_delta or cost_delta:
                    appended = self._store.budget_event_append(
                        self._scope,
                        op_id=operation,
                        kind="settle_call",
                        deltas=deltas,
                        model_call_id=model_call_id,
                        source=source,
                        meta={
                            **stable_meta,
                            **self._family_commitment_meta(
                                extra_tokens=token_delta, extra_cost=cost_delta),
                        },
                    )
                    if not appended.get("duplicate"):
                        self._store.budget_add(
                            self._scope, cost=cost_delta, tokens=token_delta)
                else:
                    # Nothing to move (fully known at exactly the reservation, or
                    # fully unknown). Still record the decision so a reader can
                    # tell "kept the reservation on purpose" from "never settled".
                    self._store.budget_event_append(
                        self._scope,
                        op_id=operation,
                        kind="settle_call",
                        deltas={"cost": 0, "tokens": 0},
                        model_call_id=model_call_id,
                        source=source,
                        meta={
                            **stable_meta,
                            **self._family_commitment_meta(),
                        },
                    )
        return Settlement(
            status=facts.status,
            reserved_tokens=reserved_tokens,
            reserved_cost_microusd=reserved_cost_microusd,
            known_tokens=known_tokens, known_cost_microusd=known_cost,
            token_delta=token_delta, cost_delta=cost_delta,
            retained_tokens=retained_tokens, retained_cost_microusd=retained_cost,
            source=facts.source,
        )

    def charge_read(
        self, *, tool_call_id: str = "", source: str = "tool",
        operation_id: str = "",
    ) -> None:
        """Reserve one tool execution before the tool is dispatched."""
        operation = operation_id or f"read-{secrets.token_hex(8)}"
        with self._store.transaction():
            appended = self._store.budget_event_append(
                self._scope,
                op_id=operation,
                kind="charge_read",
                deltas={"reads": 1},
                tool_call_id=tool_call_id,
                source=source,
            )
            if appended.get("duplicate"):
                return
            row, family = self._combined_row(
                self._store.budget_row(self._scope))
            # Under the one-call slack a token/cost overage does not stop a
            # read: the call that crossed the ceiling has been paid for and
            # its round must still run.
            overcommit = self._hard_overcommit(row)
            if overcommit:
                self._raise_overcommit(overcommit)
            if row["reads_used"] + 1 > self._limits.max_reads:
                details = {"dimension": "reads"}
                if any(int(value) for value in family.values()):
                    details.update({
                        "stage": "family_commitment",
                        "provider_request_sent": False,
                        "family_scope": self._family_scope,
                        "family_committed": {
                            key: int(value) for key, value in family.items()
                        },
                    })
                    raise AgentError(
                        FAMILY_BUDGET_EXCEEDED,
                        f"family read budget exhausted "
                        f"({row['reads_used']}/{self._limits.max_reads})",
                        details=details,
                    )
                raise AgentError(
                    BUDGET_EXCEEDED,
                    f"read budget exhausted ({row['reads_used']}/{self._limits.max_reads})",
                    details=details,
                )
            self._store.budget_add(self._scope, reads=1)


    def reserve_provider_request(
        self,
        *,
        request_id: str,
        model_call_id: str = "",
        tokens: int = 0,
        cost_microusd: int = 0,
        source: str = "provider",
    ) -> dict[str, Any]:
        """Reserve budget for one transport attempt, before it is dispatched.

        The first attempt of a logical call is already covered by
        ``charge_call``; this exists for *retries*, whose cost the call's single
        reservation does not bound. The reservation is its own ledger operation
        keyed by the request id, so two attempts can never claim the same
        headroom, and a refused reservation means no dispatch at all.

        Idempotent on ``request_id``: a retried reservation call returns the
        first verdict instead of reserving twice.
        """
        if tokens < 0 or cost_microusd < 0:
            raise AgentError("BUDGET_EVENT_INVALID",
                             "a request reservation cannot be negative")
        operation = f"reqreserve-{request_id}"
        with self._store.transaction():
            existing = self._store.budget_event_get(self._scope, operation)
            if existing is not None:
                return {
                    "reserved": True, "duplicate": True,
                    "request_id": request_id,
                    "tokens": int(existing["meta"].get("tokens") or 0),
                    "cost_microusd": int(existing["meta"].get("cost_microusd") or 0),
                }
            row, family = self._combined_row(
                self._store.budget_row(self._scope))
            overcommit = self._hard_overcommit(row)
            if overcommit:
                self._raise_overcommit(overcommit)
            blocked = []
            # No call slot is consumed here: the logical call was already charged.
            # Only the token/cost dimensions gate a retry. Under the one-call
            # slack they do not: a retry belongs to a call that was admitted,
            # and its attempts are bounded by the transport retry policy.
            if not self._one_call_slack:
                if row["cost_used"] + cost_microusd > self._limits.max_cost_microusd:
                    blocked.append(self._blocked_dimension(
                        "cost_microusd", self._limits.max_cost_microusd,
                        row["cost_used"], cost_microusd))
                if row["tokens_used"] + tokens > self._limits.max_tokens:
                    blocked.append(self._blocked_dimension(
                        "tokens", self._limits.max_tokens, row["tokens_used"], tokens))
            if blocked:
                first = blocked[0]
                details = {
                    "stage": "provider_request",
                    "provider_request_sent": False,
                    "request_id": request_id,
                    "dimension": str(first["dimension"]),
                    "blocked_dimensions": blocked,
                }
                if any(int(value) for value in family.values()):
                    details.update({
                        "stage": "family_commitment",
                        "family_scope": self._family_scope,
                        "family_committed": {
                            key: int(value) for key, value in family.items()
                        },
                    })
                    raise AgentError(
                        FAMILY_BUDGET_EXCEEDED,
                        f"family request budget exhausted "
                        f"({first['used']}/{first['limit']}; next attempt needs "
                        f"{first['requested_reserve']})",
                        details=details,
                    )
                raise AgentError(
                    BUDGET_EXCEEDED,
                    f"request budget exhausted "
                    f"({first['used']}/{first['limit']}; next attempt needs "
                    f"{first['requested_reserve']})",
                    details=details,
                )
            # Reserve now; the attempt either settles it (known usage) or leaves
            # it standing (unknown result) — never silently released.
            self._store.budget_event_append(
                self._scope,
                op_id=operation,
                kind="reserve_request",
                deltas={"tokens": tokens, "cost": cost_microusd},
                model_call_id=model_call_id,
                provider_request_id=request_id,
                source=source,
                meta={"tokens": tokens, "cost_microusd": cost_microusd},
            )
            self._store.budget_add(self._scope, tokens=tokens, cost=cost_microusd)
            return {
                "reserved": True, "duplicate": False, "request_id": request_id,
                "tokens": tokens, "cost_microusd": cost_microusd,
            }

    def reserve_grants(
        self,
        grants: list[Mapping[str, Any]],
        *,
        base_scope: str = "",
        source: str = "family",
    ) -> dict[str, Any]:
        """Reserve child allocations from this scope, atomically.

        A grant is a child's *maximum* envelope, not its consumption: the
        child's own ledger settles the actual use, while this scope records the
        authorization. Charging the grant here is what stops a parent and its
        children from spending the same headroom twice.

        ``base_scope`` is the parent's own usage, read in the same transaction
        so availability is ``limit - parent use - earlier grants``. Keeping the
        grants in their own scope means the parent's budget fields keep their
        original meaning (its own spend), while the family view adds them
        explicitly.

        All-or-nothing for new grants: if any dimension cannot cover the batch,
        nothing is appended. Idempotent per ``grant_id`` (op_id
        ``familygrant-<grant_id>``); the same id with different amounts or a
        different child is a conflict, never a second allocation.
        """
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in grants:
            grant_id = str(raw.get("grant_id") or "").strip()
            child_run_id = str(raw.get("child_run_id") or "").strip()
            if not grant_id or not child_run_id:
                raise AgentError(
                    "BUDGET_EVENT_INVALID",
                    "a family grant needs grant_id and child_run_id",
                )
            if grant_id in seen:
                raise AgentError(
                    "BUDGET_EVENT_INVALID",
                    f"duplicate grant_id {grant_id!r} in one batch",
                )
            seen.add(grant_id)
            values: dict[str, int] = {}
            for key in ("calls", "reads", "cost_microusd", "tokens"):
                value = raw.get(key, 0)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise AgentError(
                        "BUDGET_EVENT_INVALID",
                        f"grant {grant_id}: {key} must be a non-negative integer",
                    )
                values[key] = value
            if not any(values.values()):
                raise AgentError(
                    "BUDGET_EVENT_INVALID", f"grant {grant_id} is empty")
            cleaned.append({"grant_id": grant_id, "child_run_id": child_run_id, **values})
        ledger_key = {
            "calls": "calls", "reads": "reads",
            "cost_microusd": "cost", "tokens": "tokens",
        }
        columns = {
            "calls": "calls_used", "reads": "reads_used",
            "cost_microusd": "cost_used", "tokens": "tokens_used",
        }
        with self._store.transaction():
            duplicates: dict[str, dict[str, Any]] = {}
            new: list[dict[str, Any]] = []
            for grant in cleaned:
                existing = self._store.budget_event_get(
                    self._scope, f"familygrant-{grant['grant_id']}")
                if existing is None:
                    new.append(grant)
                    continue
                deltas = {ledger: grant[key] for key, ledger in ledger_key.items()}
                meta = existing.get("meta") or {}
                if (
                    existing["deltas"] != deltas
                    or str(meta.get("child_run_id") or "") != grant["child_run_id"]
                ):
                    raise AgentError(
                        "BUDGET_EVENT_CONFLICT",
                        f"grant {grant['grant_id']!r} already exists with "
                        "other amounts or another child",
                    )
                duplicates[grant["grant_id"]] = existing
            before = self._store.budget_row(self._scope)
            base_used = (
                self._store.budget_row(base_scope) if base_scope
                else {column: 0 for column in columns.values()}
            )
            totals = {
                key: sum(grant[key] for grant in new)
                for key in columns
            }
            blocked = []
            for key, limit in (
                ("calls", self._limits.max_calls),
                ("reads", self._limits.max_reads),
                ("cost_microusd", self._limits.max_cost_microusd),
                ("tokens", self._limits.max_tokens),
            ):
                committed = base_used[columns[key]] + before[columns[key]]
                if committed + totals[key] > limit:
                    blocked.append(self._blocked_dimension(
                        key, limit, committed, totals[key]))
            if blocked:
                first = blocked[0]
                raise AgentError(
                    FAMILY_BUDGET_EXCEEDED,
                    f"family budget exhausted ({first['used']}/{first['limit']}; "
                    f"requested {first['requested_reserve']})",
                    details={
                        "stage": "family_grant",
                        "provider_request_sent": False,
                        "blocked_dimensions": blocked,
                        "grant_ids": [grant["grant_id"] for grant in new],
                    },
                )
            for grant in new:
                self._store.budget_event_append(
                    self._scope,
                    op_id=f"familygrant-{grant['grant_id']}",
                    kind="family_grant",
                    deltas={
                        ledger: grant[key] for key, ledger in ledger_key.items()
                    },
                    source=source,
                    meta={
                        "grant_id": grant["grant_id"],
                        "child_run_id": grant["child_run_id"],
                        "base_scope": base_scope,
                        "limits": {
                            "max_calls": grant["calls"],
                            "max_reads": grant["reads"],
                            "max_cost_microusd": grant["cost_microusd"],
                            "max_tokens": grant["tokens"],
                        },
                        "policy_version": 1,
                    },
                )
            if new:
                self._store.budget_add(
                    self._scope,
                    calls=totals["calls"], reads=totals["reads"],
                    cost=totals["cost_microusd"], tokens=totals["tokens"],
                )
            after = self._store.budget_row(self._scope)
        limits = {
            "calls": self._limits.max_calls, "reads": self._limits.max_reads,
            "cost_microusd": self._limits.max_cost_microusd,
            "tokens": self._limits.max_tokens,
        }
        return {
            "grants": [
                {
                    "grant_id": grant["grant_id"],
                    "child_run_id": grant["child_run_id"],
                    "duplicate": grant["grant_id"] in duplicates,
                    "limits": {
                        "max_calls": grant["calls"],
                        "max_reads": grant["reads"],
                        "max_cost_microusd": grant["cost_microusd"],
                        "max_tokens": grant["tokens"],
                    },
                }
                for grant in cleaned
            ],
            "before": {key: before[columns[key]] for key in columns},
            "after": {key: after[columns[key]] for key in columns},
            "base_used": {key: base_used[columns[key]] for key in columns},
            "remaining": {
                key: max(
                    0, limits[key] - base_used[columns[key]] - after[columns[key]])
                for key in columns
            },
        }

    def record_provider_request(
        self,
        *,
        request_id: str,
        model_call_id: str = "",
        phase: str,
        outcome: str = "",
        http_status: int | None = None,
        attempt: int = 1,
        retry_reason: str = "",
        provider: str = "",
        model: str = "",
    ) -> dict[str, Any]:
        """Record one transport attempt boundary, without touching counters.

        ``phase`` is ``started`` or ``finished``. The pair shares
        ``provider_request_id``; a ``started`` with no ``finished`` is an
        unknown-outcome request, which a reader must not treat as success,
        failure or free. Only audit metadata is stored — never a URL, header or
        body.
        """
        if phase not in ("started", "finished"):
            raise AgentError("BUDGET_EVENT_INVALID", "phase must be started or finished")
        if not str(request_id or ""):
            raise AgentError("BUDGET_EVENT_INVALID", "request_id is required")
        meta = {
            "phase": phase,
            "outcome": str(outcome or ""),
            "http_status": int(http_status) if http_status is not None else None,
            "attempt": int(attempt),
            "retry_reason": str(retry_reason or ""),
            "provider": str(provider or ""),
            "model": str(model or ""),
        }
        with self._store.transaction():
            return self._store.budget_event_append(
                self._scope,
                op_id=f"provider-{request_id}-{phase}",
                kind="provider_request",
                deltas={},
                model_call_id=model_call_id,
                provider_request_id=request_id,
                source="provider",
                meta=meta,
            )


# ---------------------------------------------------------------------------
# Unified usage settlement: the one rule every entry shares.
#
# Before this existed, the same provider fact produced three different ledgers:
# Work settled a usage-less reply to zero tokens and zero cost, Chat substituted
# a local estimate, and Vision kept the whole reservation. The rule below is the
# only place that decides what a usage block *means*; entries only report the
# facts and call it.

#: What a provider said about a call's usage.
USAGE_PRESENT = "present"    # complete and legal reported usage
USAGE_PARTIAL = "partial"    # some dimensions reported, others absent
USAGE_MISSING = "missing"    # a reply arrived with no usage block at all
USAGE_UNKNOWN = "unknown"    # no reply: consumption cannot be known
USAGE_INVALID = "invalid"    # usage present but illegal (negative, wrong type, contradictory)

#: Where the numbers came from — never conflate these.
SOURCE_PROVIDER = "provider"   # reported by the provider
SOURCE_ESTIMATE = "estimate"   # computed locally (a guess, not a measurement)
SOURCE_RESERVED = "reserved"   # the pre-dispatch upper bound

_LEDGER_DIMENSIONS = ("calls", "reads", "cost", "tokens")


@dataclass(frozen=True)
class UsageFacts:
    """One call's resource facts, as reported — not as we wish they were.

    ``tokens`` / ``cost`` are ``None`` when unknown. Zero is a legal reported
    value and is never used as a stand-in for "absent".
    """

    status: str
    tokens: int | None = None
    cost_microusd: int | None = None
    source: str = SOURCE_PROVIDER
    #: Dimensions the provider actually reported (``prompt``, ``completion``, ``total``).
    reported: tuple[str, ...] = ()
    #: Why this status was chosen; recorded in the ledger for later readers.
    note: str = ""
    #: A *proven* lower bound when the exact total is unknown. ``tokens`` says
    #: "exactly this"; ``token_floor`` says "at least this". A PARTIAL block with
    #: a known input count must not occupy less budget than that count.
    token_floor: int | None = None
    cost_floor_microusd: int | None = None

    @property
    def token_exposure(self) -> int | None:
        """How much token budget this call must occupy: exact, else the floor."""
        if self.tokens is not None:
            return self.tokens
        return self.token_floor

    @property
    def cost_exposure(self) -> int | None:
        if self.cost_microusd is not None:
            return self.cost_microusd
        return self.cost_floor_microusd

    @property
    def known(self) -> bool:
        return self.tokens is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "tokens": self.tokens,
            "cost_microusd": self.cost_microusd,
            "source": self.source,
            "reported": list(self.reported),
            "note": self.note,
            "token_floor": self.token_floor,
            "cost_floor_microusd": self.cost_floor_microusd,
        }


def _as_int(value: Any) -> int | None:
    """A legal non-negative integer, or ``None``. Never truncates silently."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0 or value != int(value):
            return None
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return _as_int(int(text))
        except ValueError:
            return None
    return None


def classify_usage(usage: Mapping[str, Any] | None) -> UsageFacts:
    """Turn a provider usage block into facts, with an explicit status.

    Deliberately does not guess a missing dimension, and does not fall back to
    a local estimate: an unknown number stays unknown.
    """
    if usage is None:
        return UsageFacts(USAGE_MISSING, note="no usage block")
    if not isinstance(usage, Mapping):
        return UsageFacts(USAGE_INVALID, note=f"usage is {type(usage).__name__}, not an object")

    prompt = _as_int(usage.get("prompt_tokens"))
    completion = _as_int(usage.get("completion_tokens"))
    total = _as_int(usage.get("total_tokens"))
    cost = _as_int(usage.get("cost_microusd"))

    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "cost_microusd"):
        raw = usage.get(key)
        if raw is not None and _as_int(raw) is None:
            return UsageFacts(USAGE_INVALID,
                              note=f"{key}={raw!r} is not a legal non-negative integer")

    reported = tuple(
        name for name, value in
        (("prompt", prompt), ("completion", completion), ("total", total))
        if value is not None
    )
    if not reported and cost is None:
        return UsageFacts(USAGE_MISSING, note="usage block carries no resource figures")
    if not reported:
        # Only a cost was reported: the token side is unknown, so this is not
        # a complete usage block. The cost itself is exact.
        return UsageFacts(USAGE_PARTIAL, tokens=None, cost_microusd=cost,
                          reported=(), note="cost reported without any token figures",
                          cost_floor_microusd=cost)

    # Contradictory totals: a provider that says total < parts is not trusted.
    derived = (prompt or 0) + (completion or 0)
    if total is not None and prompt is not None and completion is not None and total < derived:
        return UsageFacts(USAGE_INVALID,
                          note=f"total_tokens={total} is below prompt+completion={derived}")

    if total is None:
        if prompt is not None and completion is not None:
            total = derived
        else:
            # One half of the split is known; the total is not. The known half
            # is a proven lower bound: budget must occupy at least that much.
            known_floor = sum(value for value in (prompt, completion) if value is not None)
            return UsageFacts(
                USAGE_PARTIAL, tokens=None, cost_microusd=cost,
                reported=reported,
                note="total tokens cannot be computed: the split is incomplete",
                token_floor=known_floor if known_floor else None,
                cost_floor_microusd=(cost if cost is not None else None),
            )

    if cost is None and not _has_price_basis(usage):
        return UsageFacts(USAGE_PARTIAL, tokens=total, cost_microusd=None,
                          reported=reported, note="tokens known, cost has no price basis")
    return UsageFacts(USAGE_PRESENT, tokens=total, cost_microusd=cost, reported=reported)


def _has_price_basis(usage: Mapping[str, Any]) -> bool:
    """Whether the caller supplied a priced usage block (cost already computed)."""
    return usage.get("cost_microusd") is not None


@dataclass(frozen=True)
class Settlement:
    """What one call's settlement did, for the ledger and for the caller."""

    status: str
    reserved_tokens: int
    reserved_cost_microusd: int
    known_tokens: int | None
    known_cost_microusd: int | None
    token_delta: int
    cost_delta: int
    retained_tokens: int
    retained_cost_microusd: int
    source: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reserved_tokens": self.reserved_tokens,
            "reserved_cost_microusd": self.reserved_cost_microusd,
            "known_tokens": self.known_tokens,
            "known_cost_microusd": self.known_cost_microusd,
            "token_delta": self.token_delta,
            "cost_delta": self.cost_delta,
            "retained_tokens": self.retained_tokens,
            "retained_cost_microusd": self.retained_cost_microusd,
            "source": self.source,
        }


# ---------------------------------------------------------------------------
# S1: one adjustment policy for every path (model tool / operator / resume).

DIMENSIONS = ("calls", "reads", "cost_microusd", "tokens")
_FIELD = {
    "calls": "max_calls",
    "reads": "max_reads",
    "cost_microusd": "max_cost_microusd",
    "tokens": "max_tokens",
}


@dataclass(frozen=True)
class BudgetAdjustment:
    """A host-computed, bounded budget change. Applying it is a separate step."""

    before: BudgetLimits
    after: BudgetLimits
    requested: dict[str, int]
    granted: dict[str, int]
    capped: dict[str, bool]
    exhausted: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "requested": dict(self.requested),
            "granted": dict(self.granted),
            "capped": dict(self.capped),
            "exhausted": self.exhausted,
        }


def _limits_values(limits: BudgetLimits) -> dict[str, int]:
    return {name: int(getattr(limits, _FIELD[name])) for name in DIMENSIONS}


def _build_limits(values: Mapping[str, int]) -> BudgetLimits:
    return BudgetLimits(**{_FIELD[name]: int(values[name]) for name in DIMENSIONS})


def _clean_amounts(values: Mapping[str, Any] | None, *, name: str) -> dict[str, int]:
    clean = {dimension: 0 for dimension in DIMENSIONS}
    for key, raw in dict(values or {}).items():
        if key not in clean:
            raise AgentError("BUDGET_EXTENSION_INVALID", f"unknown budget dimension {key!r}")
        if raw is None:
            continue
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise AgentError("BUDGET_EXTENSION_INVALID", f"{name}.{key} must be an integer")
        if raw < 0:
            raise AgentError("BUDGET_EXTENSION_INVALID", f"{name}.{key} must be non-negative")
        clean[key] = int(raw)
    return clean


def plan_adjustment(
    base: BudgetLimits,
    current: BudgetLimits,
    *,
    delta: Mapping[str, Any] | None = None,
    total: Mapping[str, Any] | None = None,
    allow_zero: bool = False,
) -> BudgetAdjustment:
    """Plan one bounded adjustment.

    The immutable ``base`` (the envelope after price scaling at run creation)
    is the only cap reference: one request may add at most half of each base
    dimension, and cumulative grants may reach at most the base again (2x).
    ``delta`` adds to the current limits; ``total`` names the desired absolute
    limits and is converted to a delta (raise-only). Both are integers.
    """
    if delta is not None and total is not None:
        raise AgentError("BUDGET_EXTENSION_INVALID", "pass delta or total, not both")
    base_values = _limits_values(base)
    current_values = _limits_values(current)
    for dimension in DIMENSIONS:
        if current_values[dimension] < base_values[dimension]:
            raise AgentError(
                "BUDGET_BASE_INVALID",
                f"current {dimension} is below the immutable base; refusing to adjust",
            )
    if total is not None:
        wanted = _clean_amounts(total, name="total")
        requested = {}
        for dimension in DIMENSIONS:
            if wanted[dimension] == 0 and dimension not in dict(total):
                requested[dimension] = 0
                continue
            if wanted[dimension] < current_values[dimension]:
                raise AgentError(
                    "BUDGET_RAISE_ONLY",
                    f"{dimension} can only be raised (current {current_values[dimension]})",
                )
            requested[dimension] = wanted[dimension] - current_values[dimension]
    else:
        requested = _clean_amounts(delta, name="delta")
    if not any(requested.values()) and not allow_zero:
        raise AgentError(
            "BUDGET_EXTENSION_INVALID",
            "request at least one budget dimension",
        )

    granted: dict[str, int] = {}
    capped: dict[str, bool] = {}
    for dimension in DIMENSIONS:
        base_value = base_values[dimension]
        headroom = max(0, 2 * base_value - current_values[dimension])
        allowed = min(base_value // 2, headroom)
        granted[dimension] = min(requested[dimension], allowed)
        capped[dimension] = granted[dimension] < requested[dimension]
    exhausted = sum(requested.values()) > 0 and sum(granted.values()) == 0
    after_values = {
        dimension: current_values[dimension] + granted[dimension]
        for dimension in DIMENSIONS
    }
    return BudgetAdjustment(
        before=current,
        after=_build_limits(after_values),
        requested=requested,
        granted=granted,
        capped=capped,
        exhausted=exhausted,
    )


#: A model-requested extension is proposed by a model call already charged to
#: the same envelope. A +1 grant therefore leaves *remaining* calls unchanged:
#: the loop consumes one call to ask and regains one, forever. When headroom
#: and the request allow, grant two calls to yield one usable call.
#: Every real model call stays charged; cumulative grants still stop at 2×base.
MODEL_EXTENSION_MIN_CALLS = 2


def plan_model_adjustment(
    base: BudgetLimits,
    current: BudgetLimits,
    *,
    delta: Mapping[str, Any] | None = None,
) -> BudgetAdjustment:
    """Plan a bounded extension for a model-issued request with call liveness.

    The immutable base and cumulative 2× ceiling are unchanged. A call grant
    of exactly one is never issued: the request call itself is already charged,
    so +1 leaves remaining calls unchanged (a zero-net treadmill). When at least
    two calls cannot be granted, no call extension is granted. Never exceed the
    explicit request. Cost/token/read caps keep the historical 50% formula.
    """
    adjustment = plan_adjustment(base, current, delta=delta)
    requested_calls = int(adjustment.requested.get("calls") or 0)
    if requested_calls <= 0:
        return adjustment
    base_calls = int(base.max_calls)
    current_calls = int(current.max_calls)
    headroom = max(0, 2 * base_calls - current_calls)
    cap = max(base_calls // 2, MODEL_EXTENSION_MIN_CALLS)
    desired = min(requested_calls, cap, headroom) if headroom > 0 else 0
    # A single granted call yields zero net progress; grant 0 rather than 1.
    if desired < MODEL_EXTENSION_MIN_CALLS:
        desired = 0
    if desired == int(adjustment.granted.get("calls") or 0) and desired != 0:
        return adjustment
    granted = dict(adjustment.granted)
    granted["calls"] = desired
    capped = dict(adjustment.capped)
    capped["calls"] = desired < requested_calls
    # Preserve every other approved dimension in the committed envelope.
    values = _limits_values(adjustment.after)
    values["calls"] = current_calls + desired
    # A +1 request with usable headroom is invalid (zero-net), not exhausted.
    ineffective_plus_one = (
        requested_calls == 1 and headroom >= MODEL_EXTENSION_MIN_CALLS
        and cap >= MODEL_EXTENSION_MIN_CALLS
    )
    return BudgetAdjustment(
        before=adjustment.before,
        after=_build_limits(values),
        requested=adjustment.requested,
        granted=granted,
        capped=capped,
        exhausted=(
            sum(adjustment.requested.values()) > 0 and sum(granted.values()) == 0
            and not ineffective_plus_one
        ),
    )


def _parse_limits(raw: Any, *, where: str) -> BudgetLimits:
    if not isinstance(raw, dict):
        raise AgentError("BUDGET_CHAIN_INVALID", f"{where}: limits must be an object")
    values: dict[str, int] = {}
    for dimension in DIMENSIONS:
        value = raw.get(dimension)
        if value is None:
            value = raw.get(_FIELD[dimension])
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AgentError(
                "BUDGET_CHAIN_INVALID",
                f"{where}: {dimension} must be a non-negative integer",
            )
        values[dimension] = int(value)
    return _build_limits(values)


def replay_limits(
    base: BudgetLimits,
    events: list[dict[str, Any]],
    *,
    allow_legacy_resume: bool = False,
) -> tuple[BudgetLimits, list[dict[str, Any]]]:
    """Rebuild the effective limits from the committed chain, in sequence order.

    New events (``policy_version == 2``) must satisfy ``before == effective`` and
    ``after == before + granted``; any mismatch is a chain error, not a new
    source of truth. Legacy events are accepted under one explicit rule: an
    older ``budget_adjusted`` may update limits raise-only, clamped to the 2x
    cap; a legacy ``task_resumed.limits`` is adopted once only when the run
    predates the base binding and no adjustment exists yet. Nothing is ever
    widened to match usage.
    """
    effective = base
    base_values = _limits_values(base)
    seen_requests: dict[str, dict[str, int]] = {}
    diagnostics: list[dict[str, Any]] = []
    adjusted = False
    for event in sorted(events, key=lambda item: int(item.get("sequence") or 0)):
        kind = event.get("type")
        detail = ((event.get("payload") or {}).get("detail") or {})
        if kind == "budget_adjusted":
            request_id = str(detail.get("request_id") or "")
            after = _parse_limits(detail.get("after"), where="budget_adjusted.after")
            after_values = _limits_values(after)
            if request_id and request_id in seen_requests:
                if seen_requests[request_id] != after_values:
                    raise AgentError(
                        "BUDGET_CHAIN_INVALID",
                        f"request_id {request_id!r} was granted two different limits",
                    )
                continue
            if int(detail.get("policy_version") or 0) >= 2:
                before = _parse_limits(detail.get("before"), where="budget_adjusted.before")
                granted = _clean_amounts(detail.get("granted"), name="granted")
                if _limits_values(before) != _limits_values(effective):
                    raise AgentError(
                        "BUDGET_CHAIN_INVALID",
                        "budget_adjusted.before does not match the replayed effective limits",
                    )
                expected = {
                    dimension: _limits_values(before)[dimension] + granted[dimension]
                    for dimension in DIMENSIONS
                }
                if expected != after_values:
                    raise AgentError(
                        "BUDGET_CHAIN_INVALID",
                        "budget_adjusted.after does not equal before + granted",
                    )
                if any(after_values[dimension] > 2 * base_values[dimension]
                       for dimension in DIMENSIONS):
                    raise AgentError(
                        "BUDGET_CHAIN_INVALID",
                        "budget_adjusted exceeds the cumulative 2x cap",
                    )
                effective = after
            else:
                current_values = _limits_values(effective)
                legacy: dict[str, int] = {}
                for dimension in DIMENSIONS:
                    # Legacy events have no granted field; only raise, clamp to 2x.
                    legacy[dimension] = min(
                        max(current_values[dimension], after_values[dimension]),
                        2 * base_values[dimension],
                    )
                if legacy != after_values:
                    diagnostics.append({
                        "event": "budget_adjusted",
                        "sequence": event.get("sequence"),
                        "reason": "legacy adjustment clamped to the raise-only 2x cap",
                    })
                effective = _build_limits(legacy)
            adjusted = True
            if request_id:
                seen_requests[request_id] = after_values
        elif kind == "task_resumed" and allow_legacy_resume and not adjusted:
            raw = detail.get("limits")
            if not isinstance(raw, dict):
                continue
            candidate = _parse_limits(raw, where="task_resumed.limits")
            candidate_values = _limits_values(candidate)
            current_values = _limits_values(effective)
            legacy = {
                dimension: min(
                    max(current_values[dimension], candidate_values[dimension]),
                    2 * base_values[dimension],
                )
                for dimension in DIMENSIONS
            }
            effective = _build_limits(legacy)
            diagnostics.append({
                "event": "task_resumed",
                "sequence": event.get("sequence"),
                "reason": "legacy resume limits adopted once (pre base-binding run)",
            })
    return effective, diagnostics


def open_provider_requests(store: Any, scope: str) -> list[dict[str, Any]]:
    """Transport attempts with a ``started`` row and no ``finished`` row.

    A process that died between the two leaves exactly this shape. The reader
    must treat it as UNKNOWN: not answered, not proven failed, not free.
    """
    return unfinished_requests(store.budget_events(scope))


def unfinished_requests(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project request status from the same ledger slice as its reservations."""
    started: dict[str, dict[str, Any]] = {}
    finished: set[str] = set()
    for event in events:
        if event["kind"] != "provider_request":
            continue
        request_id = event["provider_request_id"]
        phase = str((event.get("meta") or {}).get("phase") or "")
        if phase == "started":
            started[request_id] = event
        elif phase == "finished":
            finished.add(request_id)
    return [
        {
            "request_id": request_id,
            "model_call_id": event["model_call_id"],
            "attempt": int((event.get("meta") or {}).get("attempt") or 0),
            "provider": str((event.get("meta") or {}).get("provider") or ""),
            "model": str((event.get("meta") or {}).get("model") or ""),
            "started_at": event["at"],
            "status": "unknown",
        }
        for request_id, event in started.items()
        if request_id not in finished
    ]


def replay_budget(store: TaskStore, scope: str) -> dict[str, Any]:
    """Rebuild the four counters from the resource ledger, from its baseline.

    ``complete`` is false for a scope whose first ledger row came after it had
    already been used: the counters still reconcile, but nothing before the
    baseline can be reconstructed and no report may claim otherwise.
    """
    ledger_dimensions = ("calls", "reads", "cost", "tokens")
    with store.read_snapshot():
        baseline = store.budget_baseline(scope)
        events = store.verified_budget_events(scope)
    totals = {dimension: 0 for dimension in ledger_dimensions}
    if baseline is not None:
        for dimension in ledger_dimensions:
            totals[dimension] = int(baseline["counters"].get(dimension, 0))
    for event in events:
        for dimension, delta in event["deltas"].items():
            if dimension not in totals:
                raise AgentError("BUDGET_LEDGER_INVALID", f"unknown dimension {dimension!r}")
            totals[dimension] += int(delta)
    return {
        "scope": scope,
        "baseline": baseline["counters"] if baseline else None,
        "baseline_complete": bool(baseline and baseline["complete"]),
        "events": len(events),
        "totals": totals,
    }


def reconcile_budget(store: TaskStore, scope: str) -> dict[str, Any]:
    """Compare replayed usage with the live counter row."""
    with store.read_snapshot():
        replayed = replay_budget(store, scope)
        actual = store.budget_row(scope)
    expected = {
        "calls": replayed["totals"]["calls"],
        "reads": replayed["totals"]["reads"],
        "cost": replayed["totals"]["cost"],
        "tokens": replayed["totals"]["tokens"],
    }
    mismatched = {
        dimension: {"replayed": expected[dimension], "counter": int(actual[key])}
        for dimension, key in (
            ("calls", "calls_used"), ("reads", "reads_used"),
            ("cost", "cost_used"), ("tokens", "tokens_used"),
        )
        if expected[dimension] != int(actual[key])
    }
    return {
        "scope": scope,
        "match": not mismatched,
        "mismatched": mismatched,
        "baseline_complete": replayed["baseline_complete"],
        "events": replayed["events"],
        "replayed": expected,
        "counter": {
            "calls": int(actual["calls_used"]), "reads": int(actual["reads_used"]),
            "cost": int(actual["cost_used"]), "tokens": int(actual["tokens_used"]),
        },
    }


def find_budget_request(events: list[dict[str, Any]], request_id: str) -> dict[str, Any] | None:
    """Return the committed budget_adjusted detail for one request_id."""
    needle = str(request_id or "")
    if not needle:
        return None
    for event in sorted(events, key=lambda item: int(item.get("sequence") or 0)):
        if event.get("type") != "budget_adjusted":
            continue
        detail = ((event.get("payload") or {}).get("detail") or {})
        if str(detail.get("request_id") or "") == needle:
            return detail
    return None
