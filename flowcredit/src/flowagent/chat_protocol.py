"""Chat protocol: version tag and the strict fcode_action parser.

Extracted from flowagent.chat so flowagent.chat_answer can reuse it
without forming an import cycle (chat imports chat_answer lazily).
"""

from __future__ import annotations

import json
import re
from typing import Any


CHAT_VERSION = "flowagent.chat/v1"


def tool_protocol_violations(messages: list[dict[str, Any]]) -> list[str]:
    """Return every assistant tool_calls / role=tool pairing violation.

    OpenAI-compatible providers reject both directions: a tool message whose
    ``tool_call_id`` has no preceding assistant tool_calls, and an assistant
    tool_call that lacks a matching tool response before the next non-tool
    message. This is the invariant the Chat loop and its replay must uphold.
    """
    violations: list[str] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        role = message.get("role") if isinstance(message, dict) else None
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        if role == "assistant" and isinstance(calls, list):
            ids: list[str] = []
            for call in calls:
                if not isinstance(call, dict):
                    violations.append("assistant tool_calls contains a non-object entry")
                    continue
                call_id = call.get("id")
                if not isinstance(call_id, str) or not call_id:
                    violations.append("assistant tool_call is missing a non-empty id")
                    continue
                if call_id in ids:
                    violations.append(f"assistant has duplicate tool_call id {call_id!r}")
                else:
                    ids.append(call_id)
            responded: set[str] = set()
            cursor = index + 1
            while cursor < len(messages) and isinstance(messages[cursor], dict) \
                    and messages[cursor].get("role") == "tool":
                tool_call_id = messages[cursor].get("tool_call_id")
                if not isinstance(tool_call_id, str) or tool_call_id not in ids:
                    violations.append(
                        f"orphan tool message for call id {tool_call_id!r}"
                    )
                elif tool_call_id in responded:
                    violations.append(
                        f"duplicate tool response for call id {tool_call_id!r}"
                    )
                else:
                    responded.add(tool_call_id)
                cursor += 1
            for call_id in ids:
                if call_id not in responded:
                    violations.append(
                        f"tool_call id {call_id!r} has no tool response"
                    )
            index = cursor
            continue
        if role == "tool":
            violations.append(
                f"orphan tool message for call id {message.get('tool_call_id')!r}"
            )
        index += 1
    return violations


