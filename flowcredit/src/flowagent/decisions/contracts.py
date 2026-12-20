"""Typed System One decision contracts.

These are FCode's own narrow questions, not a general prompt. Each contract is
reviewable in one place: the question type (``noul`` / ``choice`` / ``score``),
the wording, the candidate labels and the confidence threshold used by an
advisory caller. A contract never grants execution authority.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

__all__ = ["CONTRACTS", "DEFAULT_THRESHOLD_BP", "contract_request", "get_contract"]

#: Confidence is stored as basis points (0..10000) so it can enter FCode's
#: canonical JSON hash chain without a float ever being hashed.
DEFAULT_THRESHOLD_BP = 7000


CONTRACTS: dict[str, dict[str, Any]] = {
    "gov_intent": {
        "description": (
            "Classify a governance-chat user message into the next system action. "
            "Advisory only: the host still asks for confirmation before a run."
        ),
        "threshold_bp": DEFAULT_THRESHOLD_BP,
        "questions": {
            "intent": {
                "type": "choice",
                "instructions": (
                    "Classify the user's governance intent from the message below. "
                    "Choose the single best action. If the user only chats, asks for "
                    "status/explanations, or the request is too unclear to choose a "
                    "run, choose chat."
                ),
                "criteria": {
                    "audit": (
                        "The user asks to audit, scan, find vulnerabilities or security "
                        "problems in a concrete website, URL, app, file or directory."
                    ),
                    "verify": (
                        "The user asks to verify, re-check or validate an existing audit, "
                        "its evidence chain, or whether an audit result can be trusted."
                    ),
                    "analyze": (
                        "The user asks to analyze, explain, prioritize, or suggest fixes "
                        "for findings from an existing audit; no new scan is requested."
                    ),
                    "chat": (
                        "General conversation, status question, explanation of governance "
                        "state, or a request without a clear audit/verify/analyze action."
                    ),
                },
            }
        },
    },
    "action_target_match": {
        "description": (
            "Guardrail questions for a model-proposed governance action. Advisory only: "
            "the host gate and operator confirmation remain authoritative."
        ),
        "threshold_bp": DEFAULT_THRESHOLD_BP,
        "questions": {
            "target_matches_user": {
                "type": "noul",
                "instructions": (
                    "Does the proposed target match the concrete target the user asked "
                    "about? A different host, path or audit id is false; a missing target "
                    "is false when the user supplied one."
                ),
            },
            "action_matches_intent": {
                "type": "noul",
                "instructions": (
                    "Does the proposed action (audit, verify or analyze) match what the "
                    "user asked to do?"
                ),
            },
            "needs_human_review": {
                "type": "noul",
                "instructions": (
                    "Is the request or proposed action ambiguous, risky, inconsistent, or "
                    "otherwise requiring a human confirmation or clarification before any run?"
                ),
            },
        },
    },
}


def get_contract(contract_id: str) -> dict[str, Any]:
    """Return a defensive copy of one registered contract."""
    contract = CONTRACTS.get(str(contract_id or ""))
    if contract is None:
        raise KeyError(f"unknown decision contract: {contract_id!r}")
    return deepcopy(contract)


def contract_request(contract_id: str, state: Any, *, model: str = "") -> dict[str, Any]:
    """Build a System One request body for one contract and state."""
    contract = get_contract(contract_id)
    request: dict[str, Any] = {
        "state": state,
        "questions": contract["questions"],
    }
    if model:
        request["model"] = model
    return request
