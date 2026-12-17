"""Deterministic views of ChatService's active branch. No inference or storage."""
from __future__ import annotations

from typing import Any

ORIGIN_VERSION = "fcode.chat-origin/v2"
MAX_CHARS = 24 * 600  # Existing handoff text allowance, shared across whole messages.
MAX_ROWS = 128


def _eligible(row: dict) -> bool:
    return (row.get("role") in ("user", "assistant") and row.get("status", "ok") == "ok"
            and isinstance(row.get("text"), str))


def chat_history(rows: list[dict], recent: int) -> tuple[list[dict], str]:
    """Extend the normal tail with earlier user text, never old file bodies."""
    boundary = max(0, len(rows) - recent)
    tail = [row for row in rows[boundary:] if _eligible(row)]
    if not boundary:
        return tail, ""
    prior = [row for row in rows[:boundary] if _eligible(row) and row["role"] == "user"]
    anchors = {}
    remaining = MAX_CHARS
    # Keep the initial request first, then favour more recent corrections.
    for i in sorted(range(len(prior)), key=lambda i: (i != 0, -i)):
        text = prior[i]["text"]
        if text and len(text) <= remaining and len(anchors) < MAX_ROWS:
            anchors[i] = {"role": "user", "text": text}
            remaining -= len(text)
    notice = (f"\n\n较早的用户消息保留 {len(anchors)} 条，省略 {len(prior) - len(anchors)} 条。"
              "早期附件与助手回复未载入。用户更正以最新有效消息为准，缺少必要内容时请先询问。")
    return [anchors[i] for i in sorted(anchors)] + tail, notice


def freeze_origin(thread: dict[str, Any], anchor: str, role: str) -> dict[str, Any]:
    """Freeze a selected active turn and its prefix. Never accept client transcripts."""
    rows = thread["messages"]
    end = next((i for i, row in enumerate(rows) if row.get("id") == anchor), None)
    if end is None or rows[end]["role"] != role or not _eligible(rows[end]):
        raise ValueError("所选消息已失效，请刷新对话后重新委托。")
    if role == "assistant" and any(row["role"] == "user" for row in rows[end + 1:]):
        raise ValueError("提案后有新的用户消息，请按最新要求重新生成提案。")
    selected = {}
    remaining = MAX_CHARS
    attachments = omitted = 0
    for i in range(end + 1):
        row = rows[i]
        if not _eligible(row) or row["role"] != "user":
            continue
        count = len(row.get("attachments") or [])
        attachments += count
        text = row["text"]
        if count:
            text += f"\n[附件 {count} 个，正文未交接。如任务依赖附件，请先向用户索取。]"
        if not text:
            continue
        if len(text) > remaining or len(selected) >= MAX_ROWS:
            raise ValueError("用户消息超出交接容量（14400 字或 128 条），请在新对话中汇总目标和约束后重试。")
        selected[i] = {"role": "user", "text": text}
        remaining -= len(text)
    for i in range(end, -1, -1):
        row = rows[i]
        if not _eligible(row) or row["role"] != "assistant" or not row["text"]:
            continue
        if len(row["text"]) > remaining or len(selected) >= MAX_ROWS:
            omitted += 1
            continue
        selected[i] = {"role": "assistant", "text": row["text"]}
        remaining -= len(row["text"])
    return {
        "version": ORIGIN_VERSION, "threadId": thread["id"], "threadTitle": thread.get("title", ""),
        "messageId": anchor, "chainHead": thread["chain_head"],
        "messages": [selected[i] for i in sorted(selected)],
        "omittedAssistantMessages": omitted, "excludedAttachments": attachments,
    }


def replay_tool_groups(calls: list[dict]) -> list[dict]:
    """Replay whole recent rounds with their stored results, never a new text slice."""
    from itertools import groupby

    groups = [list(group) for _, group in groupby(calls, key=lambda c: c.get("round"))]
    kept = []
    slots, chars = 8, 16_000
    for group in reversed(groups):
        ids = [call.get("call_id") for call in group]
        if (not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != len(ids)
                or not all(call.get("name") and isinstance(call.get("content"), str) for call in group)):
            continue
        size = sum(len(call["content"]) for call in group)
        if len(group) > slots or size > chars:
            break
        slots -= len(group)
        chars -= size
        kept.append(group)
    messages = []
    for group in reversed(kept):
        messages.append({
            "role": "assistant", "content": "",
            "tool_calls": [
                {"id": call["call_id"], "type": "function",
                 "function": {"name": call["name"], "arguments": str(call.get("arguments") or "{}")}}
                for call in group
            ],
        })
        messages.extend({"role": "tool", "tool_call_id": call["call_id"], "content": call["content"]}
                        for call in group)
    return messages
