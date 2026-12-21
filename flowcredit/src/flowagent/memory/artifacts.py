"""Artifact memory: the general agent's cross-task fact layer.

Case memory answers "what did we do"; this answers "what exists and who
produced it". For the general domain a **fact is an artifact**: a file with a
path, a content hash, the signed run that produced it and the round. That is
harder than a model-extracted semantic note — it can be re-verified against
the workspace at any time — and it needs no extraction model at all.

Design mirrors the case book: a deterministic projection of signed traces,
one SQLite file, rebuildable, no third-party dependency, forgetting only
lowers rank (an archived run's artifacts stay queryable, labelled archived).
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..delivery_facts import artifact_id_for, chain_head, write_facts

__all__ = ["ArtifactRecord", "ArtifactBook", "project_artifacts", "default_artifact_db_path"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    round INTEGER NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    produced_by TEXT NOT NULL,
    chain_head TEXT NOT NULL,
    created_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    event_sequence INTEGER,
    action_index INTEGER NOT NULL DEFAULT 0,
    result_index INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_artifacts_path ON artifacts(path);
CREATE INDEX IF NOT EXISTS idx_artifacts_run ON artifacts(run_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_sha ON artifacts(sha256);
"""

#: Additive columns that older books acquire on open; rows are never deleted.
_COLUMN_UPGRADES = (
    ("event_sequence", "INTEGER"),
    ("action_index", "INTEGER NOT NULL DEFAULT 0"),
    ("result_index", "INTEGER NOT NULL DEFAULT 0"),
    ("source", "TEXT NOT NULL DEFAULT ''"),
)

#: Tools whose success records mean "this file now exists with this hash".
PRODUCING_TOOLS = ("write_file", "edit_file")

#: Newest first: timestamp orders runs, ingestion order breaks equal/missing
#: timestamps without comparing round numbers across runs, and numeric
#: sequence/action/result fields order operations inside one run.
_ORDER_BY = """
ORDER BY created_at DESC,
         (SELECT MAX(newer.rowid) FROM artifacts AS newer
           WHERE newer.run_id = artifacts.run_id) DESC,
         CASE WHEN event_sequence IS NOT NULL THEN event_sequence ELSE -1 END DESC,
         round DESC,
         action_index DESC,
         result_index DESC,
         rowid DESC
"""


def default_artifact_db_path() -> Path:
    override = os.environ.get("FCODE_ARTIFACT_DB")
    if override:
        return Path(override)
    import sys

    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "FixAccept"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "fcode"
    base.mkdir(parents=True, exist_ok=True)
    return base / "artifacts.sqlite"


@dataclass(frozen=True)
class ArtifactRecord:
    artifact_id: str
    run_id: str
    round: int
    path: str
    sha256: str
    bytes: int
    produced_by: str
    chain_head: str
    created_at: str
    archived: bool = False
    event_sequence: int | None = None
    action_index: int = 0
    result_index: int = 0
    source: str = ""


def project_artifacts(trace: dict[str, Any], *, run_id: str) -> list[ArtifactRecord]:
    """Derive every artifact operation version from a trace (pure).

    The store keeps every operation row — same-path rewrites and repeated
    content under different operations are distinct versions. Latest-file
    queries select the newest row without discarding history.
    """
    task = trace.get("task") if isinstance(trace.get("task"), dict) else {}
    head = chain_head(trace)
    created_at = str(task.get("created_at") or "")

    rows: list[ArtifactRecord] = []
    for fact in write_facts(trace):
        sha = str(fact.get("sha256") or "")
        path = str(fact.get("path") or "")
        if not sha or not path:
            continue
        rows.append(ArtifactRecord(
            artifact_id=artifact_id_for(run_id, fact),
            run_id=run_id,
            round=int(fact.get("round") or 0),
            path=path,
            sha256=sha,
            bytes=int(fact.get("bytes") or 0),
            produced_by=str(fact.get("tool") or ""),
            chain_head=head,
            created_at=created_at,
            event_sequence=fact.get("eventSequence"),
            action_index=int(fact.get("actionIndex") or 0),
            result_index=int(fact.get("resultIndex") or 0),
            source=str(fact.get("source") or ""),
        ))
    return rows


