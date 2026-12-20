"""Round progress: the host's deterministic idle-round classifier.

What ends a run is its outcome — verified, partial, blocked or stalled — not a
call count. This module owns the "stalled" verdict, and it is deliberately
narrow: a completed round is idle only when the chain proves it added nothing.

* ``repeated_actions`` — every action of the round repeats an action of the
  previous round exactly: same tool, same arguments, same result hash (the
  same file read, the same command, the same output);
* ``repeated_failure`` — every action failed, and each failure already
  happened in the previous round with the same tool, arguments and code.

Everything else is neutral. That includes rounds with no actions (a plan
addition, a rejected proposal, a blocked report) and rounds that only wait on
a background job or a subagent: an identical "still running" is time passing,
not a loop.

One classifier, two callers. The loop uses it to steer and then stop a run;
:func:`efficiency_report` replays the same verdicts over a finished run's event
chain, so an after-the-fact report agrees with what the loop acted on. Every
number here is an integer: ratios are basis points, never floats.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from .parallel import PARALLEL_READ_TOOLS

__all__ = [
    "IDLE_NOTICE_AT",
    "IDLE_STOP_AT",
    "WAIT_TOOLS",
    "Action",
    "ProgressTracker",
    "actions_by_round",
    "actions_from_records",
    "efficiency_report",
    "idle_reason",
    "run_efficiency",
]

#: One wasted round is already worth telling the model about; two in a row
#: stop the run before a third is paid for. A round is "wasted" only when the
#: round before it already contains everything it did, so a pure loop pays for
#: three calls in total: the original and two identical repeats.
IDLE_NOTICE_AT = 1
IDLE_STOP_AT = 2

#: An identical result from these means "still running", not "nothing happened".
WAIT_TOOLS = frozenset({"job_control", "subagent_join"})

#: Result fields that measure the call rather than the world. A command's
#: result hash covers them, so the same command with the same output never
#: hashes the same twice; a repeat is judged on everything else.
VOLATILE_RESULT_KEYS = frozenset({
    "duration_ms", "elapsed_ms", "latency_ms", "duration_seconds",
    "started_at", "finished_at",
})

REPEATED_READS_INSTRUCTION = (
    "These reads returned the same evidence twice. Reuse it, change the query "
    "to resolve a missing fact, or explain the blocker. Do not assume permission to write."
)
REPEATED_ACTIONS_INSTRUCTION = (
    "The last round repeated earlier actions and got identical results, so it "
    "added nothing. Reuse that evidence, change the action or the query to "
    "resolve what is missing, or report what blocks you. One more identical "
    "round stops this run."
)


def _arguments_key(arguments: Any) -> str:
    return json.dumps(
        arguments if arguments is not None else {}, ensure_ascii=False,
        sort_keys=True, separators=(",", ":"), default=str,
    )


def _content_digest(tool: str, result: dict[str, Any]) -> str | None:
    """The digest of what an observation is *about*, when it carries one.

    The host folds a repeated observation instead of paying for it again: a
    second full read comes back with its content omitted, a second motion
    check with no new browser render. Those results differ from the first one
    byte for byte, so their hashes prove nothing; the digest of the unchanged
    thing is what makes the repeat visible.
    """
    if result.get("unchanged") and result.get("file_sha256"):
        return str(result["file_sha256"])
    if tool in ("read_file", "read_file_raw") and not result.get("range") and result.get("sha256"):
        return str(result["sha256"])
    if tool == "motion_check" and result.get("sha256"):
        return f"artifact:{result['sha256']}"
    return None


@dataclass(frozen=True)
class Action:
    """One tool call and how it ended, reduced to what proves a repeat."""

    round: int
    tool: str
    arguments: dict[str, Any] = field(default_factory=dict)
    result_hash: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    error_code: str = ""

    @property
    def identity(self) -> str:
        """What the action produced: an error code or a content digest."""
        if self.error_code:
            return f"error:{self.error_code}"
        digest = _content_digest(self.tool, self.result)
        if digest is not None:
            return digest
        if any(key in self.result for key in VOLATILE_RESULT_KEYS):
            stable = {key: value for key, value in self.result.items()
                      if key not in VOLATILE_RESULT_KEYS}
            return "content:" + hashlib.sha256(
                _arguments_key(stable).encode("utf-8"),
            ).hexdigest()
        return self.result_hash

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.tool, _arguments_key(self.arguments), self.identity)


def actions_from_records(records: Iterable[Any], round_no: int) -> list[Action]:
    """Actions of one round from the loop's working memory, in call order."""
    return [
        Action(
            round=int(record.round), tool=str(record.tool),
            arguments=dict(record.arguments or {}),
            result_hash=str(record.result_hash or ""),
            result=dict(record.result or {}),
        )
        for record in records
        if int(getattr(record, "round", 0)) == round_no
    ]


