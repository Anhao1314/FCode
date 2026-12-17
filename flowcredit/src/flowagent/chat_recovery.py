"""Chat's half of the recovery rule: find open calls, close them honestly.

REFORM-01A gave both entries one rule for a call whose outcome is unknown.
Work also has a reconciliation path (``runtime.recovery.reconcile_unknown_tool``):
it finds the dispatched call with no durable outcome and records host evidence
without re-dispatching. Chat had neither a finder nor an operator entry, so a
process death between ``chat_tool_started`` and ``chat_tool_result`` left a
permanently open call with no way to settle it.

What a Chat turn persists before it can touch the outside world:

    chat_user            ← the turn exists
    chat_tool_started    ← "this call is about to run"  (durable, before dispatch)
    chat_tool_approval / chat_tool_decision   (when the mode asks)
    chat_tool_result     ← terminal: ok | error | denied | unknown
    chat_assistant       ← the turn's answer

So every crash window after ``chat_tool_started`` leaves the same shape: one
start, no terminal. The side effect may or may not have happened — the chain
cannot tell, and neither can this module. It therefore:

* reports the call as unfinished (identity = ``call_id``);
* on startup, closes it as **unknown** with the same three events the live path
  writes when it hits an unknown outcome, so a replayed thread reads the same;
* never dispatches anything, never rewrites history, and is idempotent (after
  the terminal event exists the call is no longer open).

Operator reconciliation is the only way an unknown becomes *observed* or
*not_observed*. It appends one ``chat_recovery_reconciled`` event; the original
``chat_tool_unknown`` stays exactly as written. ``not_observed`` requires named
checks, because "the log has no record of it" is not evidence that nothing
happened — the log is what is missing.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .core.contracts import AgentError
from .runtime.recovery import find_open_calls

__all__ = [
    "CHAT_TOOL_STARTED",
    "CHAT_TERMINAL_EVENTS",
    "CHAT_TOOL_UNKNOWN",
    "CHAT_RECONCILED",
    "SIDE_EFFECTS",
    "call_identity",
    "find_unfinished",
    "is_duplicate",
    "recovery_events",
    "reconcile_record",
    "validate_evidence",
]

#: Chat's durable "about to dispatch" record.
CHAT_TOOL_STARTED = "chat_tool_started"
#: Chat's terminal records. ``chat_tool_unknown`` is an annotation, not a
#: terminal by itself: the live path always follows it with a result event.
CHAT_TERMINAL_EVENTS = frozenset({"chat_tool_result"})
CHAT_TOOL_UNKNOWN = "chat_tool_unknown"
CHAT_RECONCILED = "chat_recovery_reconciled"

#: The three facts an operator may record. Nothing else is accepted.
SIDE_EFFECTS = ("observed", "not_observed", "unknown")

#: Code for "the process died mid-call"; distinct from a handler's own codes.
INTERRUPTED = "PROCESS_INTERRUPTED"


def call_identity(detail: dict[str, Any], event: dict[str, Any]) -> str:
    """Chat's call identity is the model-supplied ``call_id``."""
    return str(detail.get("call_id") or "")