class ArtifactBook:
    """SQLite store for artifact records; rebuildable from traces.

    One short-lived connection per operation, exactly like the case and fact
    books: the console ingests from a run's worker thread while the HTTP
    threads read, and a connection created in ``__init__`` belongs to whichever
    thread built it (sqlite refuses it elsewhere — that is not a theoretical
    concern: it turned a finished run into a stuck one).
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            self._upgrade_columns(conn)
            conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _upgrade_columns(conn: sqlite3.Connection) -> None:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(artifacts)")}
        for name, declaration in _COLUMN_UPGRADES:
            if name not in columns:
                conn.execute(f"ALTER TABLE artifacts ADD COLUMN {name} {declaration}")

    # ---------------------------------------------------------------- writing

    def record(self, artifacts: list[ArtifactRecord]) -> int:
        with self._connect() as conn:
            for artifact in artifacts:
                existing = conn.execute(
                    "SELECT archived FROM artifacts WHERE artifact_id = ?",
                    (artifact.artifact_id,),
                ).fetchone()
                legacy = None
                legacy_id = f"{artifact.run_id}:{artifact.round}"
                if existing is None and legacy_id != artifact.artifact_id:
                    legacy = conn.execute(
                        "SELECT artifact_id, archived FROM artifacts"
                        " WHERE artifact_id = ? AND run_id = ? AND round = ?"
                        " AND path = ? AND sha256 = ? AND produced_by = ?",
                        (
                            legacy_id, artifact.run_id, artifact.round,
                            artifact.path, artifact.sha256, artifact.produced_by,
                        ),
                    ).fetchone()
                run_archived = conn.execute(
                    "SELECT 1 FROM artifacts WHERE run_id = ? AND archived = 1 LIMIT 1",
                    (artifact.run_id,),
                ).fetchone()
                archived = 1 if (
                    artifact.archived
                    or (existing is not None and existing["archived"])
                    or (legacy is not None and legacy["archived"])
                    or run_archived is not None
                ) else 0
                if legacy is not None:
                    # Upgrade the old run:round key in place as the canonical
                    # operation key; keeping both would double the same write.
                    conn.execute(
                        "DELETE FROM artifacts WHERE artifact_id = ?",
                        (legacy["artifact_id"],),
                    )
                conn.execute(
                    "INSERT INTO artifacts"
                    " (artifact_id, run_id, round, path, sha256, bytes, produced_by,"
                    "  chain_head, created_at, archived, event_sequence, action_index,"
                    "  result_index, source)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                    " ON CONFLICT(artifact_id) DO UPDATE SET"
                    "  run_id = excluded.run_id,"
                    "  round = excluded.round,"
                    "  path = excluded.path,"
                    "  sha256 = excluded.sha256,"
                    "  bytes = excluded.bytes,"
                    "  produced_by = excluded.produced_by,"
                    "  chain_head = excluded.chain_head,"
                    "  created_at = CASE WHEN excluded.created_at != ''"
                    "    THEN excluded.created_at ELSE artifacts.created_at END,"
                    "  archived = CASE WHEN artifacts.archived = 1 OR excluded.archived = 1"
                    "    THEN 1 ELSE 0 END,"
                    "  event_sequence = COALESCE(excluded.event_sequence, artifacts.event_sequence),"
                    "  action_index = excluded.action_index,"
                    "  result_index = excluded.result_index,"
                    "  source = CASE WHEN excluded.source != ''"
                    "    THEN excluded.source ELSE artifacts.source END",
                    (
                        artifact.artifact_id, artifact.run_id, artifact.round,
                        artifact.path, artifact.sha256, artifact.bytes,
                        artifact.produced_by, artifact.chain_head,
                        artifact.created_at, archived,
                        artifact.event_sequence, artifact.action_index,
                        artifact.result_index, artifact.source,
                    ),
                )
        return len(artifacts)

    def ingest_trace(self, trace: dict[str, Any], *, run_id: str) -> int:
        return self.record(project_artifacts(trace, run_id=run_id))

    def archive_run(self, run_id: str) -> int:
        """Tombstone a run's artifacts; rows stay queryable, labelled archived."""
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE artifacts SET archived = 1 WHERE run_id = ?", (run_id,)
            )
        return cursor.rowcount

    # ---------------------------------------------------------------- reading

    def by_path(self, path: str) -> list[ArtifactRecord]:
        """Every known version of one workspace path, newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE path = ? " + _ORDER_BY,
                (path,),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def by_sha(self, sha256: str) -> list[ArtifactRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE sha256 = ? " + _ORDER_BY,
                (sha256,),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def latest(self, path: str) -> ArtifactRecord | None:
        rows = self.by_path(path)
        return rows[0] if rows else None

    def search(self, contains: str, limit: int = 20) -> list[ArtifactRecord]:
        """Substring match on path — explainable, like the case book's retrieval."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE path LIKE ? " + _ORDER_BY + " LIMIT ?",
                (f"%{contains}%", limit),
            ).fetchall()
        return [self._to_record(row) for row in rows]

    def count(self, *, archived: bool | None = None) -> int:
        with self._connect() as conn:
            if archived is None:
                row = conn.execute("SELECT COUNT(*) AS n FROM artifacts").fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM artifacts WHERE archived = ?",
                    (1 if archived else 0,),
                ).fetchone()
        return int(row["n"] or 0)

    def close(self) -> None:
        """Nothing to release: every operation closes its own connection."""
        return None

    @staticmethod
    def _to_record(row: sqlite3.Row) -> ArtifactRecord:
        return ArtifactRecord(
            artifact_id=row["artifact_id"],
            run_id=row["run_id"],
            round=int(row["round"]),
            path=row["path"],
            sha256=row["sha256"],
            bytes=int(row["bytes"]),
            produced_by=row["produced_by"],
            chain_head=row["chain_head"],
            created_at=row["created_at"],
            archived=bool(row["archived"]),
            event_sequence=row["event_sequence"],
            action_index=int(row["action_index"] or 0),
            result_index=int(row["result_index"] or 0),
            source=str(row["source"] or "legacy"),
        )