def repair_tool_protocol(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build a protocol-valid copy of a ChatProvider message history.

    Durable thread history is never rewritten. This runs at the provider
    boundary for old/corrupt histories and after compaction: orphan tool
    messages are dropped, duplicate calls are removed, and a missing response
    becomes an explicit TOOL_OUTCOME_UNKNOWN tool message rather than an
    infinite provider 400.
    """
    repaired: list[dict[str, Any]] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if not isinstance(message, dict):
            index += 1
            continue
        calls = message.get("tool_calls")
        if message.get("role") == "assistant" and isinstance(calls, list):
            valid_calls: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for call in calls:
                if not isinstance(call, dict):
                    continue
                call_id = call.get("id")
                if not isinstance(call_id, str) or not call_id or call_id in seen_ids:
                    continue
                seen_ids.add(call_id)
                valid_calls.append(call)
            responses: dict[str, dict[str, Any]] = {}
            cursor = index + 1
            while cursor < len(messages) and isinstance(messages[cursor], dict) \
                    and messages[cursor].get("role") == "tool":
                tool_call_id = messages[cursor].get("tool_call_id")
                if (isinstance(tool_call_id, str) and tool_call_id in seen_ids
                        and tool_call_id not in responses):
                    responses[tool_call_id] = messages[cursor]
                cursor += 1
            if valid_calls:
                repaired.append({**message, "tool_calls": valid_calls})
                for call in valid_calls:
                    call_id = call["id"]
                    repaired.append(responses.get(call_id) or {
                        "role": "tool", "tool_call_id": call_id,
                        "content": (
                            "ERROR TOOL_OUTCOME_UNKNOWN: this tool call has no recorded "
                            "result in the replayed history; do not assume it succeeded"
                        ),
                    })
            else:
                cleaned = {key: value for key, value in message.items()
                           if key != "tool_calls"}
                if cleaned.get("content") or cleaned.get("role"):
                    repaired.append(cleaned)
            index = cursor
            continue
        if message.get("role") == "tool":
            # Orphan tool message outside an assistant tool_calls group.
            index += 1
            continue
        repaired.append(message)
        index += 1
    return repaired


def used_tool_call_ids(messages: list[dict[str, Any]]) -> set[str]:
    """Every call id already present in a message history."""
    used: set[str] = set()
    for message in messages:
        if not isinstance(message, dict):
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            if isinstance(call, dict) and isinstance(call.get("id"), str) and call["id"]:
                used.add(call["id"])
    return used


_ACTION_BLOCK = re.compile(r"```fcode_action\s*\n(.*?)\n```", re.DOTALL)

#: Governance chat uses a separate proposal block. It never executes an
#: audit directly: the host validates it and the operator confirms it.
_GOV_ACTION_BLOCK = re.compile(r"```gov_action\s*\n(.*?)\n```", re.DOTALL)
_GOV_ACTION_BY_BOT = {
    "auditor": "audit",
    "verifier": "verify",
    "analyst": "analyze",
}
_GOV_ACTION_MAX_BYTES = 2_000


ACTION_MODES = ("script", "research", "open")


_ACTION_MAX_BYTES = 2_000


_ACTION_MAX_SOURCES = 5


def _read_action(payload_text: str) -> dict[str, Any] | None:
    """One candidate block to a proposal, or None if it is not one."""
    if len(payload_text.encode("utf-8")) > _ACTION_MAX_BYTES:
        return None
    try:
        payload = json.loads(payload_text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    goal = payload.get("goal")
    if not isinstance(goal, str) or not 5 <= len(goal.strip()) <= 600:
        return None
    mode = str(payload.get("mode") or "script").strip().lower()
    if mode not in ACTION_MODES:
        return None
    action: dict[str, Any] = {"goal": goal.strip(), "mode": mode}
    reason = payload.get("reason")
    if isinstance(reason, str) and reason.strip():
        action["reason"] = reason.strip()[:200]
    sources = payload.get("sources")
    if isinstance(sources, list):
        clean: list[str] = []
        for item in sources:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if text and text not in clean:
                clean.append(text)
        if clean:
            action["sources"] = clean[:_ACTION_MAX_SOURCES]
    return action


def _read_gov_action(payload_text: str) -> dict[str, Any] | None:
    """Validate one governance proposal without executing it."""
    if len(payload_text.encode("utf-8")) > _GOV_ACTION_MAX_BYTES:
        return None
    try:
        payload = json.loads(payload_text)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    bot_id = str(payload.get("bot_id") or "").strip().lower()
    if bot_id not in _GOV_ACTION_BY_BOT:
        return None
    action = str(payload.get("action") or _GOV_ACTION_BY_BOT[bot_id]).strip().lower()
    if action != _GOV_ACTION_BY_BOT[bot_id]:
        return None
    target = str(payload.get("target") or "").strip()
    if len(target) > 500:
        return None
    # An auditor needs a concrete target. Verifier/analyst may leave it empty;
    # the server resolves the latest completed audit at confirmation time.
    if bot_id == "auditor" and not target:
        return None
    item: dict[str, Any] = {
        "kind": "gov",
        "bot_id": bot_id,
        "action": action,
        "target": target,
    }
    for key in ("target_md", "osv_snapshot"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            item[key] = value.strip()[:500]
    reason = payload.get("reason")
    if isinstance(reason, str) and reason.strip():
        item["reason"] = reason.strip()[:200]
    return item


def parse_gov_action_block(text: str) -> tuple[str, dict[str, Any] | None]:
    """Split one governance answer into (visible_text, gov_action | None)."""
    raw = str(text or "")
    action: dict[str, Any] | None = None
    found = False
    for candidate in _GOV_ACTION_BLOCK.finditer(raw):
        found = True
        valid = _read_gov_action(candidate.group(1).strip())
        if valid is not None:
            action = valid
    if not found or action is None:
        return raw, None
    return _GOV_ACTION_BLOCK.sub("", raw).strip(), action


def parse_action_block(
    text: str, *, block: str = "fcode_action"
) -> tuple[str, dict[str, Any] | None]:
    """Split one finished answer into (visible_text, action | None).

    The last block that reads as a whole proposal wins: a model may quote the
    format while explaining it, and a malformed tail (or an earlier draft) must
    not void a proposal it really made. Every candidate is validated by the
    same rules — invalid JSON, an out-of-range goal, an unknown mode or an
    oversized payload simply are not proposals. With no valid block the answer
    is returned exactly as written, a malformed one included: no silent repair.
    """
    if block == "gov_action":
        return parse_gov_action_block(text)
    raw = str(text or "")
    action: dict[str, Any] | None = None
    found = False
    for candidate in _ACTION_BLOCK.finditer(raw):
        found = True
        valid = _read_action(candidate.group(1).strip())
        if valid is not None:
            action = valid
    if not found:
        return raw, None
    if action is None:
        return raw, None
    # The machinery leaves the bubble: every block goes, whichever one won.
    visible = _ACTION_BLOCK.sub("", raw).strip()
    return visible, action
