"""Whether a dispatched tool call has a known outcome — the one shared rule.

A tool handler may raise ``AgentError(details={"outcome": "unknown"})`` for one
specific situation: **the call was dispatched and never answered**. A timeout
whose request may already have reached the peer, a connection lost after the
write, a process killed mid-side-effect. The distinction it draws is not
"failed vs succeeded" but:

* **failed (known)** — the handler proved the work did not happen, or proved it
  failed. Nothing may have changed outside the process, so the caller may decide
  its own recovery policy (in practice: report it and let the model adapt).
* **unknown** — the handler cannot prove either way. A side effect may exist.
  The call must never be re-sent automatically, must never be recorded as
  success, and the surrounding task or turn must end in a state whose code says
  *unknown*, so no reader mistakes it for a clean refusal.

Work (``Harness.execute`` / ``execute_read_batch``) has enforced this since the
unknown-outcome work; Chat flattened the same ``AgentError`` into
``{"code", "message"}`` at its tool boundary, which dropped the marker and let
the model keep going — and re-propose the same action. This module is the rule
both entries now read, so the two cannot drift.

**What this module deliberately does not do**: it does not retry, refund, or
mutate a task. It answers three questions and nothing else — *is this outcome
unknown*, *what does the chain record*, and *what terminal code must the caller
adopt*. Placement, ordering and state transitions stay with each entry, because
those are orchestration, not governance.

It depends only on ``core.contracts`` — no Chat, no Work, no viewer, no provider,
no UI, no SSE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..core.contracts import AgentError

__all__ = [
    "OUTCOME_UNKNOWN",
    "TOOL_OUTCOME_UNKNOWN",
    "UnknownOutcome",
    "classify",
    "is_unknown",
    "unknown_detail",
]

#: The marker a handler puts in ``AgentError.details``.
OUTCOME_UNKNOWN = "unknown"

#: The terminal code every entry must expose when it stops on an unknown call.
TOOL_OUTCOME_UNKNOWN = "TOOL_OUTCOME_UNKNOWN"


@dataclass(frozen=True)
class UnknownOutcome:
    """What a caller needs to record, in a shape no entry has to reinterpret."""

    tool: str
    code: str
    message: str
    retryable: bool = False
    requires_operator_review: bool = True

    def chain_detail(self, **extra: Any) -> dict[str, Any]:
        """The event payload for the entry's own chain.

        Entries name their events differently (``tool_unknown`` for Work,
        ``chat_tool_unknown`` for Chat) and add their own coordinates; the
        facts below are the same in both.
        """
        detail = {
            "tool": self.tool,
            "code": self.code,
            "message": self.message,
            "outcome": OUTCOME_UNKNOWN,
            "retryable": False,
            "requires_operator_review": self.requires_operator_review,
        }
        detail.update(extra)
        return detail

    def failure(self) -> dict[str, Any]:
        """The terminal failure body, in the shape ``Task.failure`` expects."""
        return {
            "code": TOOL_OUTCOME_UNKNOWN,
            "cause": self.code,
            "message": self.message,
            "retryable": False,
        }


def is_unknown(error: AgentError) -> bool:
    """True only for the explicit marker — never guessed from the code alone.

    A handler that returns ``FETCH_TIMEOUT`` without the marker is making a
    claim about what happened; a code-shape heuristic here would silently
    reclassify confirmed failures as unknown and stop work that could continue.
    """
    details = getattr(error, "details", None) or {}
    return details.get("outcome") == OUTCOME_UNKNOWN


def classify(tool: str, error: AgentError) -> UnknownOutcome | None:
    """``None`` for a known failure; the facts to record for an unknown one."""
    if not is_unknown(error):
        return None
    return UnknownOutcome(
        tool=str(tool or ""),
        code=str(error.code or ""),
        message=str(error.message or ""),
    )


def unknown_detail(tool: str, error: AgentError, **extra: Any) -> dict[str, Any] | None:
    """Convenience: ``chain_detail`` for an unknown error, ``None`` otherwise."""
    outcome = classify(tool, error)
    return None if outcome is None else outcome.chain_detail(**extra)