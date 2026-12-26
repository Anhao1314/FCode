"""One chat answer's streaming lifecycle, separate from thread management.

Chat is agentic since Phase 1: when the selected provider supports tool
calling, the answer runs as a bounded multi-round loop — model proposes tool
calls, the host gates and executes read-only tools, results go back into the
conversation, until the model answers or the round cap is reached. Providers
without tool support keep the historical single-pass text behaviour.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from typing import Any, Iterator

from .chat_tools import (
    APPROVAL_TOOLS,
    MAX_CALLS_PER_ROUND,
    MAX_RESULT_CHARS,
    NETWORK_TOOLS,
    approval_preview,
    approval_required,
    execute_chat_tool,
    remember_key,
    run_command_verdict,
)
from .chat_protocol import repair_tool_protocol, used_tool_call_ids
from .chat_usage import AnswerAccounting
from .core.contracts import AgentError
from .core.context_budget import fit_chat_history, measure_request, policy_from_env
from .pacing import pace_key, reserve_slot
from .preview_contract import preview_matches, preview_problem
from .tools.base import EFFECT_READ, validate_arguments
from .tools.bounds import json_preview
from .tools.trust import trust_for_tool


def _execution_intent(registry, name: str, parsed: dict[str, Any]) -> dict[str, Any]:
    """The arguments the handler will actually receive (schema-normalised).

    The gate has already validated them; a tool the registry does not know
    keeps its raw arguments — its key then simply follows the raw shape.
    """
    try:
        return validate_arguments(registry.get(name), parsed)
    except AgentError:
        return parsed


def _max_tool_rounds() -> int:
    try:
        value = int(os.environ.get("FCODE_CHAT_MAX_TOOL_ROUNDS", "6") or 6)
    except ValueError:
        value = 6
    return max(1, min(value, 16))


MAX_CHAIN_RESULT_CHARS = 16_000


def _json_len(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


_IDENTITY_KEYS = (
    "path", "bytes", "changed", "sha256_after", "sha256_before", "commit",
    "status", "created", "append", "computed", "lines_added", "lines_removed",
    "additions", "removals", "content_chars", "chunk_chars", "content_sha256",
    "format", "kind", "name", "error",
)


def _fit_json_prefix(out: dict[str, Any], key: str, text: str, ceiling: int) -> int | None:
    """Longest prefix of ``text`` whose JSON length stays within ``ceiling``."""
    base = dict(out)
    base[key] = ""
    if _json_len(base) > ceiling:
        return None
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = dict(out)
        candidate[key] = text[:mid]
        if _json_len(candidate) <= ceiling:
            low = mid
        else:
            high = mid - 1
    return low


def _structured_bound(value: dict[str, Any], limit: int) -> tuple[dict[str, Any], str, bool]:
    """Bound a structured record without losing its identity/evidence fields.

    Every serialized layer stays valid JSON and <= ``limit``: identity fields
    are added first (long ones shortened by binary search), then other small
    fields while they fit, then large free-text/nested fields share whatever
    room is left. Fields that cannot fit are dropped rather than raw-slicing
    the serialized JSON. ``truncated`` and ``original_chars`` record the fact.
    """
    full = json.dumps(value, ensure_ascii=False, default=str)
    if len(full) <= limit:
        return value, full, False
    out: dict[str, Any] = {"truncated": True, "original_chars": len(full)}
    small: list[tuple[str, Any]] = []
    big: list[tuple[str, str]] = []

    # Identity fields first: scalar/short ones in priority order, then long
    # strings (e.g. a very long path) fitted into what remains.
    identity_keys = [key for key in _IDENTITY_KEYS if key in value]
    for key in identity_keys:
        item = value[key]
        if isinstance(item, str) and len(item) <= 120:
            candidate = dict(out)
            candidate[key] = item
            if _json_len(candidate) <= limit:
                out[key] = item
        elif isinstance(item, (int, float, bool, type(None))):
            candidate = dict(out)
            candidate[key] = item
            if _json_len(candidate) <= limit:
                out[key] = item
        elif not isinstance(item, str):
            encoded = json.dumps(item, ensure_ascii=False, default=str)
            if len(encoded) <= 160:
                candidate = dict(out)
                candidate[key] = item
                if _json_len(candidate) <= limit:
                    out[key] = item
            else:
                big.insert(0, (key, encoded))
    for key in identity_keys:
        item = value[key]
        if isinstance(item, str) and len(item) > 120:
            prefix = _fit_json_prefix(out, key, item, limit)
            if prefix is not None:
                out[key] = item[:prefix]

    # Other fields: small scalars/containers keep their original order; large
    # strings/containers wait for the remaining room.
    for key, item in value.items():
        if key in _IDENTITY_KEYS or key in ("truncated", "original_chars"):
            continue
        if isinstance(item, str) and len(item) > 120:
            big.append((key, item))
        elif isinstance(item, (str, int, float, bool, type(None))):
            small.append((key, item))
        else:
            encoded = json.dumps(item, ensure_ascii=False, default=str)
            if len(encoded) > 160:
                big.append((key, encoded))
            else:
                small.append((key, item))
    for key, item in small:
        candidate = dict(out)
        candidate[key] = item
        if _json_len(candidate) <= limit:
            out[key] = item

    # Large fields share what remains; reserve each later key's minimal JSON
    # overhead so every large field can keep at least a useful prefix.
    for index, (key, text) in enumerate(big):
        if key in out:
            continue
        remaining_keys = [name for name, _ in big[index + 1:] if name not in out]
        reserved = sum(len(json.dumps(name, ensure_ascii=False)) + 4 for name in remaining_keys) + 4
        ceiling = limit - reserved
        base = dict(out)
        base[key] = ""
        if _json_len(base) > ceiling:
            continue
        prefix = _fit_json_prefix(out, key, text, ceiling)
        if prefix is None:
            continue
        out[key] = text[:prefix]

    # Final safety guard: trim only string field values, never the outer JSON.
    guard = 0
    while _json_len(out) > limit and guard < 128:
        guard += 1
        candidates = [name for name in out
                      if name not in ("truncated", "original_chars")
                      and isinstance(out[name], str) and out[name]]
        if not candidates:
            break
        key = max(candidates, key=lambda name: len(out[name]))
        overflow = _json_len(out) - limit
        keep = max(0, len(out[key]) - max(1, overflow))
        if keep:
            out[key] = out[key][:keep]
        else:
            del out[key]
    text = json.dumps(out, ensure_ascii=False, default=str)
    return out, text, True


def _bounded_value(value: Any, limit: int) -> tuple[Any, str, bool]:
    """Return ``(bounded_value, json_text, truncated)`` with valid JSON text."""
    if isinstance(value, dict):
        return _structured_bound(value, limit)
    text, chars, truncated = json_preview(value, limit)
    if not truncated:
        return value, text, False
    # Wrap a large scalar/list preview as a JSON object so the model-facing
    # text is parseable and the whole serialization (not just the preview
    # fragment) stays within the requested budget.
    base: dict[str, Any] = {"truncated": True, "chars": chars}
    prefix = _fit_json_prefix({**base, "preview": ""}, "preview", text, limit)
    bounded = {**base, "preview": text[:prefix if prefix is not None else 0]}
    return bounded, json.dumps(bounded, ensure_ascii=False, default=str), True


def _preview(value: Any, limit: int = MAX_RESULT_CHARS) -> Any:
    """Bound what enters the message projection / SSE payload."""
    bounded, _text, _truncated = _bounded_value(value, limit)
    return bounded


def _bounded_result(value: Any) -> tuple[Any, Any, str, bool]:
    """Bound one chat tool result for SSE/model and for the durable chain.

    Both projections keep identity/evidence fields; only free text shrinks
    (``_bounded_value``). ``result_truncated`` is the chain's notice that a
    projection was bounded — the stored chain copy can still hold the full
    record when it fits its own 16k budget.
    """
    preview, model_text, preview_truncated = _bounded_value(value, MAX_RESULT_CHARS)
    stored, _stored_text, stored_truncated = _bounded_value(value, MAX_CHAIN_RESULT_CHARS)
    return preview, stored, model_text, (preview_truncated or stored_truncated)


class _TurnStopped(Exception):
    """A cooperative cancellation boundary, before any further dispatch."""


class AnswerStream:
    def __init__(self, service, thread, user_message: dict[str, Any], model: str | None,
                 approval: str | None = None, effort: str | None = None) -> None:
        self.service = service
        self.effort = effort if effort in ("low", "medium", "high") else None
        #: 审批档位：off/consequential/all（与 run 同语义）。默认 consequential。
        self.approval_mode = approval if approval in ("off", "consequential", "all") \
            else "consequential"
        #: 本回合内"记住"的已批工具名（consequential/all 下免重复审批）。
        self.remembered: set[str] = set()
        self.thread = thread
        self.thread_id = thread.id
        self.user_message = user_message
        self.model = model
        self.assistant_id = f"a-{secrets.token_hex(6)}"
        self.started = time.monotonic()
        self.text_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.reasoning_chars = 0
        self.usage: dict[str, Any] = {}
        self.finish_reason = ""
        self.finalised = False
        self.stop_requested = threading.Event()
        #: Ordered answer content: {"type":"text","text"} / {"type":"tool",...}
        self.blocks: list[dict[str, Any]] = []
        self.round_usages: list[dict[str, Any]] = []
        self.tool_rounds = 0

    # ------------------------------------------------------------------ lifecycle

    def _check_stop(self) -> None:
        if self.stop_requested.is_set():
            raise _TurnStopped

    def events(self) -> Iterator[dict[str, Any]]:
        try:
            # Call with the historical single argument unless an effort was
            # actually chosen. Third-party wrappers and test doubles around
            # ``_provider(model)`` must keep working; only the new path passes
            # the second argument.
            self.config, self.provider = (
                self.service._provider(self.model, self.effort)
                if self.effort else self.service._provider(self.model)
            )
        except Exception as error:  # noqa: BLE001 — configuration errors belong in the chain
            yield self._configuration_error(error)
            return
        try:
            self.context_policy = policy_from_env(os.environ)
        except (ValueError, KeyError) as error:
            yield self._configuration_error(AgentError("CONTEXT_CONFIG_INVALID", str(error)))
            return
        try:
            messages, metadata = self.service._prepare_answer_context(self.thread_id)
        except AgentError as error:
            yield self._configuration_error(error)
            return
        tool_ctx = self.service._tool_context(self.thread_id) if getattr(self.config, "supports_tools", False) else None
        tools = tool_ctx["tool_defs"] if tool_ctx is not None else []
        # The provider boundary is the invariant: old/corrupt history must not
        # reach a provider with orphan tool messages or missing responses.
        messages = repair_tool_protocol(messages)
        omitted = 0
        if self.context_policy is not None and self.context_policy.mode == "enforce":
            budget = self.context_policy.budget(self.config.max_completion_tokens)
            if measure_request(messages, tools).input_tokens > budget.input_tokens:
                fitted = fit_chat_history(messages, tools, budget)
                omitted = len(messages) - len(fitted)
                messages = repair_tool_protocol(fitted)
        if metadata is not None:
            # Bind the exact prepared prompt, before tool turns mutate messages.
            raw = json.dumps(messages, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            self._append_chain("chat_context", {
                **metadata, "message_id": self.user_message["id"], "model": str(self.model or "mock"),
                "context_stage": "prepared", "prompt_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                "prompt_message_count": len(messages),
            })
        try:
            self._check_context(messages, tools, 1, omitted=omitted)
        except AgentError as error:
            yield self._configuration_error(error)
            return
        try:
            self.accounting = AnswerAccounting.prepare(
                self.service, self.thread_id, messages, self.config,
            )
        except AgentError as error:
            # A corrupt or unreadable budget baseline is a refusal, not a
            # traceback: record it on the chain and never reach the provider.
            self.thread = self.service._append(
                self.thread, "chat_error", self._error_detail(error.code, error.message),
            )
            self.finalised = True
            yield {
                "type": "error",
                "thread_id": self.thread_id,
                "user_id": self.user_message["id"],
                "assistant_id": self.assistant_id,
                "code": error.code,
                "message": error.message,
            }
            return
        self.model_call_id = f"mc-{secrets.token_hex(8)}"
        self._bind_provider_sink()
        try:
            self.accounting.reserve(model_call_id=self.model_call_id)
        except AgentError as error:
            yield from self._budget_error(error)
            return
        try:
            yield self._start_event()
            self._check_stop()
            yield from self._wait_for_slot()
            self._check_stop()
            if tool_ctx is not None:
                yield from self._tool_loop(messages, tool_ctx)
            else:
                yield from self._consume(messages)
            self._check_stop()
            yield self._complete()
        except _TurnStopped:
            self._cancel()
            yield {"type": "stopped", "assistant_id": self.assistant_id, "blocks": list(self.blocks)}
        except Exception as error:  # noqa: BLE001 — malformed provider chunks are errors
            yield self._stream_error(error)
        finally:
            if not self.finalised:
                self._cancel()

    # ------------------------------------------------------------------ events

    def _error_detail(self, code: str, message: str) -> dict[str, Any]:
        return {
            "assistant_id": self.assistant_id,
            "user_id": self.user_message["id"],
            "code": code,
            "message": message,
            "text": "",
        }

    def _configuration_error(self, error: Exception) -> dict[str, Any]:
        code = getattr(error, "code", "CHAT_CONFIG_INVALID")
        message = getattr(error, "message", None) or f"{type(error).__name__}: {error}"
        self.thread = self.service._append(
            self.thread, "chat_error", self._error_detail(code, message),
        )
        self.finalised = True
        return {
            "type": "error",
            "thread_id": self.thread_id,
            "user_id": self.user_message["id"],
            "assistant_id": self.assistant_id,
            "code": code,
            "message": message,
        }

    def _budget_error(self, error: AgentError) -> Iterator[dict[str, Any]]:
        self.thread = self.service._append(
            self.thread, "chat_error", self._error_detail(error.code, error.message),
        )
        self.finalised = True
        yield {
            "type": "error",
            "thread_id": self.thread_id,
            "user_id": self.user_message["id"],
            "assistant_id": self.assistant_id,
            "code": error.code,
            "message": error.message,
            "budget": self.accounting.snapshot(),
        }

    def _start_event(self) -> dict[str, Any]:
        return {
            "type": "start", "can_stop": True,
            "thread_id": self.thread_id,
            "thread_title": self.thread.objective or "新对话",
            "user": self.service._public_message(self.user_message),
            "assistant_id": self.assistant_id,
            "provider": {
                "key": self.config.key, "label": self.config.label, "model": self.config.model,
            },
            "reserved": {
                "tokens": self.accounting.reserved_tokens,
                "cost_microusd": self.accounting.reserved_cost,
            },
            "budget": self.accounting.snapshot(),
        }

    def _wait_for_slot(self) -> Iterator[dict[str, Any]]:
        wait = reserve_slot(
            pace_key(self.config.key, self.config.base_url), self.config.min_interval_seconds,
        )
        if wait > 0:
            yield {"type": "wait", "seconds": int(wait + 0.999), "provider": self.config.label}
            remaining = wait
            while remaining > 0:
                if self.stop_requested.wait(min(0.25, remaining)):
                    raise _TurnStopped
                remaining -= 0.25

    # ------------------------------------------------------------------ content

    def _append_text(self, chunk: str) -> None:
        self.text_parts.append(chunk)
        if self.blocks and self.blocks[-1]["type"] == "text":
            self.blocks[-1]["text"] += chunk
        else:
            self.blocks.append({"type": "text", "text": chunk})

    # ------------------------------------------------------------------ transport

    def _consume(self, messages: list[dict]) -> Iterator[dict[str, Any]]:
        """Single-pass text turn (providers without tool support)."""
        round_started = time.monotonic()
        for item in self.provider.stream(messages):
            self._check_stop()
            if "delta" in item:
                chunk = str(item["delta"])
                self._append_text(chunk)
                yield {"type": "delta", "text": chunk, "assistant_id": self.assistant_id}
            elif "reasoning" in item:
                chunk = str(item["reasoning"])
                self.reasoning_parts.append(chunk)
                self.reasoning_chars += len(chunk)
                yield {"type": "reasoning", "text": chunk, "assistant_id": self.assistant_id}
            elif "usage" in item and isinstance(item["usage"], dict):
                self.usage = item["usage"]
            elif "finish_reason" in item:
                self.finish_reason = str(item["finish_reason"])
        self._settle_round(round_started, "".join(self.text_parts))

    # ------------------------------------------------------------------ agent loop

    def _settle_round(self, round_started: float, round_text: str) -> None:
        latency_ms = int((time.monotonic() - round_started) * 1000)
        usage = self.accounting.settle(self.usage, round_text, latency_ms)
        # Settle from the raw provider block: the display projection drops
        # fields (cost among them) that the accounting rule must still see.
        cost = self.accounting.settle_cost(self.config, self.usage,
                                           model_call_id=getattr(self, "model_call_id", ""))
        self.round_usages.append({**usage, "cost_microusd": cost})

    def _bind_provider_sink(self) -> None:
        """Point the transport's attempt sink at this round's resource ledger.

        A sink is only wired when the provider actually makes HTTP requests; the
        offline mock has none, which is why provider_requests stays absent there.
        """
        try:
            self.provider.model_call_id = getattr(self, "model_call_id", "")
        except Exception:  # noqa: BLE001 — a frozen fake provider just ignores it
            pass
        sink = getattr(self.provider, "request_sink", None)
        if sink is None and not hasattr(self.provider, "request_sink"):
            return
        budget = self.accounting.budget

        attempts = {"n": 0}

        def emit(event: dict[str, Any]) -> None:
            # A retry beyond the first attempt must pass its own preflight before
            # the bytes leave: same rule as Work, no extra dispatch when refused.
            if event.get("phase") == "started":
                attempts["n"] += 1
                if attempts["n"] > 1:
                    budget.reserve_provider_request(
                        request_id=event["request_id"],
                        model_call_id=getattr(self, "model_call_id", ""),
                        tokens=int(getattr(self.accounting, "reserved_tokens", 0) or 0),
                        cost_microusd=int(
                            getattr(self.accounting, "reserved_cost", 0) or 0),
                        source="chat-retry",
                    )
            budget.record_provider_request(
                model_call_id=getattr(self, "model_call_id", ""), **event,
            )

        self.provider.request_sink = emit

    def _append_chain(self, event: str, detail: dict[str, Any]) -> None:
        self.thread = self.service._append(self.thread, event, {
            "assistant_id": self.assistant_id,
            "user_id": self.user_message["id"],
            **detail,
        })

    def _check_context(self, messages: list[dict], tools: list[dict], round_no: int, *, omitted: int = 0) -> None:
        if self.context_policy is None:
            return
        budget = self.context_policy.budget(self.config.max_completion_tokens)
        report = measure_request(messages, tools).assess(budget, self.context_policy.mode)
        self._append_chain("context_budget_assessed", {
            "round": round_no, "omitted_assistant_messages": omitted, **report,
        })
        if report["estimated_overflow_tokens"] and self.context_policy.mode == "enforce":
            raise AgentError("CONTEXT_CAPACITY_EXCEEDED",
                             "请求预计超过模型上下文容量，本轮未发送。请缩短输入或在新对话中汇总约束。",
                             details=report)

    def _tool_loop(self, messages: list[dict], tool_ctx) -> Iterator[dict[str, Any]]:
        registry = tool_ctx["registry"]
        permissions = tool_ctx["permissions"]
        tool_defs = tool_ctx["tool_defs"]
        max_rounds = _max_tool_rounds()
        for round_index in range(1, max_rounds + 1):
            self._check_stop()
            messages = repair_tool_protocol(messages)
            if round_index > 1:
                self._check_context(messages, tool_defs, round_index)
                # 每轮按增长后的上下文重新预留；预算不够直接终止（由调用方落链）。
                self.accounting = AnswerAccounting.prepare(
                    self.service, self.thread_id, messages, self.config,
                )
                self.model_call_id = f"mc-{secrets.token_hex(8)}"
                self._bind_provider_sink()
                self.accounting.reserve(model_call_id=self.model_call_id)
            self.usage = {}
            round_started = time.monotonic()
            round_text_parts: list[str] = []
            calls: list[dict[str, Any]] = []
            for item in self.provider.stream(messages, tools=tool_defs):
                self._check_stop()
                if "delta" in item:
                    chunk = str(item["delta"])
                    self._append_text(chunk)
                    round_text_parts.append(chunk)
                    yield {"type": "delta", "text": chunk, "assistant_id": self.assistant_id}
                elif "reasoning" in item:
                    chunk = str(item["reasoning"])
                    self.reasoning_parts.append(chunk)
                    self.reasoning_chars += len(chunk)
                    yield {"type": "reasoning", "text": chunk, "assistant_id": self.assistant_id}
                elif "usage" in item and isinstance(item["usage"], dict):
                    self.usage = item["usage"]
                elif "tool_calls" in item and isinstance(item["tool_calls"], list):
                    calls = [call for call in item["tool_calls"] if isinstance(call, dict)]
                elif "finish_reason" in item:
                    self.finish_reason = str(item["finish_reason"])
            self._settle_round(round_started, "".join(round_text_parts))
            self._check_stop()
            if not calls:
                return
            if len(calls) > MAX_CALLS_PER_ROUND:
                calls = calls[:MAX_CALLS_PER_ROUND]
                note = f"（本轮工具调用超过 {MAX_CALLS_PER_ROUND} 个，只执行前 {MAX_CALLS_PER_ROUND} 个）"
                self._append_text(note)
                yield {"type": "delta", "text": note, "assistant_id": self.assistant_id}
            self.tool_rounds = round_index
            tool_calls_payload: list[dict[str, Any]] = []
            tool_messages: list[dict[str, Any]] = []
            seen_call_ids = used_tool_call_ids(messages)
            for position, call in enumerate(calls):
                self._check_stop()
                call_id = str(call.get("id") or "").strip()
                if not call_id or call_id in seen_call_ids:
                    fallback = f"call_{round_index}_{position}"
                    suffix = 0
                    while fallback in seen_call_ids:
                        suffix += 1
                        fallback = f"call_{round_index}_{position}_{suffix}"
                    call_id = fallback
                seen_call_ids.add(call_id)
                name = str(call.get("name") or "")
                arguments = call.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments or {}, ensure_ascii=False)
                # Register the assistant tool_call before parsing, gate,
                # approval and dispatch. Every branch below appends exactly one
                # matching tool message; without this entry a denied/malformed
                # call becomes an orphan role=tool and the next provider round
                # fails with HTTP 400.
                tool_calls_payload.append({
                    "id": call_id, "type": "function",
                    "function": {"name": name, "arguments": arguments},
                })
                block = {
                    "type": "tool", "call_id": call_id, "name": name,
                    "arguments": arguments, "round": round_index, "status": "running",
                    # Unicode code points into the existing public stream. No
                    # duplicate text, and no change to provider tool messages.
                    "reasoning_end": self.reasoning_chars,
                }
                self.blocks.append(block)
                self._append_chain("chat_tool_started", {
                    "call_id": call_id, "name": name, "arguments": arguments,
                    "round": round_index,
                })
                yield {
                    "type": "tool_call", "call_id": call_id, "name": name,
                    "reasoning_end": self.reasoning_chars,
                    "arguments": arguments, "round": round_index,
                    "assistant_id": self.assistant_id,
                }
                self._check_stop()
                # 参数先解析：坏参数在审批/执行前就被拒（可修复错误）。
                try:
                    parsed = json.loads(arguments or "{}")
                    if not isinstance(parsed, dict):
                        raise ValueError("arguments must be an object")
                except ValueError as error:
                    error_info = {"code": "TOOL_ARGUMENTS_INVALID", "message": str(error)}
                    block.update(status="error", error=error_info)
                    self._append_chain("chat_tool_result", {
                        "call_id": call_id, "name": name, "round": round_index,
                        "status": "error", "error": error_info,
                    })
                    yield {"type": "tool_result", "call_id": call_id, "status": "error",
                           "error": error_info, "round": round_index,
                           "assistant_id": self.assistant_id}
                    tool_messages.append({
                        "role": "tool", "tool_call_id": call_id,
                        "content": f"ERROR {error_info['code']}: {error_info['message']}",
                    })
                    continue
                # 门控前移：未注册/不在允许清单的工具在审批前就被拒——
                # 审批只服务"允许执行"的调用，不为死请求停留。
                gate = permissions.gate(name, parsed)
                if not gate.allowed:
                    error_info = {"code": gate.code or "TOOL_DENIED",
                                  "message": gate.reason or "tool call refused by the host gate"}
                    block.update(status="error", error=error_info)
                    self._append_chain("chat_tool_result", {
                        "call_id": call_id, "name": name, "round": round_index,
                        "status": "error", "error": error_info,
                    })
                    yield {"type": "tool_result", "call_id": call_id, "status": "error",
                           "error": error_info, "round": round_index,
                           "assistant_id": self.assistant_id}
                    tool_messages.append({
                        "role": "tool", "tool_call_id": call_id,
                        "content": f"ERROR {error_info['code']}: {error_info['message']}",
                    })
                    continue
                # 按档位审批：off 不审（门控+预算仍生效）；consequential 审
                # 写工具与非只读 run_command、fetch_url；all 全审。
                # 「不再询问」粒度由共用规则决定（terminal 永不记忆；run_command
                # 覆盖全部参数并绑定工作区……）。键取自**规范化后**的参数——
                # 门已经校验过 schema，这里得到的正是处理器实际收到的意图。
                rkey = remember_key(name, _execution_intent(registry, name, parsed),
                                    workspace=str(tool_ctx.get("sandbox_root") or ""))
                # 可证只读的 run_command（ls/cat/grep…）在非 all 档免审批；
                # 判定与豁免都在 chat_tools.approval_required 一处。
                readonly_command = False
                if name == "run_command" and self.approval_mode != "all":
                    readonly_command = bool(run_command_verdict(tool_ctx, parsed).get("readonly"))
                # MCP 工具的只读/写分类来自宿主 mcp.json 的 readonlyTools；
                # 非只读 MCP 永远逐调用审批（remember_key 对其返回空串）。
                spec = registry.get(name)
                mcp_write = name.startswith("mcp__") and spec.effect != EFFECT_READ
                needs_approval = approval_required(
                    name=name, match_key=rkey, remembered=self.remembered,
                    approval_mode=self.approval_mode, readonly_command=readonly_command,
                    mcp_write=mcp_write,
                )
                if needs_approval:
                    preview = approval_preview(tool_ctx, name, parsed)
                    payload = {"call_id": call_id, "name": name, "arguments": arguments,
                               "preview": preview}
                    with self.service.pending_approval(
                        self.thread_id, self.assistant_id, payload,
                    ) as approval_id:
                        self._check_stop()
                        approval = {
                            "approval_id": approval_id, "call_id": call_id, "name": name,
                            "arguments": arguments, "preview": _preview(preview, 2000),
                            "round": round_index, "mode": self.approval_mode,
                            "can_remember": bool(rkey),
                        }
                        self._append_chain("chat_tool_approval", approval)
                        block["status"] = "awaiting"
                        yield {"type": "tool_approval", **approval, "assistant_id": self.assistant_id}
                        while True:
                            decision = self.service.request_tool_approval(
                                self.thread_id, approval_id, payload,
                            )
                            if decision is not None:
                                break
                            # Give the SSE writer a chance to detect a closed
                            # tab without a worker thread or a new tool event.
                            yield {"type": "approval_wait", "assistant_id": self.assistant_id}
                    self._append_chain("chat_tool_decision", {
                        "approval_id": approval_id, "call_id": call_id,
                        "allow": bool(decision.get("allow")),
                        "remember": bool(decision.get("remember")),
                        "reason": str(decision.get("reason") or ""),
                    })
                    if not decision.get("allow"):
                        reason_text = str(decision.get("reason") or "")
                        if reason_text == "timeout":
                            error_info = {
                                "code": "APPROVAL_TIMEOUT",
                                "message": "审批等待超时，工具调用未执行",
                            }
                        elif reason_text == "stream cancelled":
                            error_info = {
                                "code": "APPROVAL_CANCELLED",
                                "message": "对话流已取消，工具调用未执行",
                            }
                        else:
                            error_info = {
                                "code": "OPERATOR_DENIED",
                                "message": reason_text or "操作员拒绝了这个工具调用",
                            }
                        status = "cancelled" if reason_text == "stream cancelled" else "denied"
                        block.update(status=status, error=error_info)
                        self._append_chain("chat_tool_result", {
                            "call_id": call_id, "name": name, "round": round_index,
                            "status": status, "error": error_info,
                        })
                        yield {"type": "tool_result", "call_id": call_id,
                               "status": "cancelled" if status == "cancelled" else "error",
                               "error": error_info, "round": round_index,
                               "assistant_id": self.assistant_id}
                        if status == "cancelled":
                            raise _TurnStopped
                        tool_messages.append({
                            "role": "tool", "tool_call_id": call_id,
                            "content": f"ERROR {error_info['code']}: {error_info['message']}",
                        })
                        continue
                remember_after = ""
                if needs_approval and name in ("write_file", "edit_file"):
                    # Both write and edit approvals bind a pre-state. A preview
                    # that never established one cannot authorize execution, and
                    # a target that drifted while waiting is refused: the model
                    # must look again and produce a fresh proposal/preview.
                    problem = preview_problem(preview)
                    code = ""
                    message = ""
                    if problem:
                        code = "TOOL_PREVIEW_UNAVAILABLE"
                        message = (f"审批预览未建立有效前置状态（{problem}），本次批准不生效；"
                                   "请重新提案生成新预览")
                    else:
                        current = approval_preview(tool_ctx, name, parsed)
                        current_problem = preview_problem(current)
                        if current_problem or not preview_matches(preview, current):
                            reason = current_problem or "目标文件内容在审批期间发生了变化"
                            code = "TOOL_PRECONDITION_CHANGED"
                            message = (f"审批后文件状态已变，本次写入未执行（{reason}）；"
                                       "请重新读取文件后再提案")
                    if code:
                        error_info = {"code": code, "message": message}
                        block.update(status="error", error=error_info)
                        self._append_chain("chat_tool_result", {
                            "call_id": call_id, "name": name, "round": round_index,
                            "status": "error", "error": error_info,
                        })
                        yield {"type": "tool_result", "call_id": call_id,
                               "status": "error", "error": error_info,
                               "round": round_index, "assistant_id": self.assistant_id}
                        tool_messages.append({
                            "role": "tool", "tool_call_id": call_id,
                            "content": f"ERROR {error_info['code']}: {error_info['message']}",
                        })
                        continue
                if needs_approval and decision.get("remember") and rkey:
                    # 空键 = 不可记忆（terminal 等）：存进去等于放行后续一切调用。
                    # 记忆只在预览/前置状态校验通过后生效；执行失败则回滚。
                    remember_after = rkey
                # Stop is cooperative. A dispatched operation keeps its real
                # result, while later tools and provider rounds cannot start.
                self._check_stop()
                newly_remembered = False
                if remember_after:
                    newly_remembered = remember_after not in self.remembered
                    self.remembered.add(remember_after)
                block["status"] = "running"
                observation, error = execute_chat_tool(
                    registry, permissions, self.accounting.budget, name, parsed,
                    tool_call_id=f"tc-{call_id}",
                )
                if error is not None and error.get("outcome") == "unknown":
                    if newly_remembered:
                        self.remembered.discard(remember_after)
                    # 与 Work 同一条规则（runtime.tool_outcome）：调用已分发但结果
                    # 无法证明——不得当成失败继续，也不得让模型换个说法重发。
                    # 回合在这里终止，链上留下可对账的未知事件与终态码。
                    block.update(status="error", error=error)
                    self._append_chain("chat_tool_unknown", {
                        "call_id": call_id, "name": name, "round": round_index,
                        **{k: error.get(k) for k in
                           ("tool", "code", "message", "outcome", "retryable",
                            "requires_operator_review") if k in error},
                    })
                    self._append_chain("chat_tool_result", {
                        "call_id": call_id, "name": name, "round": round_index,
                        "status": "unknown", "error": error,
                    })
                    yield {
                        "type": "tool_result", "call_id": call_id, "status": "unknown",
                        "error": error, "round": round_index,
                        "assistant_id": self.assistant_id,
                    }
                    raise AgentError(
                        "TOOL_OUTCOME_UNKNOWN",
                        f"{name!r} 已分发但结果未知（{error.get('code')}）："
                        "不自动重试，回合就此终止；请核对副作用后再决定下一步",
                        retryable=False,
                        details={"tool": name, "cause": error.get("code"),
                                 "outcome": "unknown"},
                    )
                if error is not None:
                    if newly_remembered:
                        self.remembered.discard(remember_after)
                    block.update(status="error", error=error)
                    self._append_chain("chat_tool_result", {
                        "call_id": call_id, "name": name, "round": round_index,
                        "status": "error", "error": error,
                    })
                    yield {
                        "type": "tool_result", "call_id": call_id, "status": "error",
                        "error": error, "round": round_index,
                        "assistant_id": self.assistant_id,
                    }
                    tool_messages.append({
                        "role": "tool", "tool_call_id": call_id,
                        "content": f"ERROR {error.get('code')}: {error.get('message')}",
                    })
                else:
                    result = observation.get("result") or {}
                    result_hash = observation.get("result_hash") or ""
                    trust = trust_for_tool(name).value
                    preview, stored_result, model_text, result_truncated = \
                        _bounded_result(result)
                    block.update(status="ok", result=preview,
                                 result_hash=result_hash, trust=trust)
                    self._append_chain("chat_tool_result", {
                        "call_id": call_id, "name": name, "round": round_index,
                        "status": "ok", "result": stored_result,
                        "result_hash": result_hash, "trust": trust,
                        **({"result_truncated": True} if result_truncated else {}),
                    })
                    yield {
                        "type": "tool_result", "call_id": call_id, "status": "ok",
                        "result": preview, "result_hash": result_hash,
                        "trust": trust, "round": round_index,
                        "assistant_id": self.assistant_id,
                    }
                    tool_messages.append({
                        "role": "tool", "tool_call_id": call_id,
                        "content": model_text,
                    })
            messages.append({
                "role": "assistant", "content": "", "tool_calls": tool_calls_payload,
            })
            messages.extend(tool_messages)
        # 轮数用尽仍有未完成的调用：如实说明，不制造"已完成"的假象。
        note = f"（已达到工具调用轮数上限 {max_rounds}，先停在这里）"
        self.finish_reason = "tool_rounds_exhausted"
        self._append_text(note)
        yield {"type": "delta", "text": note, "assistant_id": self.assistant_id}

    # ------------------------------------------------------------------ completion

    def _aggregate_usage(self) -> dict[str, Any]:
        if not self.round_usages:
            return self.accounting.settle(self.usage, "".join(self.text_parts),
                                          int((time.monotonic() - self.started) * 1000))
        prompt = sum(int(item.get("prompt_tokens") or 0) for item in self.round_usages)
        completion = sum(int(item.get("completion_tokens") or 0) for item in self.round_usages)
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "latency_ms": int((time.monotonic() - self.started) * 1000),
        }

    def _tool_summary(self) -> list[dict[str, Any]]:
        summary = []
        for block in self.blocks:
            if block["type"] != "tool":
                continue
            item = {
                "call_id": block["call_id"], "name": block["name"],
                "arguments": block["arguments"], "round": block["round"],
                "status": block["status"],
            }
            if block.get("error"):
                item["error"] = block["error"]
                if block["error"].get("outcome") == "unknown":
                    # 未知不是失败：下游（界面、对账、下一轮对话）必须能分辨。
                    item["outcome"] = "unknown"
                    item["retryable"] = False
                item["content"] = f"ERROR {block['error'].get('code')}: {block['error'].get('message')}"
            elif "result" in block:
                item["content"] = json.dumps(block["result"], ensure_ascii=False,
                                             default=str)[:MAX_RESULT_CHARS]
            if block.get("result_hash"):
                item["result_hash"] = block["result_hash"]
            summary.append(item)
        return summary

    def _complete(self) -> dict[str, Any]:
        from .chat_protocol import CHAT_VERSION, parse_action_block

        raw_text = "".join(self.text_parts)
        usage = self._aggregate_usage()
        if self.round_usages:
            # 每轮已用 settle_cost 记账；汇总只做求和，不能再次 charge。
            actual_cost = sum(int(item.get("cost_microusd") or 0) for item in self.round_usages)
        else:
            actual_cost = self.accounting.settle_cost(self.config, usage)
        text, action = parse_action_block(raw_text)
        receipt_ref = self.service.receipts.issue(
            intent={
                "thread_id": self.thread_id,
                "user_message_id": self.user_message["id"],
                "assistant_id": self.assistant_id,
            },
            plan={"version": CHAT_VERSION, "kind": "answer", "model": self.config.model},
            usage={
                "provider": self.config.key,
                "model": self.config.model,
                "tokens": usage["total_tokens"],
                "cost_microusd": actual_cost,
                "latency_ms": usage["latency_ms"],
                "finish_reason": self.finish_reason or "stop",
                "tool_rounds": self.tool_rounds,
                "external_billing": "not-verified",
            },
        )
        public_usage = {
            **usage,
            "cost_microusd": actual_cost,
            "reserved_tokens": self.accounting.reserved_tokens,
            "reserved_cost_microusd": self.accounting.reserved_cost,
        }
        detail = {
            "id": self.assistant_id,
            "user_id": self.user_message["id"],
            "text": text,
            "reasoning": "".join(self.reasoning_parts),
            "status": "ok",
            "usage": public_usage,
            "receipt_ref": receipt_ref,
            "provider": self.config.key,
            "model": self.config.model,
        }
        if action:
            detail["action"] = action
        if any(block["type"] == "tool" for block in self.blocks):
            detail["blocks"] = list(self.blocks)
            detail["tool_calls"] = self._tool_summary()
        self.thread = self.service._append(self.thread, "chat_assistant", detail)
        self.finalised = True
        message = {
            "id": self.assistant_id,
            "role": "assistant",
            "text": text,
            "reasoning": detail["reasoning"],
            "status": "ok",
            "usage": public_usage,
            "receipt_ref": receipt_ref,
            "provider": self.config.key,
            "model": self.config.model,
            "error": {},
            "at": "",
            "seq": self.thread.sequence,
        }
        # Same rule as the replay: no proposal, no action field. The client
        # treats a present-but-empty action as "render the proposal card".
        if action:
            message["action"] = action
        if "blocks" in detail:
            message["blocks"] = detail["blocks"]
            message["tool_calls"] = detail["tool_calls"]
        return {
            "type": "done", "message": message,
            "budget": self.accounting.snapshot(), "thread_id": self.thread_id,
        }

    def _stream_error(self, error: Exception) -> dict[str, Any]:
        text = "".join(self.text_parts)
        code = error.code if isinstance(error, AgentError) else "CHAT_STREAM_FAILED"
        message = error.message if isinstance(error, AgentError) else f"{type(error).__name__}: {error}"
        detail = {
            "assistant_id": self.assistant_id,
            "user_id": self.user_message["id"],
            "code": code,
            "message": message,
            "text": text,
            "reasoning": "".join(self.reasoning_parts),
            "usage": self.usage,
        }
        if self.blocks:
            detail["blocks"] = list(self.blocks)
        self.thread = self.service._append(self.thread, "chat_error", detail)
        self.finalised = True
        return {
            "type": "error", "code": code, "message": message,
            "assistant_id": self.assistant_id, "partial": text,
            "budget": self.accounting.snapshot(),
        }

    def _cancel(self) -> None:
        # Only a pending approval proves non-dispatch here. Preserve outcomes
        # already observed (including unknown) instead of rewriting history.
        for block in self.blocks:
            if block.get("type") != "tool" or block.get("status") not in ("running", "awaiting"):
                continue
            waiting = block["status"] == "awaiting"
            error_info = {
                "code": "APPROVAL_CANCELLED" if waiting else "CHAT_CANCELLED",
                "message": "审批已取消，工具调用未执行" if waiting else "对话流已取消，此工具调用未完成",
            }
            block.update(status="cancelled" if waiting else "error", error=error_info)
            self._append_chain("chat_tool_result", {
                "call_id": block.get("call_id"), "name": block.get("name"),
                "round": block.get("round"), "status": block["status"], "error": error_info,
            })
        detail = {
            "assistant_id": self.assistant_id,
            "user_id": self.user_message["id"],
            "text": "".join(self.text_parts),
            "reasoning": "".join(self.reasoning_parts),
            "usage": self.usage,
            "provider": self.config.key,
            "model": self.config.model,
        }
        if self.blocks:
            detail["blocks"] = list(self.blocks)
        self.service._append(self.thread, "chat_cancelled", detail)
        self.finalised = True
