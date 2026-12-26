"""AR02-A1: delivery facts stay truthful across batches, rewrites and replay."""

from __future__ import annotations

import hashlib
import pathlib
import sqlite3
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from flowagent.delivery import build_delivery  # noqa: E402
from flowagent.memory.artifacts import ArtifactBook, project_artifacts  # noqa: E402
import test_fast_batch_loop as batch_fixture  # noqa: E402


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _event(seq: int, round_no: int, tool: str, path: str, sha: str, *,
           bytes_: int = 1, commit: str = "", changed: bool = True) -> dict:
    return {
        "sequence": seq,
        "type": "tool_succeeded",
        "payload": {"detail": {
            "round": round_no,
            "tool": tool,
            "arguments": {"path": path},
            "result": {
                "path": path,
                "changed": changed,
                "sha256_after": sha,
                "bytes": bytes_,
                "commit": commit,
            },
        }},
    }


def _observation(tool: str, path: str, sha: str, *, changed: bool = True) -> dict:
    return {
        "tool": tool,
        "arguments": {"path": path},
        "result": {
            "path": path,
            "changed": changed,
            "sha256_after": sha,
            "bytes": len(sha),
        },
    }


def _trace(*, events=None, rounds=None, chain=None, created_at="2026-12-21T00:00:00Z",
           status="failed", task_id="task-ar02") -> dict:
    task = {"id": task_id, "status": status, "sequence": 3}
    if created_at is not None:
        task["created_at"] = created_at
    return {
        "task": task,
        "chain": chain if chain is not None else {"head_hash": "h" * 64},
        "rounds": rounds or [],
        "events": events or [],
        "terminal": {"status": status, "result": None, "failure": None, "sequence": 3},
    }


class _BatchStepsProvider(batch_fixture.BatchProvider):
    """Round 1 reads a.txt/b.txt; round 2 runs the supplied write batch."""

    def __init__(self, steps: list[dict]) -> None:
        super().__init__()
        self._steps = steps

    def propose(self, context):
        if self.calls != 1:
            return super().propose(context)
        self.calls += 1
        return batch_fixture._proposal(*self._steps)


class RealBatchDeliveryTests(unittest.TestCase):
    """The two real execution regressions required by A1."""

    def _fixture(self):
        fixture = batch_fixture.BatchLoopTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        return fixture

    def _assert_real_batch(self, *, edit_first: bool) -> None:
        fixture = self._fixture()
        if edit_first:
            steps = [
                {"id": "edit", "tool": "edit_file",
                 "arguments": {"path": "a.txt", "old_text": "alpha", "new_text": "updated"}},
                {"id": "report", "tool": "write_file",
                 "arguments": {"path": "report.md", "content": "# summary\n"}},
            ]
            expected_files = {"a.txt": b"updated\n", "report.md": b"# summary\n"}
        else:
            steps = [
                {"id": "extra", "tool": "write_file",
                 "arguments": {"path": "extra.md", "content": "# extra\n"}},
                {"id": "report", "tool": "write_file",
                 "arguments": {"path": "report.md", "content": "# summary\n"}},
            ]
            expected_files = {"extra.md": b"# extra\n", "report.md": b"# summary\n"}

        final, recorder, harness = fixture._run(_BatchStepsProvider(steps))
        self.assertEqual(final.status, "succeeded", final.failure)
        fixture.store.verify_chain(final.id)
        trace = recorder.build(final)
        chain_head = trace["chain"]["head_hash"]
        self.assertEqual(chain_head, fixture.store.events(final.id)[-1]["hash"])
        self.assertTrue(chain_head)

        workspace = fixture.root / "ws"
        for name, data in expected_files.items():
            self.assertEqual((workspace / name).read_bytes(), data)

        delivery = build_delivery(fixture.root, trace)
        items = {item["path"]: item for item in delivery["items"]}
        self.assertEqual(set(items), set(expected_files))
        for name, data in expected_files.items():
            sha = _sha(data)
            item = items[name]
            self.assertEqual(item["expected"]["sha256"], sha)
            self.assertEqual([h["source"] for h in item["history"]], ["event"])
            self.assertTrue(item["history"][0]["eventSequence"] > 0)
            self.assertEqual(item["history"][0]["sha256"], sha)

        book = ArtifactBook(fixture.root / "book.sqlite")
        self.assertEqual(book.ingest_trace(trace, run_id="batch"), len(expected_files))
        self.assertEqual(book.count(), len(expected_files))
        rows = {}
        for name, data in expected_files.items():
            hits = book.by_path(name)
            self.assertEqual(len(hits), 1, name)
            row = hits[0]
            rows[name] = row
            self.assertEqual(row.sha256, _sha(data))
            self.assertEqual(row.chain_head, chain_head)
            self.assertEqual(row.source, "event")
            self.assertTrue(row.event_sequence and row.event_sequence > 0)
            self.assertEqual(row.result_index, 0)
            self.assertTrue(book.search(name[:4]))
        self.assertEqual(len({row.artifact_id for row in rows.values()}), len(expected_files))
        if edit_first:
            self.assertEqual(rows["a.txt"].produced_by, "edit_file")
            self.assertEqual(items["a.txt"]["state"], "written")
            self.assertNotEqual(items["a.txt"]["verification"]["kind"], "file-state-recomputed")
            self.assertEqual(items["a.txt"]["file_state"], None)
        else:
            self.assertEqual(rows["extra.md"].produced_by, "write_file")
            self.assertEqual(rows["report.md"].produced_by, "write_file")
            for name in ("extra.md", "report.md"):
                self.assertEqual(items[name]["state"], "verified")
                self.assertEqual(items[name]["verification"]["kind"], "file-state-recomputed")

    def test_edit_then_write_in_one_round_keeps_both_files_and_does_not_promote_edit(self) -> None:
        self._assert_real_batch(edit_first=True)

    def test_two_writes_in_one_round_are_both_searchable_with_versions_sources_and_chain_head(self) -> None:
        self._assert_real_batch(edit_first=False)


class ArtifactIdentityReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)

    def _rewrite_trace(self) -> dict:
        a, b = "a" * 64, "b" * 64
        return _trace(events=[
            _event(1, 1, "write_file", "a.txt", a, bytes_=1, commit="c1"),
            _event(2, 2, "write_file", "a.txt", b, bytes_=2, commit="c2"),
            _event(3, 3, "edit_file", "a.txt", a, bytes_=1, commit="c3"),
        ])

    def test_same_path_rewrites_and_same_content_different_operations_keep_every_version(self) -> None:
        trace = self._rewrite_trace()
        rows = project_artifacts(trace, run_id="run-1")
        self.assertEqual([row.sha256 for row in rows], ["a" * 64, "b" * 64, "a" * 64])
        self.assertEqual([row.produced_by for row in rows], ["write_file", "write_file", "edit_file"])
        self.assertEqual([row.event_sequence for row in rows], [1, 2, 3])
        self.assertEqual(len({row.artifact_id for row in rows}), 3)

        book = ArtifactBook(self.root / "book.sqlite")
        self.assertEqual(book.ingest_trace(trace, run_id="run-1"), 3)
        history = book.by_path("a.txt")
        self.assertEqual([row.sha256 for row in history], ["a" * 64, "b" * 64, "a" * 64])
        self.assertEqual([row.produced_by for row in history], ["edit_file", "write_file", "write_file"])
        self.assertEqual(book.count(), 3)
        self.assertEqual(book.search("a.")[0].sha256, "a" * 64)

    def test_reimport_is_idempotent(self) -> None:
        trace = self._rewrite_trace()
        book = ArtifactBook(self.root / "book.sqlite")
        book.ingest_trace(trace, run_id="run-1")
        before = {row.artifact_id for row in book.by_path("a.txt")}
        book.ingest_trace(trace, run_id="run-1")
        after = {row.artifact_id for row in book.by_path("a.txt")}
        self.assertEqual(before, after)
        self.assertEqual(book.count(), 3)

    def test_changed_false_does_not_create_a_write_fact(self) -> None:
        trace = _trace(events=[
            _event(1, 1, "write_file", "a.txt", "a" * 64, changed=True),
            _event(2, 2, "write_file", "a.txt", "a" * 64, changed=False),
        ])
        rows = project_artifacts(trace, run_id="run-1")
        self.assertEqual(len(rows), 1)
        book = ArtifactBook(self.root / "book.sqlite")
        book.ingest_trace(trace, run_id="run-1")
        self.assertEqual(book.count(), 1)

    def test_archive_survives_replay_without_duplicate_rows(self) -> None:
        trace = self._rewrite_trace()
        book = ArtifactBook(self.root / "book.sqlite")
        book.ingest_trace(trace, run_id="run-1")
        ids = {row.artifact_id for row in book.by_path("a.txt")}
        self.assertEqual(book.archive_run("run-1"), 3)
        book.ingest_trace(trace, run_id="run-1")
        self.assertEqual(book.count(), 3)
        self.assertEqual(book.count(archived=True), 3)
        self.assertEqual(book.count(archived=False), 0)
        replay = book.by_path("a.txt")
        self.assertTrue(all(row.archived for row in replay))
        self.assertEqual({row.artifact_id for row in replay}, ids)

    def test_legacy_trace_reads_single_observation_only_when_observations_are_absent(self) -> None:
        trace = _trace(created_at=None, chain={"head": "legacy-head"}, rounds=[{
            "index": 2,
            "observations": [
                {"tool": "write_file", "result": {
                    "path": "a.txt", "changed": True, "sha256_after": "a" * 64, "bytes": 1}},
                {"tool": "write_file", "result": {
                    "path": "b.txt", "changed": True, "sha256_after": "b" * 64, "bytes": 1}},
            ],
            "observation": {"tool": "write_file", "result": {
                "path": "b.txt", "changed": True, "sha256_after": "b" * 64, "bytes": 1}},
        }])
        first = project_artifacts(trace, run_id="legacy")
        second = project_artifacts(trace, run_id="legacy")
        self.assertEqual(first, second)
        self.assertEqual([row.path for row in first], ["a.txt", "b.txt"])
        self.assertTrue(all(row.source == "rounds" for row in first))
        self.assertTrue(all(row.chain_head == "legacy-head" for row in first))
        self.assertTrue(all(row.created_at == "" for row in first))
        self.assertEqual([(row.action_index, row.result_index) for row in first], [(0, 0), (1, 0)])

    def test_chain_head_prefers_head_hash_and_never_forges_missing(self) -> None:
        trace = _trace(events=[_event(1, 1, "write_file", "a.txt", "a" * 64)],
                       chain={"head_hash": "new-head", "head": "old-head"})
        self.assertEqual(project_artifacts(trace, run_id="r")[0].chain_head, "new-head")
        trace["chain"] = {}
        self.assertEqual(project_artifacts(trace, run_id="r")[0].chain_head, "")
        trace["chain"] = {"head": "old-head"}
        self.assertEqual(project_artifacts(trace, run_id="r")[0].chain_head, "old-head")

    def test_result_item_10_orders_after_item_2_in_queries(self) -> None:
        rows = [{"path": "a.txt", "changed": True, "sha256_after": f"{i:064x}", "bytes": 1}
                for i in range(11)]
        trace = _trace(rounds=[{"index": 1, "observation": {
            "tool": "write_file", "result": {"results": rows},
        }}])
        book = ArtifactBook(self.root / "order.sqlite")
        book.ingest_trace(trace, run_id="run-order")
        expected = list(range(10, -1, -1))
        self.assertEqual([row.result_index for row in book.by_path("a.txt")], expected)
        self.assertEqual(book.latest("a.txt").result_index, 10)
        self.assertEqual(book.latest("a.txt").sha256, f"{10:064x}")
        self.assertEqual([row.result_index for row in book.search("a.")], expected)

    def test_cross_run_order_uses_time_and_ingestion_not_round_number(self) -> None:
        old = _trace(created_at="2026-01-01T00:00:00Z", rounds=[
            {"index": 50, "observation": _observation("write_file", "x.txt", "1" * 64)},
        ])
        new = _trace(created_at="2026-01-02T00:00:00Z", rounds=[
            {"index": 1, "observation": _observation("write_file", "x.txt", "2" * 64)},
        ])
        book = ArtifactBook(self.root / "cross-run.sqlite")
        book.ingest_trace(old, run_id="run-old")
        book.ingest_trace(new, run_id="run-new")
        self.assertEqual([row.run_id for row in book.search("x.txt")], ["run-new", "run-old"])
        self.assertEqual(book.latest("x.txt").run_id, "run-new")

        same_a = _trace(created_at="2026-02-01T00:00:00Z", rounds=[
            {"index": 99, "observation": _observation("write_file", "y.txt", "3" * 64)},
        ])
        same_b = _trace(created_at="2026-02-01T00:00:00Z", rounds=[
            {"index": 1, "observation": _observation("write_file", "y.txt", "4" * 64)},
        ])
        book.ingest_trace(same_a, run_id="run-same-a")
        book.ingest_trace(same_b, run_id="run-same-b")
        self.assertEqual([row.run_id for row in book.search("y.txt")],
                         ["run-same-b", "run-same-a"])
        self.assertEqual(book.latest("y.txt").run_id, "run-same-b")

    def test_old_table_and_legacy_id_are_upgraded_without_duplicate_display(self) -> None:
        db = self.root / "old.sqlite"
        with sqlite3.connect(db) as conn:
            conn.executescript("""
                CREATE TABLE artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    round INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    bytes INTEGER NOT NULL,
                    produced_by TEXT NOT NULL,
                    chain_head TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0
                );
            """)
            conn.execute(
                "INSERT INTO artifacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("run-old:2", "run-old", 2, "report.md", "c" * 64, 10,
                 "write_file", "old-chain", "2026-01-01T00:00:00Z", 1),
            )
        trace = _trace(events=[_event(17, 2, "write_file", "report.md", "c" * 64,
                                      bytes_=10, commit="4433221")],
                       chain={"head_hash": "n" * 64})
        book = ArtifactBook(db)
        before = book.by_path("report.md")
        self.assertEqual(len(before), 1)
        self.assertTrue(before[0].archived)
        book.ingest_trace(trace, run_id="run-old")
        after = book.by_path("report.md")
        self.assertEqual(len(after), 1)
        self.assertEqual(book.count(), 1)
        self.assertEqual(after[0].artifact_id, "run-old:e17:i0")
        self.assertTrue(after[0].archived)
        self.assertEqual(after[0].chain_head, "n" * 64)
        self.assertEqual(after[0].event_sequence, 17)
        self.assertEqual(after[0].source, "event")