def actions_by_round(events: Iterable[dict[str, Any]]) -> dict[int, list[Action]]:
    """Actions per round from a task's event chain, in outcome order.

    An action is its outcome: a ``tool_started`` with no outcome on the chain
    was interrupted, and an interrupted call is not evidence of anything.
    """
    rounds: dict[int, list[Action]] = {}
    for event in events:
        etype = event.get("type")
        if etype not in ("tool_succeeded", "tool_failed"):
            continue
        detail = (event.get("payload") or {}).get("detail") or {}
        if not isinstance(detail, dict):
            continue
        round_no = int(detail.get("round") or 0)
        failed = etype == "tool_failed"
        rounds.setdefault(round_no, []).append(Action(
            round=round_no,
            tool=str(detail.get("tool") or ""),
            arguments=dict(detail.get("arguments") or {}),
            result_hash="" if failed else str(detail.get("result_hash") or ""),
            result={} if failed else dict(detail.get("result") or {}),
            error_code=str(detail.get("code") or "") if failed else "",
        ))
    return rounds


def idle_reason(previous: Sequence[Action], current: Sequence[Action]) -> str | None:
    """Why ``current`` added nothing, or ``None`` when it may have.

    The proof is deliberately one-sided: an empty or incomplete record is
    never treated as a repeat.
    """
    if not current or not previous:
        return None
    if any(not action.identity for action in (*previous, *current)):
        return None
    if all(action.tool in WAIT_TOOLS for action in current):
        return None
    earlier = Counter(action.key for action in previous)
    failed_earlier = {action.key for action in previous if action.error_code}
    if all(action.error_code and action.key in failed_earlier for action in current):
        return "repeated_failure"
    if all(earlier[key] for key in (action.key for action in current)):
        return "repeated_actions"
    return None


class ProgressTracker:
    """The running streak of idle rounds for one run.

    The loop holds one tracker per ``run()``. It is rebuilt from memory after
    a restart or an approval wait, so a resumed run judges the same rounds a
    fresh one would.
    """

    def __init__(self, *, notice_at: int = IDLE_NOTICE_AT,
                 stop_at: int = IDLE_STOP_AT) -> None:
        self.notice_at = int(notice_at)
        self.stop_at = int(stop_at)
        self.streak = 0
        self.reason = ""
        self.longest = 0
        self.idle_rounds: list[int] = []

    def observe(self, round_no: int, previous: Sequence[Action],
                current: Sequence[Action]) -> dict[str, Any]:
        """Classify ``current`` (the round that just finished) and return the verdict."""
        reason = idle_reason(previous, current)
        if reason is None:
            self.streak = 0
            self.reason = ""
            return {
                "round": round_no, "label": "neutral", "reason": "", "streak": 0,
                "notice": False, "stop": False, "reads_only": False, "tools": [],
            }
        self.streak += 1
        self.reason = reason
        self.longest = max(self.longest, self.streak)
        self.idle_rounds.append(round_no)
        return {
            "round": round_no, "label": "idle", "reason": reason,
            "streak": self.streak,
            "notice": self.streak >= self.notice_at,
            "stop": self.streak >= self.stop_at,
            # True when the round repeated the previous one whole, not just
            # part of it: the shape the original read-only notice described.
            "exact": Counter(action.key for action in current)
            == Counter(action.key for action in previous),
            "reads_only": all(
                action.tool in PARALLEL_READ_TOOLS for action in (*previous, *current)
            ),
            "tools": [action.tool for action in current][:8],
        }