def find_unfinished(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Open Chat tool calls: a start whose ``call_id`` never reached a result."""
    return find_open_calls(
        events, started=CHAT_TOOL_STARTED, terminals=CHAT_TERMINAL_EVENTS,
        identity=call_identity,
    )


def recovery_events(call: dict[str, Any], *, thread_id: str,
                    assistant_id: str) -> list[tuple[str, dict[str, Any]]]:
    """The three events the live unknown path writes, for a recovered call.

    Keeping the shape identical matters: replay, the tool summary and the UI
    already know what an unknown tool result looks like. Recovery must not
    invent a fourth representation.
    """
    detail = dict(call.get("detail") or {})
    call_id = str(detail.get("call_id") or "")
    name = str(detail.get("name") or "")
    round_no = detail.get("round")
    error = {
        "code": INTERRUPTED,
        "message": "the process stopped after this call was recorded and before a "
                   "result was written; the side effect is unknown and the call "
                   "was not re-sent",
        "tool": name,
        "outcome": "unknown",
        "retryable": False,
        "requires_operator_review": True,
    }
    return [
        (CHAT_TOOL_UNKNOWN, {
            "call_id": call_id, "name": name, "round": round_no,
            "tool": name, "code": INTERRUPTED,
            "message": error["message"], "outcome": "unknown",
            "retryable": False, "requires_operator_review": True,
            "recovered": True,
            # Who acted: a restart is the system, never an operator.
            "actor_kind": "system",
            "evidence": {"source": "chat.startup_recovery",
                         "method": "chain_scan",
                         "checked": []},
        }),
        ("chat_tool_result", {
            "call_id": call_id, "name": name, "round": round_no,
            "status": "unknown", "error": error,
        }),
        ("chat_error", {
            "assistant_id": assistant_id,
            "code": "TOOL_OUTCOME_UNKNOWN",
            "message": error["message"],
            "text": "",
            "recovered": True,
            "actor_kind": "system",
            "call_id": call_id,
            "tool": name,
            "thread_id": thread_id,
        }),
    ]


def validate_evidence(side_effect: str, evidence: Any) -> dict[str, Any]:
    """Normalise and check the operator's evidence, or refuse it.

    A record is only useful if a later reader can answer *who checked what, how,
    and when*. ``not_observed`` additionally needs named checks: absence of a
    log line is the thing under suspicion, so it cannot be the evidence.
    """
    if side_effect not in SIDE_EFFECTS:
        raise AgentError(
            "CHAT_EVIDENCE_INVALID",
            f"side_effect must be one of {list(SIDE_EFFECTS)}, not {side_effect!r}",
        )
    if not isinstance(evidence, dict):
        raise AgentError("CHAT_EVIDENCE_INVALID", "evidence must be an object")
    source = str(evidence.get("source") or "").strip()
    method = str(evidence.get("method") or "").strip()
    if not source or not method:
        raise AgentError(
            "CHAT_EVIDENCE_INVALID",
            "evidence needs a non-empty source and method: a bare claim is not a record",
        )
    checked_raw = evidence.get("checked") or []
    if not isinstance(checked_raw, (list, tuple)):
        raise AgentError("CHAT_EVIDENCE_INVALID", "evidence.checked must be a list")
    checked = [str(item).strip() for item in checked_raw if str(item).strip()]
    if side_effect == "not_observed" and not checked:
        raise AgentError(
            "CHAT_EVIDENCE_INVALID",
            "not_observed requires the concrete checks that were performed; "
            "a missing log line is not evidence that nothing happened",
        )
    return {
        "source": source,
        "method": method,
        "checked": checked,
        "detail": dict(evidence.get("detail") or {}),
    }


def is_duplicate(existing: dict[str, Any], side_effect: str,
                 evidence: dict[str, Any]) -> bool:
    """Same finding, same evidence: an idempotent repeat.

    A different side effect or different evidence for the same call is a
    conflict, not a repeat — the first record stands and the second is refused.
    """
    if str(existing.get("side_effect") or "") != side_effect:
        return False
    stored = existing.get("evidence") or {}
    return (json.dumps(stored, sort_keys=True, ensure_ascii=False, default=str)
            == json.dumps(evidence, sort_keys=True, ensure_ascii=False, default=str))


def reconcile_record(
    call_detail: dict[str, Any], *, thread_id: str, side_effect: str,
    evidence: dict[str, Any], operator: str, auth: str = "",
) -> dict[str, Any]:
    """The audit record for one operator decision. Never a dispatch."""
    detail = dict(call_detail or {})
    return {
        "call_id": str(detail.get("call_id") or ""),
        "thread_id": thread_id,
        "tool": str(detail.get("name") or ""),
        "round": detail.get("round"),
        "side_effect": side_effect,
        "evidence": evidence,
        "operator": operator,
        # How the server authenticated this request. The console has one
        # operator identity; this says whether the call carried the token or
        # came from the open loopback dev mode.
        "operator_auth": str(auth or "unknown"),
        # The operator's claim is a claim. Nothing in this runtime verifies it.
        "actor_kind": "operator",
        "trust_level": "operator_attestation",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "retry_dispatched": False,
        # Work's rule, unchanged: only proof that nothing happened clears the
        # review. An observed effect still needs a human decision on what next.
        "requires_operator_review": side_effect != "not_observed",
        # An unknown reconciliation records the attempt but does not close it.
        "unknown_cleared": side_effect != "unknown",
    }