class SharedDeliveryFactsTests(unittest.TestCase):
    def test_partial_events_are_supplemented_from_rounds_with_source_labels(self) -> None:
        a, report = "a" * 64, "e" * 64
        trace = _trace(
            events=[_event(14, 2, "edit_file", "a.txt", a)],
            rounds=[{
                "index": 2,
                "observations": [
                    {"tool": "edit_file", "arguments": {"path": "a.txt"},
                     "result": {"path": "a.txt", "changed": True, "sha256_after": a, "bytes": 1}},
                    {"tool": "write_file", "arguments": {"path": "report.md"},
                     "result": {"path": "report.md", "changed": True, "sha256_after": report, "bytes": 1}},
                ],
                "observation": {"tool": "write_file", "arguments": {"path": "report.md"},
                                "result": {"path": "report.md", "changed": True,
                                           "sha256_after": report, "bytes": 1}},
            }],
        )
        delivery = build_delivery(pathlib.Path(tempfile.gettempdir()) / "ar02-no-run", trace)
        items = {item["path"]: item for item in delivery["items"]}
        self.assertEqual(set(items), {"a.txt", "report.md"})
        self.assertEqual([h["source"] for h in items["a.txt"]["history"]], ["event"])
        self.assertEqual(items["a.txt"]["expected"]["sha256"], a)
        self.assertEqual([h["source"] for h in items["report.md"]["history"]], ["rounds"])
        self.assertEqual(items["report.md"]["expected"]["sha256"], report)

    def test_weak_newer_round_fact_cannot_override_strong_event_and_marks_conflict(self) -> None:
        a, c = "a" * 64, "c" * 64
        trace = _trace(
            events=[_event(5, 2, "write_file", "a.txt", a)],
            rounds=[
                {"index": 2, "observation": _observation("write_file", "a.txt", a)},
                {"index": 3, "observation": _observation("write_file", "a.txt", c)},
            ],
        )
        item, = build_delivery(pathlib.Path(tempfile.gettempdir()) / "ar02-no-run", trace)["items"]
        self.assertEqual(item["expected"]["source"], "conflict")
        self.assertEqual(item["expected"]["sha256"], "")
        self.assertEqual([h["source"] for h in item["history"]], ["event", "rounds"])
        self.assertEqual([h["sha256"] for h in item["history"]], [a, c])

    def test_older_weak_round_fact_stays_history_and_does_not_override_strong_event(self) -> None:
        a, c = "c" * 64, "d" * 64
        trace = _trace(
            events=[_event(10, 3, "write_file", "a.txt", c)],
            rounds=[
                {"index": 2, "observation": _observation("write_file", "a.txt", a)},
                {"index": 3, "observation": _observation("write_file", "a.txt", c)},
            ],
        )
        item, = build_delivery(pathlib.Path(tempfile.gettempdir()) / "ar02-no-run", trace)["items"]
        self.assertEqual(item["expected"]["sha256"], c)
        self.assertEqual(item["expected"]["source"], "write-receipt")
        self.assertEqual([h["source"] for h in item["history"]], ["rounds", "event"])

    def test_delivery_aggregates_by_path_while_artifact_book_keeps_operation_versions(self) -> None:
        a, b = "a" * 64, "b" * 64
        trace = _trace(events=[
            _event(1, 1, "write_file", "a.txt", a, commit="c1"),
            _event(2, 2, "write_file", "a.txt", b, commit="c2"),
            _event(3, 3, "edit_file", "a.txt", a, commit="c3"),
        ])
        item, = build_delivery(pathlib.Path(tempfile.gettempdir()) / "ar02-no-run", trace)["items"]
        artifacts = project_artifacts(trace, run_id="run-1")
        self.assertEqual(len(artifacts), 3)
        self.assertEqual(item["path"], "a.txt")
        self.assertEqual(len(item["history"]), 3)
        self.assertEqual([h["sha256"] for h in item["history"]],
                         [row.sha256 for row in artifacts])
        self.assertEqual([h["source"] for h in item["history"]],
                         [row.source for row in artifacts])
        self.assertEqual(item["expected"]["sha256"], artifacts[-1].sha256)
        self.assertEqual(item["state"], "written")
        self.assertEqual(item["verification"]["kind"], "none")


if __name__ == "__main__":
    unittest.main()