def _elapsed_ms(events: Sequence[dict[str, Any]]) -> int:
    stamps = []
    for event in events:
        raw = str(event.get("at") or "")
        try:
            stamps.append(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        except ValueError:
            continue
    if len(stamps) < 2:
        return 0
    return max(0, int((max(stamps) - min(stamps)).total_seconds() * 1000))


def efficiency_report(events: Iterable[dict[str, Any]], *, ledger: dict[str, Any] | None = None,
                      status: str | None = None, failure_code: str = "") -> dict[str, Any]:
    """Project one run's efficiency from its event chain; nothing is stored.

    ``rounds`` counts rounds that reached a tool call, ``model_rounds`` the
    rounds that asked the model. Idle verdicts come from the same classifier
    the loop acts on, so this is what the loop saw.
    """
    chain = list(events)
    rounds = actions_by_round(chain)
    tracker = ProgressTracker()
    idle: list[dict[str, Any]] = []
    last_round = max(rounds) if rounds else 0
    for round_no in range(1, last_round + 1):
        verdict = tracker.observe(
            round_no, rounds.get(round_no - 1, []), rounds.get(round_no, []),
        )
        if verdict["label"] == "idle":
            idle.append({
                "round": round_no, "reason": verdict["reason"],
                "streak": verdict["streak"], "tools": verdict["tools"],
            })
    actions = [action for round_no in sorted(rounds) for action in rounds[round_no]]
    if not failure_code:
        # The failure code is a fact of the chain, not of the caller's memory.
        failure_code = next((
            str(((event.get("payload") or {}).get("detail") or {}).get("code") or "")
            for event in reversed(chain) if event.get("type") == "task_failed"
        ), "")
    model_rounds = {
        int(((event.get("payload") or {}).get("detail") or {}).get("round") or 0)
        for event in chain if event.get("type") == "model_started"
    } - {0}
    failed = sum(1 for action in actions if action.error_code)
    report: dict[str, Any] = {
        "status": "ok",
        "rounds": last_round,
        "model_rounds": len(model_rounds),
        "actions": len(actions),
        "failed_actions": failed,
        "idle_rounds": len(idle),
        "idle_ratio_bp": int(round(10_000 * len(idle) / last_round)) if last_round else 0,
        "longest_idle_streak": tracker.longest,
        "idle": idle,
        "elapsed_ms": _elapsed_ms(chain),
        "run_status": status,
        "failure_code": failure_code,
    }
    if ledger:
        report["ledger"] = {
            "calls_used": int(ledger.get("calls_used") or 0),
            "reads_used": int(ledger.get("reads_used") or 0),
            "tokens_used": int(ledger.get("tokens_used") or 0),
            "cost_used_microusd": int(ledger.get("cost_used") or 0),
            # False means the ledger's cost is still a sum of reservations:
            # the provider reported tokens but no cost figure to settle with.
            "cost_settled": bool(ledger.get("cost_settled")),
        }
    return report


def _read_chain(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any] | None, int]:
    uri = f"file:{path}?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=2.0)
    try:
        tasks = connection.execute(
            "select task_id, count(*) from event group by task_id",
        ).fetchall()
        if not tasks:
            return [], None, 0
        task_id = max(tasks, key=lambda row: int(row[1]))[0]
        rows = connection.execute(
            "select sequence, type, payload, at from event where task_id = ? order by sequence",
            (task_id,),
        ).fetchall()
        events = []
        for sequence, etype, payload, at in rows:
            try:
                body = json.loads(payload) if payload else {}
            except ValueError:
                body = {}
            events.append({"sequence": sequence, "type": etype, "payload": body, "at": at})
        ledger = connection.execute(
            "select calls_used, reads_used, cost_used, tokens_used from budget where scope = ?",
            (f"task:{task_id}",),
        ).fetchone()
        settles = connection.execute(
            "select meta from budget_event where kind = 'settle_call'",
        ).fetchall()
    finally:
        connection.close()
    if ledger is None:
        return events, None, len(tasks)
    known_cost = False
    for (meta,) in settles:
        try:
            known_cost = known_cost or json.loads(meta or "{}").get("known_cost_microusd") is not None
        except ValueError:
            continue
    return events, {
        "calls_used": ledger[0], "reads_used": ledger[1],
        "cost_used": ledger[2], "tokens_used": ledger[3],
        "cost_settled": known_cost,
    }, len(tasks)


def run_efficiency(sqlite_path: str | Path, *, status: str | None = None,
                   failure_code: str = "") -> dict[str, Any]:
    """Efficiency of one run, read from its task store without writing to it.

    A store that cannot be read is reported as unavailable with the reason,
    never as an empty report that would look like a clean run.
    """
    path = Path(sqlite_path)
    if not path.is_file():
        return {"status": "unavailable", "reason": "this run has no task store"}
    try:
        events, ledger, tasks = _read_chain(path)
    except sqlite3.Error as error:
        return {"status": "unavailable", "reason": f"{type(error).__name__}: {error}"[:200]}
    if not events:
        return {"status": "unavailable", "reason": "the task store has no events"}
    report = efficiency_report(events, ledger=ledger, status=status, failure_code=failure_code)
    if tasks > 1:
        report["tasks_in_store"] = tasks
    return report
