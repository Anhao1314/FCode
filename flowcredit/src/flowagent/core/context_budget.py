"""R2-A: deterministic request capacity accounting, not a money ledger.

No I/O, provider lookup, authority decision, or model invocation. Estimates
are explicitly approximate. The host must supply a model-specific window;
a missing provider limit is never invented by this module.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

VERSION = "fcode.context-budget/v1"
ESTIMATOR = "json-utf8-weighted/v1"
WINDOW_ENV = "FCODE_R2_CONTEXT_WINDOW_TOKENS"
MODE_ENV = "FCODE_R2_CONTEXT_MODE"
MARGIN_ENV = "FCODE_R2_CONTEXT_MARGIN_TOKENS"


def _integer(value: int, name: str, minimum: int = 0) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def _wire(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=True, allow_nan=False)


def estimate_json(value: Any) -> int:
    """Approximation covering every serialized field, not just content.

    ASCII at about three bytes/token; non-ASCII at its UTF-8 byte count.
    Deliberately cautious for multilingual and unusual text, but not a
    tokenizer or a proven upper bound for any provider.
    """
    wire = _wire(value)
    ascii_count = sum(c.isascii() for c in wire)
    non_ascii_bytes = len(wire.encode("utf-8")) - ascii_count
    return (ascii_count + 2) // 3 + non_ascii_bytes


@dataclass(frozen=True)
class ContextBudget:
    window_tokens: int
    output_tokens: int
    margin_tokens: int = 256

    def __post_init__(self) -> None:
        _integer(self.window_tokens, "window_tokens", 1)
        _integer(self.output_tokens, "output_tokens", 1)
        _integer(self.margin_tokens, "margin_tokens")

    @property
    def input_tokens(self) -> int:
        return max(0, self.window_tokens - self.output_tokens - self.margin_tokens)


@dataclass(frozen=True)
class ContextPolicy:
    window_tokens: int
    margin_tokens: int
    mode: str

    def __post_init__(self) -> None:
        _integer(self.window_tokens, "window_tokens", 1)
        _integer(self.margin_tokens, "margin_tokens")
        if self.mode not in ("observe", "enforce"):
            raise ValueError("invalid context mode")

    def budget(self, output_tokens: int) -> ContextBudget:
        return ContextBudget(self.window_tokens, output_tokens, self.margin_tokens)


def policy_from_env(env: Mapping[str, str]) -> ContextPolicy | None:
    """Explicit experiment host configuration; disabled by default."""
    mode = env.get(MODE_ENV, "off").strip()
    if mode == "off":
        return None
    if mode not in ("observe", "enforce"):
        raise ValueError(f"{MODE_ENV} must be off, observe or enforce")
    return ContextPolicy(int(env[WINDOW_ENV]), int(env.get(MARGIN_ENV, "256")), mode)


@dataclass(frozen=True)
class RequestMeasure:
    message_tokens: int
    tool_tokens: int
    framing_tokens: int
    request_sha256: str

    @property
    def input_tokens(self) -> int:
        return self.message_tokens + self.tool_tokens + self.framing_tokens

    def assess(self, budget: ContextBudget, mode: str) -> dict[str, Any]:
        excess = max(0, self.input_tokens + budget.output_tokens
                     + budget.margin_tokens - budget.window_tokens)
        return {
            "version": VERSION, "estimator": ESTIMATOR, "estimated": True,
            "mode": mode, "assessment_stage": "before_dispatch",
            "window_source": "explicit_host_experiment",
            "window_tokens": budget.window_tokens,
            "output_reserve_tokens": budget.output_tokens,
            "margin_tokens": budget.margin_tokens,
            "input_capacity_tokens": budget.input_tokens,
            "estimated_message_tokens": self.message_tokens,
            "estimated_tool_tokens": self.tool_tokens,
            "estimated_framing_tokens": self.framing_tokens,
            "estimated_input_tokens": self.input_tokens,
            "estimated_overflow_tokens": excess,
            "status": "PRESSURE" if excess else "FIT_ESTIMATED",
            "request_context_sha256": self.request_sha256,
            "provider_request_sent": False,
        }


def measure_request(messages: Sequence[Mapping[str, Any]],
                    tools: Sequence[Mapping[str, Any]] = ()) -> RequestMeasure:
    """Measure the messages and tool schemas that will enter one request.

    Digest covers their JSON projection only, not transport metadata, headers
    or provider-side additions. Never include the raw payload in diagnostics.
    """
    msg = list(messages)
    schemas = list(tools)
    body = {"messages": msg, "tools": schemas}
    return RequestMeasure(estimate_json(msg), estimate_json(schemas) if schemas else 0,
                          32 + 4 * len(msg), hashlib.sha256(_wire(body).encode()).hexdigest())


@dataclass(frozen=True)
class Resource:
    """Atomic candidate for the future compiler; source/ID are opaque refs.

    required and priority come from the trusted adapter, not model text.
    An entire tool-call/result group must be represented as one resource.
    """
    id: str
    source_ref: str
    category: str
    estimated_tokens: int
    required: bool = False
    priority: int = 0

    def __post_init__(self) -> None:
        if not all(isinstance(x, str) and x.strip()
                   for x in (self.id, self.source_ref, self.category)):
            raise ValueError("resource needs nonempty id, source_ref, category")
        _integer(self.estimated_tokens, "estimated_tokens")
        _integer(self.priority, "priority")
        if type(self.required) is not bool:
            raise ValueError("required must be bool")


@dataclass(frozen=True)
class Allocation:
    selected_ids: tuple[str, ...]
    omitted_ids: tuple[str, ...]
    used_tokens: int
    capacity_tokens: int
    blocked: bool
    reason: str


def allocate(resources: Sequence[Resource], budget: ContextBudget,
             *, fixed_tokens: int = 0) -> Allocation:
    """Required resources are indivisible; optional resources are ranked.

    Fixed framing/schema cost is counted once by the caller. A blocked result
    is not a dispatchable payload. Optional resources are chosen by descending
    priority, with input order as tie breaker; rendering keeps input order.
    No textual authority, truth or relevance is inferred here.
    """
    _integer(fixed_tokens, "fixed_tokens")
    if len({r.id for r in resources}) != len(resources):
        raise ValueError("duplicate resource id")
    cap = budget.input_tokens
    selected = {r.id for r in resources if r.required}
    used = fixed_tokens + sum(r.estimated_tokens for r in resources if r.required)
    blocked = (used > cap or budget.output_tokens + budget.margin_tokens > budget.window_tokens)
    if not blocked:
        for r in sorted((r for r in resources if not r.required), key=lambda r: -r.priority):
            if used + r.estimated_tokens <= cap:
                selected.add(r.id)
                used += r.estimated_tokens
    return Allocation(tuple(r.id for r in resources if r.id in selected),
                      tuple(r.id for r in resources if r.id not in selected),
                      used, cap, blocked, "REQUIRED_OVERFLOW" if blocked else "FIT_ESTIMATED")


def fit_chat_history(messages: list[dict], tools: list[dict], budget: ContextBudget) -> list[dict]:
    """Under pressure, drop only standalone older assistant text before turn one.

    Keep the latest reply for references like "use the second option". Every
    user, system and tool message stays, as do replies adjacent to tool results.
    The caller must remeasure the actual rendered selection before dispatch.
    """
    if not messages or messages[0].get("role") != "system":
        return messages
    last_reply = max((i for i, row in enumerate(messages) if row["role"] == "assistant"),
                     default=-1)
    notice = "\n\n容量有限，已省略部分较早的助手回复。缺少必要信息时请先询问。"
    rows = [{**messages[0], "content": messages[0]["content"] + notice}, *messages[1:]]
    resources = []
    for i, row in enumerate(rows):
        optional = (row["role"] == "assistant" and i < last_reply
                    and set(row) == {"role", "content"} and rows[i - 1]["role"] != "tool")
        resources.append(Resource(str(i), f"message:{i}", row["role"], estimate_json(row) + 5,
                                  required=not optional, priority=i))
    result = allocate(resources, budget, fixed_tokens=measure_request([], tools).input_tokens)
    if result.blocked or not result.omitted_ids:
        return messages
    return [rows[int(i)] for i in result.selected_ids]
