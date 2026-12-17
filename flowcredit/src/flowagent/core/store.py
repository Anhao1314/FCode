"""Durable task storage: SQLite, write serialisation and an append-only hash chain.

Why SQLite instead of the Node prototype's directory-per-task layout? Because
Phase 1 must run from a fresh clone with nothing installed, and ``sqlite3`` is
in the standard library. The *semantics* are ported unchanged:

* one row per task holds the current body plus its hash,
* one row per event forms a hash chain whose first entry has ``prev_hash=None``,
* every write is a compare-and-swap on ``sequence``, so a stale writer loses,
* reading re-verifies the whole chain and refuses to return a body whose hash
  does not match the head of that chain.

The last point is the part that matters for an interview: tampering with a row
is not detected by trusting a flag, it is detected by recomputing.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping

from .contracts import (
    MODEL_TRANSITIONS,
    TASK_STATES,
    TASK_TRANSITIONS,
    AgentError,
    Task,
)
from .hashing import canonical_json, digest

__all__ = ["TaskStore", "utc_now"]

#: Host persistence guard: no single event payload may approach the scale that
#: previously caused multi-megabyte SQLite WAL writes/SIGBUS. Tool handlers
#: are bounded at the source; this fail-closed ceiling is the final backstop.
MAX_EVENT_PAYLOAD_CHARS = 1_000_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS task (
    id          TEXT PRIMARY KEY,
    version     TEXT NOT NULL,
    status      TEXT NOT NULL,
    sequence    INTEGER NOT NULL,
    body        TEXT NOT NULL,
    body_hash   TEXT NOT NULL,
    head_hash   TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event (
    task_id   TEXT NOT NULL,
    sequence  INTEGER NOT NULL,
    type      TEXT NOT NULL,
    payload   TEXT NOT NULL,
    prev_hash TEXT,
    hash      TEXT NOT NULL,
    at        TEXT NOT NULL,
    PRIMARY KEY (task_id, sequence)
);

CREATE TABLE IF NOT EXISTS budget (
    scope       TEXT PRIMARY KEY,
    calls_used  INTEGER NOT NULL DEFAULT 0,
    reads_used  INTEGER NOT NULL DEFAULT 0,
    cost_used   INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS budget_event (
    scope               TEXT NOT NULL,
    seq                 INTEGER NOT NULL,
    op_id               TEXT NOT NULL UNIQUE,
    kind                TEXT NOT NULL,
    deltas              TEXT NOT NULL,
    model_call_id       TEXT NOT NULL DEFAULT '',
    tool_call_id        TEXT NOT NULL DEFAULT '',
    provider_request_id TEXT NOT NULL DEFAULT '',
    source              TEXT NOT NULL DEFAULT '',
    meta                TEXT NOT NULL DEFAULT '{}',
    prev_hash           TEXT,
    hash                TEXT NOT NULL,
    at                  TEXT NOT NULL,
    PRIMARY KEY (scope, seq)
);

CREATE TABLE IF NOT EXISTS budget_baseline (
    scope    TEXT PRIMARY KEY,
    seq      INTEGER NOT NULL,
    counters TEXT NOT NULL,
    complete INTEGER NOT NULL,
    at       TEXT NOT NULL
);
"""


