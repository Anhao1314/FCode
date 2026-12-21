"""Pure readers for delivery facts shared by Delivery and ArtifactBook.

The event chain is the strongest record of a tool write: each committed
``tool_succeeded`` event has a sequence and, for a batch round, one event per
action. Older traces predate batch ``observations`` and may carry only
``rounds``; those are still read, with an explicit ``source`` label so callers
can distinguish a committed event from round fallback. This module is a pure
function of the trace document: no clock, database or environment access.
"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

__all__ = [
    "WRITE_TOOLS",
    "artifact_id_for",
    "chain_head",
    "normalize_path",
    "write_facts",
]

WRITE_TOOLS = ("write_file", "edit_file", "run_command", "terminal")


def normalize_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def chain_head(trace: dict[str, Any]) -> str:
    """Prefer the current ``head_hash`` field and keep legacy ``head``."""
    chain = trace.get("chain") if isinstance(trace.get("chain"), dict) else {}
    for key in ("head_hash", "head"):
        value = chain.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _integer(value: Any, default: int = 0) -> int:
    parsed = _int(value)
    return default if parsed is None else parsed


def _fact(*, path: str, tool: str, round_no: int, event_sequence: int | None,
          action_index: int, result_index: int, sha256: str,
          bytes_: int | None, commit: str, source: str) -> dict[str, Any]:
    return {
        "path": path,
        "tool": tool,
        "round": round_no,
        "eventSequence": event_sequence,
        "actionIndex": action_index,
        "resultIndex": result_index,
        "sha256": sha256,
        "bytes": bytes_,
        "commit": commit,
        "source": source,
    }


def _result_facts(result: Any, *, tool: str, arguments: dict[str, Any],
                  round_no: int, event_sequence: int | None,
                  action_index: int, source: str) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    parent_changed = result.get("changed")
    rows = result.get("results")
    if tool in ("run_command", "terminal"):
        hashes = result.get("new_hashes")
        if not isinstance(hashes, dict):
            return []
        rows = []
        for key, value in sorted(hashes.items()):
            row = value if isinstance(value, dict) else {"sha256": value}
            digest = row.get("sha256_after") or row.get("sha256")
            if isinstance(digest, str) and digest.strip():
                rows.append({**row, "path": row.get("path") or key})
    if isinstance(rows, list):
        items = [(index, row, False) for index, row in enumerate(rows)
                 if isinstance(row, dict)]
    else:
        items = [(0, result, True)]
    facts: list[dict[str, Any]] = []
    for result_index, row, allow_argument_path in items:
        changed = row.get("changed")
        if changed is None:
            changed = parent_changed
        if changed is False:
            continue
        raw_path = row.get("path")
        if not raw_path and allow_argument_path:
            raw_path = arguments.get("path")
        path = normalize_path(raw_path)
        if not path:
            continue
        sha = str(row.get("sha256_after") or row.get("sha256") or "")
        raw_bytes = row.get("bytes")
        size = _int(raw_bytes)
        facts.append(_fact(
            path=path,
            tool=tool,
            round_no=round_no,
            event_sequence=event_sequence,
            action_index=action_index,
            result_index=result_index,
            sha256=sha,
            bytes_=size,
            commit=str(row.get("commit") or ""),
            source=source,
        ))
    return facts


def _event_facts(trace: dict[str, Any]) -> list[dict[str, Any]]:
    indexed = [
        (position, event) for position, event in enumerate(trace.get("events") or [])
        if isinstance(event, dict) and event.get("type") == "tool_succeeded"
    ]
    indexed.sort(key=lambda pair: (_int(pair[1].get("sequence")) or 0, pair[0]))
    counters: dict[int, int] = defaultdict(int)
    facts: list[dict[str, Any]] = []
    for _, event in indexed:
        sequence = _int(event.get("sequence"))
        if sequence is None or sequence <= 0:
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        detail = payload.get("detail") if isinstance(payload.get("detail"), dict) else {}
        round_no = _integer(detail.get("round"), 0)
        action_index = counters[round_no]
        counters[round_no] += 1
        tool = str(detail.get("tool") or "")
        if tool not in WRITE_TOOLS:
            continue
        arguments = detail.get("arguments") if isinstance(detail.get("arguments"), dict) else {}
        facts.extend(_result_facts(
            detail.get("result"), tool=tool, arguments=arguments,
            round_no=round_no, event_sequence=sequence,
            action_index=action_index, source="event",
        ))
    return facts


def _round_facts(trace: dict[str, Any]) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    rounds = trace.get("rounds") if isinstance(trace.get("rounds"), list) else []
    for round_ in rounds:
        if not isinstance(round_, dict):
            continue
        round_no = _integer(round_.get("index"), 0)
        batch = round_.get("observations")
        if isinstance(batch, list) and batch:
            observations = batch
        else:
            single = round_.get("observation")
            observations = [single] if isinstance(single, dict) else []
        for action_index, observation in enumerate(observations):
            if not isinstance(observation, dict):
                continue
            tool = str(observation.get("tool") or "")
            if tool not in WRITE_TOOLS:
                continue
            arguments = (observation.get("arguments")
                         if isinstance(observation.get("arguments"), dict) else {})
            facts.extend(_result_facts(
                observation.get("result"), tool=tool, arguments=arguments,
                round_no=round_no, event_sequence=None,
                action_index=action_index, source="rounds",
            ))
    return facts


def _match_key(fact: dict[str, Any], *, with_round: bool = True) -> tuple:
    if with_round:
        return (fact["round"], fact["tool"], fact["path"], fact["sha256"])
    return (fact["tool"], fact["path"], fact["sha256"])


def write_facts(trace: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every write fact in trace order, with event facts preferred.

    Committed ``tool_succeeded`` events supply the strong version of each
    action. Round observations are matched one-for-one against event facts so
    a normal trace never doubles its history; an unmatched round fact is kept
    with ``source='rounds'`` (the singular observation is used only when a
    round has no ``observations`` list at all).
    """
    events = _event_facts(trace)
    rounds = _round_facts(trace)
    buckets: dict[tuple, deque] = defaultdict(deque)
    wildcard: dict[tuple, deque] = defaultdict(deque)
    for fact in events:
        key = _match_key(fact)
        if fact["round"] > 0:
            buckets[key].append(fact)
        else:
            wildcard[_match_key(fact, with_round=False)].append(fact)
    unmatched_rounds: list[dict[str, Any]] = []
    for fact in rounds:
        key = _match_key(fact)
        if buckets.get(key):
            buckets[key].popleft()
            continue
        if fact["round"] <= 0 and wildcard.get(_match_key(fact, with_round=False)):
            wildcard[_match_key(fact, with_round=False)].popleft()
            continue
        unmatched_rounds.append(fact)
    combined = [*events, *unmatched_rounds]
    combined.sort(key=lambda fact: (
        fact["round"],
        fact["actionIndex"],
        fact["resultIndex"],
        fact["eventSequence"] or 0,
    ))
    return combined


def artifact_id_for(run_id: str, fact: dict[str, Any]) -> str:
    """Stable operation identity: event sequence + result item, or legacy shape."""
    sequence = _int(fact.get("eventSequence"))
    result_index = _integer(fact.get("resultIndex"), 0)
    if sequence is not None and sequence > 0:
        return f"{run_id}:e{sequence}:i{result_index}"
    return (f"{run_id}:r{_integer(fact.get('round'), 0)}:"
            f"o{_integer(fact.get('actionIndex'), 0)}:i{result_index}")