def utc_now() -> str:
    """Return an ISO-8601 UTC timestamp with millisecond precision."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class TaskStore:
    """Durable, hash-chained task storage.

    The connection is shared and guarded by a re-entrant lock; writers are
    additionally serialised by SQLite's ``BEGIN IMMEDIATE`` so two processes
    cannot interleave a read-modify-write on the same task.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._sequence_undo: list[tuple[Task, int]] = []
        self._depth = 0
        self._conn = sqlite3.connect(
            str(self.path),
            isolation_level=None,  # explicit transactions only
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)

    # ------------------------------------------------------------------ locking

    @contextmanager
    def read_snapshot(self) -> Iterator[None]:
        """Pin one WAL snapshot. Nested readers borrow the caller's transaction.

        Acquire the connection lock *before* looking at transaction state.
        A different thread must never borrow a pending write on this connection.
        """
        with self._lock:
            if self._conn.in_transaction:
                yield
                return
            self._conn.execute("BEGIN")
            try:
                yield
            finally:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Serialize writers. A caught nested failure rolls back its own batch."""
        with self._lock:
            nested = self._depth > 0
            if not nested and self._conn.in_transaction:
                raise AgentError("READ_ONLY_SNAPSHOT", "finish the read and reload under a write transaction")
            mark = len(self._sequence_undo)
            self._conn.execute("SAVEPOINT nested_write" if nested else "BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
                self._conn.execute("RELEASE nested_write" if nested else "COMMIT")
            except BaseException:
                # The store owns the CAS token, including on the caller's object.
                while len(self._sequence_undo) > mark:
                    task, sequence = self._sequence_undo.pop()
                    task.sequence = sequence
                if self._conn.in_transaction:
                    if nested:
                        self._conn.execute("ROLLBACK TO nested_write")
                        self._conn.execute("RELEASE nested_write")
                    else:
                        self._conn.execute("ROLLBACK")
                raise
            finally:
                self._depth -= 1
                if not nested:
                    self._sequence_undo.clear()

    def _fetch_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def _fetch_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ------------------------------------------------------------------- writes

    def create(self, task: Task) -> Task:
        """Insert a brand-new task and its genesis event."""
        if task.sequence != 0:
            raise AgentError("SEQUENCE_CONFLICT", "a new task must start at sequence 0")
        if task.status != "created":
            raise AgentError("ILLEGAL_STATE_TRANSITION", "a new task must start in 'created'")
        at = utc_now()
        with self.transaction():
            if self._conn.execute("SELECT 1 FROM task WHERE id=?", (task.id,)).fetchone():
                raise AgentError("SEQUENCE_CONFLICT", f"task {task.id} already exists")
            committed = self._write(task, expected_sequence=0, event_type="task_created", detail={}, at=at)
        return committed

    def save(self, task: Task, expected_sequence: int, event_type: str, detail: dict[str, Any] | None = None) -> Task:
        """Compare-and-swap *task* against the stored sequence and append an event.

        ``expected_sequence`` is the only concurrency token. The task body's own
        ``sequence`` field is set by the store, so a caller cannot smuggle in a
        number that disagrees with the event it is about to write.
        """
        at = utc_now()
        with self.transaction():
            committed = self._write(
                task,
                expected_sequence=expected_sequence,
                event_type=event_type,
                detail=detail or {},
                at=at,
            )
        return committed

    def save_many(
        self,
        task: Task,
        events: list[tuple[str, dict[str, Any]]],
    ) -> Task:
        """Append several events in one transaction; all or none.

        Used when a tool result and its governance fact must not be separated
        (a budget adjustment without its audit event, or vice versa). Sequence
        CAS and state-machine validation still run for every event.
        """
        if not events:
            raise AgentError("EVENT_BATCH_EMPTY", "save_many needs at least one event")
        at = utc_now()
        with self.transaction():
            committed = task
            for event_type, detail in events:
                committed = self._write(
                    committed,
                    expected_sequence=committed.sequence,
                    event_type=event_type,
                    detail=detail or {},
                    at=at,
                )
        return committed

    def _write(
        self,
        task: Task,
        *,
        expected_sequence: int,
        event_type: str,
        detail: dict[str, Any],
        at: str,
    ) -> Task:
        row = self._conn.execute(
            "SELECT sequence, body, head_hash FROM task WHERE id=?", (task.id,)
        ).fetchone()

        # The store owns the sequence, not the caller. Setting it here means a
        # body can never be written with a sequence that disagrees with its event.
        next_sequence = expected_sequence + 1

        if row is None:
            if expected_sequence != 0:
                raise AgentError("TASK_NOT_FOUND", f"task {task.id} does not exist")
            prev_hash: str | None = None
            previous_body: dict[str, Any] | None = None
        else:
            if row["sequence"] != expected_sequence:
                raise AgentError(
                    "SEQUENCE_CONFLICT",
                    f"task {task.id} is at sequence {row['sequence']}, writer expected {expected_sequence}",
                )
            prev_hash = row["head_hash"]
            previous_body = Task.from_dict(json.loads(row["body"])).to_dict()

        body = task.to_dict()
        body["sequence"] = next_sequence
        if previous_body is not None:
            self._assert_legal_change(previous_body, body, task.id)

        body_text = canonical_json(body)
        body_hash = digest(body)
        payload = {"body_hash": body_hash, "detail": detail}
        payload_text = canonical_json(payload)
        if len(payload_text) > MAX_EVENT_PAYLOAD_CHARS:
            raise AgentError(
                "EVENT_PAYLOAD_TOO_LARGE",
                f"event payload for {event_type!r} is {len(payload_text)} chars, "
                f"over the {MAX_EVENT_PAYLOAD_CHARS}-char persistence guard",
                details={
                    "event": event_type,
                    "chars": len(payload_text),
                    "max_chars": MAX_EVENT_PAYLOAD_CHARS,
                },
            )
        event = {
            "sequence": expected_sequence + 1,
            "type": event_type,
            "payload": payload,
            "prev_hash": prev_hash,
            "at": at,
        }
        event_hash = digest(event)

        self._conn.execute(
            "INSERT INTO event (task_id, sequence, type, payload, prev_hash, hash, at)"
            " VALUES (?,?,?,?,?,?,?)",
            (
                task.id,
                event["sequence"],
                event_type,
                payload_text,
                prev_hash,
                event_hash,
                at,
            ),
        )
        self._conn.execute(
            "INSERT INTO task (id, version, status, sequence, body, body_hash, head_hash, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(id) DO UPDATE SET"
            "   version=excluded.version, status=excluded.status, sequence=excluded.sequence,"
            "   body=excluded.body, body_hash=excluded.body_hash, head_hash=excluded.head_hash,"
            "   updated_at=excluded.updated_at",
            (task.id, task.version, task.status, next_sequence, body_text, body_hash, event_hash, at),
        )
        self._sequence_undo.append((task, task.sequence))
        task.sequence = next_sequence
        return task

    @staticmethod
    def _assert_legal_change(previous: dict[str, Any], current: dict[str, Any], task_id: str) -> None:
        """Reject a body change that the state machine never allowed."""
        if current["sequence"] != previous["sequence"] + 1:
            raise AgentError("SEQUENCE_CONFLICT", "sequence must advance by exactly one")
        if current["status"] not in TASK_TRANSITIONS.get(previous["status"], ()):
            raise AgentError(
                "ILLEGAL_STATE_TRANSITION",
                f"{previous['status']} -> {current['status']} is not allowed for {task_id}",
            )
        if current["model"]["status"] not in MODEL_TRANSITIONS.get(previous["model"]["status"], ()):
            raise AgentError(
                "ILLEGAL_MODEL_TRANSITION",
                f"{previous['model']['status']} -> {current['model']['status']} is not allowed",
            )
        for field in ("id", "version", "principal", "objective", "binding", "allowed_tools", "model_grant"):
            if canonical_json(current[field]) != canonical_json(previous[field]):
                raise AgentError("IMMUTABLE_FIELD_CHANGED", f"{field} cannot change after creation")
        if previous["plan"] is not None and canonical_json(current["plan"]) != canonical_json(previous["plan"]):
            raise AgentError("IMMUTABLE_FIELD_CHANGED", "a validated plan cannot be rewritten")
        for before in previous["steps"]:
            after = next((s for s in current["steps"] if s["id"] == before["id"]), None)
            if after is None:
                raise AgentError("IMMUTABLE_FIELD_CHANGED", f"step {before['id']} disappeared")
            if before["status"] == "succeeded" and canonical_json(after) != canonical_json(before):
                raise AgentError("IMMUTABLE_FIELD_CHANGED", f"a succeeded step cannot be rewritten")

    # -------------------------------------------------------------------- reads

    def ids(self, prefix: str = "") -> list[str]:
        """Every task id, optionally narrowed by a literal prefix.

        A read-only listing for recovery: a process that restarts must be able
        to ask "which records exist?" without knowing any of them in advance.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM task WHERE id LIKE ? ORDER BY rowid",
                (prefix + "%",),
            ).fetchall()
        return [str(row["id"]) for row in rows]

    def load(self, task_id: str) -> Task:
        """Load a task after re-verifying its whole event chain."""
        return self.load_with_events(task_id)[0]

    def load_with_events(self, task_id: str) -> tuple[Task, list[dict[str, Any]]]:
        """Return a detached body and the exact history checked for that body."""
        with self.read_snapshot():
            events = self.events(task_id)
            head = self._fetch_one(
                "SELECT head_hash, sequence, body, body_hash, status, version FROM task WHERE id=?",
                (task_id,),
            )
        if head is None:
            raise AgentError("TASK_NOT_FOUND", f"task {task_id} does not exist")
        # Hash detached rows outside the connection lock whenever we own the read.
        self._verify_events(task_id, events, head)
        body = json.loads(head["body"])
        if (digest(body) != head["body_hash"]
                or events[-1]["payload"].get("body_hash") != head["body_hash"]
                or body.get("id") != task_id
                or any(body.get(key) != head[key] for key in ("sequence", "status", "version"))):
            raise AgentError("TASK_TAMPERED", f"body disagrees with chain head for {task_id}")
        return Task.from_dict(body), events

    def events(self, task_id: str) -> list[dict[str, Any]]:
        """Return the raw event chain in sequence order."""
        rows = self._fetch_all(
            "SELECT sequence, type, payload, prev_hash, hash, at FROM event"
            " WHERE task_id=? ORDER BY sequence ASC",
            (task_id,),
        )
        return [
            {
                "sequence": row["sequence"],
                "type": row["type"],
                "payload": json.loads(row["payload"]),
                "prev_hash": row["prev_hash"],
                "hash": row["hash"],
                "at": row["at"],
            }
            for row in rows
        ]

    def verify_chain(self, task_id: str) -> None:
        """Recompute every event hash and check linkage plus the task head."""
        self.load_with_events(task_id)

    @staticmethod
    def _verify_events(task_id: str, rows: list[dict[str, Any]], head: sqlite3.Row) -> None:
        if not rows:
            raise AgentError("TASK_TAMPERED", f"task {task_id} has no events")

        previous_hash: str | None = None
        for index, row in enumerate(rows, start=1):
            if row["sequence"] != index:
                raise AgentError("CHAIN_GAP", f"event {index} is missing for {task_id}")
            if row["prev_hash"] != previous_hash:
                raise AgentError("CHAIN_BROKEN", f"event {index} does not link to its predecessor")
            expected = digest(
                {
                    "sequence": row["sequence"],
                    "type": row["type"],
                    "payload": row["payload"],
                    "prev_hash": row["prev_hash"],
                    "at": row["at"],
                }
            )
            if expected != row["hash"]:
                raise AgentError("CHAIN_TAMPERED", f"event {index} hash mismatch for {task_id}")
            previous_hash = row["hash"]

        if head["head_hash"] != previous_hash:
            raise AgentError("CHAIN_TAMPERED", f"head hash does not match the last event of {task_id}")
        if head["sequence"] != len(rows):
            raise AgentError("CHAIN_ROLLBACK", f"task sequence {head['sequence']} != {len(rows)} events")

    # ------------------------------------------------------------------- budget

    def budget_row(self, scope: str) -> dict[str, int]:
        """An unused scope reads as zero without taking a write lock."""
        row = self._fetch_one("SELECT * FROM budget WHERE scope=?", (scope,))
        if row is None:
            return dict.fromkeys(self.BUDGET_COUNTER_FIELDS.values(), 0)
        return {
            "calls_used": row["calls_used"],
            "reads_used": row["reads_used"],
            "cost_used": row["cost_used"],
            "tokens_used": row["tokens_used"],
        }

    def budget_add(self, scope: str, *, calls: int = 0, reads: int = 0, cost: int = 0, tokens: int = 0) -> None:
        """Atomically add to the counters for *scope*."""
        with self.transaction():
            self._conn.execute("INSERT OR IGNORE INTO budget (scope) VALUES (?)", (scope,))
            self._conn.execute(
                "UPDATE budget SET calls_used=calls_used+?, reads_used=reads_used+?,"
                " cost_used=cost_used+?, tokens_used=tokens_used+? WHERE scope=?",
                (calls, reads, cost, tokens, scope),
            )

    # ---------------------------------------------------------- resource ledger

    #: The four counters a budget row carries, in ledger order.
    BUDGET_DIMENSIONS = ("calls", "reads", "cost", "tokens")
    #: Ledger dimension → counter column.
    BUDGET_COUNTER_FIELDS = {
        "calls": "calls_used", "reads": "reads_used",
        "cost": "cost_used", "tokens": "tokens_used",
    }

    def budget_baseline_ensure(self, scope: str) -> dict[str, Any]:
        """Create the replay baseline once, inside the caller's transaction.

        Taken *before* the first counter change, so ``baseline + events``
        always equals the counter row. ``complete`` is false when the scope
        already had usage: the history before this baseline is unprovable.
        """
        with self.transaction():
            row = self._conn.execute(
                "SELECT scope, seq, counters, complete, at FROM budget_baseline WHERE scope=?",
                (scope,),
            ).fetchone()
            if row is not None:
                return {
                    "scope": row["scope"], "seq": int(row["seq"]),
                    "counters": json.loads(row["counters"]),
                    "complete": bool(row["complete"]), "at": row["at"],
                }
            row_counters = self.budget_row(scope)
            counters = {
                dimension: int(row_counters[self.BUDGET_COUNTER_FIELDS[dimension]])
                for dimension in self.BUDGET_DIMENSIONS
            }
            complete = all(int(counters[dimension]) == 0 for dimension in self.BUDGET_DIMENSIONS)
            at = utc_now()
            self._conn.execute(
                "INSERT INTO budget_baseline (scope, seq, counters, complete, at)"
                " VALUES (?,?,?,?,?)",
                (scope, 0, canonical_json(counters), 1 if complete else 0, at),
            )
            return {"scope": scope, "seq": 0, "counters": counters,
                    "complete": complete, "at": at}

    def budget_baseline(self, scope: str) -> dict[str, Any] | None:
        row = self._fetch_one(
            "SELECT scope, seq, counters, complete, at FROM budget_baseline WHERE scope=?",
            (scope,),
        )
        if row is None:
            return None
        return {"scope": row["scope"], "seq": int(row["seq"]),
                "counters": json.loads(row["counters"]),
                "complete": bool(row["complete"]), "at": row["at"]}

    @staticmethod
    def _budget_deltas(deltas: Mapping[str, Any] | None) -> dict[str, int]:
        clean = {dimension: 0 for dimension in TaskStore.BUDGET_DIMENSIONS}
        for key, raw in dict(deltas or {}).items():
            if key not in clean:
                raise AgentError("BUDGET_EVENT_INVALID", f"unknown dimension {key!r}")
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise AgentError("BUDGET_EVENT_INVALID", f"{key} delta must be an integer")
            clean[key] = int(raw)
        return clean

    def budget_event_append(
        self,
        scope: str,
        *,
        op_id: str,
        kind: str,
        deltas: Mapping[str, Any] | None = None,
        model_call_id: str = "",
        tool_call_id: str = "",
        provider_request_id: str = "",
        source: str = "",
        meta: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append one ledger row; idempotent on ``op_id``.

        Runs inside the caller's transaction when there is one, so a counter
        change and its evidence commit or roll back together. A repeated
        ``op_id`` with an identical payload returns the stored row; a different
        payload is refused instead of overwriting history.
        """
        clean = self._budget_deltas(deltas)
        clean_meta = dict(meta or {})
        scope = str(scope or "")
        operation = str(op_id or "")
        if not scope or not operation:
            raise AgentError("BUDGET_EVENT_INVALID", "scope and op_id are required")
        with self.transaction():
            existing = self._conn.execute(
                "SELECT * FROM budget_event WHERE op_id=?", (operation,),
            ).fetchone()
            if existing is not None:
                same = (
                    existing["scope"] == scope
                    and existing["kind"] == str(kind)
                    and json.loads(existing["deltas"]) == clean
                    and existing["model_call_id"] == str(model_call_id or "")
                    and existing["tool_call_id"] == str(tool_call_id or "")
                    and existing["provider_request_id"] == str(provider_request_id or "")
                    and existing["source"] == str(source or "")
                    and json.loads(existing["meta"]) == clean_meta
                )
                if same:
                    return {
                        "scope": existing["scope"], "seq": int(existing["seq"]),
                        "op_id": existing["op_id"], "kind": existing["kind"],
                        "deltas": json.loads(existing["deltas"]),
                        "hash": existing["hash"], "at": existing["at"],
                        "duplicate": True,
                    }
                raise AgentError(
                    "BUDGET_EVENT_CONFLICT",
                    f"op_id {operation!r} was already recorded with different content",
                )
            self.budget_baseline_ensure(scope)
            head = self._conn.execute(
                "SELECT seq, hash FROM budget_event WHERE scope=? ORDER BY seq DESC LIMIT 1",
                (scope,),
            ).fetchone()
            seq = (int(head["seq"]) if head is not None else 0) + 1
            at = utc_now()
            payload = {
                "version": 1,
                "scope": scope,
                "seq": seq,
                "op_id": operation,
                "kind": str(kind),
                "deltas": clean,
                "model_call_id": str(model_call_id or ""),
                "tool_call_id": str(tool_call_id or ""),
                "provider_request_id": str(provider_request_id or ""),
                "source": str(source or ""),
                "meta": clean_meta,
                "prev_hash": (head["hash"] if head is not None else None),
                "at": at,
            }
            event_hash = digest(payload)
            self._conn.execute(
                "INSERT INTO budget_event (scope, seq, op_id, kind, deltas, model_call_id,"
                " tool_call_id, provider_request_id, source, meta, prev_hash, hash, at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scope, seq, operation, str(kind), canonical_json(clean),
                 str(model_call_id or ""), str(tool_call_id or ""),
                 str(provider_request_id or ""), str(source or ""),
                 canonical_json(clean_meta), payload["prev_hash"], event_hash, at),
            )
            return {"scope": scope, "seq": seq, "op_id": operation, "kind": str(kind),
                    "deltas": clean, "hash": event_hash, "at": at, "duplicate": False}

    def budget_event_get(self, scope: str, op_id: str) -> dict[str, Any] | None:
        """One ledger row by operation id (idempotency lookup)."""
        row = self._fetch_one(
            "SELECT * FROM budget_event WHERE op_id=?", (str(op_id or ""),),
        )
        if row is None:
            return None
        if row["scope"] != scope:
            return None
        return {
            "scope": row["scope"], "seq": int(row["seq"]), "op_id": row["op_id"],
            "kind": row["kind"], "deltas": json.loads(row["deltas"]),
            "model_call_id": row["model_call_id"],
            "tool_call_id": row["tool_call_id"],
            "provider_request_id": row["provider_request_id"],
            "source": row["source"], "meta": json.loads(row["meta"]),
            "prev_hash": row["prev_hash"], "hash": row["hash"], "at": row["at"],
        }

    def budget_events(self, scope: str) -> list[dict[str, Any]]:
        rows = self._fetch_all(
            "SELECT * FROM budget_event WHERE scope=? ORDER BY seq ASC", (scope,),
        )
        return [
            {
                "scope": row["scope"], "seq": int(row["seq"]), "op_id": row["op_id"],
                "kind": row["kind"], "deltas": json.loads(row["deltas"]),
                "model_call_id": row["model_call_id"],
                "tool_call_id": row["tool_call_id"],
                "provider_request_id": row["provider_request_id"],
                "source": row["source"], "meta": json.loads(row["meta"]),
                "prev_hash": row["prev_hash"], "hash": row["hash"], "at": row["at"],
            }
            for row in rows
        ]

    def verify_budget_ledger(self, scope: str) -> int:
        """Recompute the scope's ledger chain; a tampered row is refused."""
        return len(self.verified_budget_events(scope))

    def verified_budget_events(self, scope: str) -> list[dict[str, Any]]:
        """Verify and return exactly the rows used for replay."""
        previous: str | None = None
        expected_seq = 1
        events = self.budget_events(scope)
        for event in events:
            if event["seq"] != expected_seq:
                raise AgentError(
                    "BUDGET_LEDGER_TAMPERED",
                    f"scope {scope!r}: sequence gap at {event['seq']}",
                )
            if event["prev_hash"] != previous:
                raise AgentError(
                    "BUDGET_LEDGER_TAMPERED",
                    f"scope {scope!r}: prev_hash mismatch at seq {event['seq']}",
                )
            payload = {
                "version": 1, "scope": event["scope"], "seq": event["seq"],
                "op_id": event["op_id"], "kind": event["kind"],
                "deltas": event["deltas"],
                "model_call_id": event["model_call_id"],
                "tool_call_id": event["tool_call_id"],
                "provider_request_id": event["provider_request_id"],
                "source": event["source"], "meta": event["meta"],
                "prev_hash": event["prev_hash"], "at": event["at"],
            }
            if digest(payload) != event["hash"]:
                raise AgentError(
                    "BUDGET_LEDGER_TAMPERED",
                    f"scope {scope!r}: hash mismatch at seq {event['seq']}",
                )
            previous = event["hash"]
            expected_seq += 1
        return events

    def close(self) -> None:
        with self._lock:
            self._conn.close()
