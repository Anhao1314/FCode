"""DELIVERY-02: the unified ``fcode.delivery/v1`` projection.

Every test builds a real workspace file and a trace/project document on disk;
the projector derives one item list without a new database or trace rewrite.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.delivery import DELIVERY_VERSION, build_delivery, classify_path  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _trace(*, status="succeeded", spec=None, result=None, failure=None,
           rounds=None, events=None, project=None, objective="任务"):
    return {
        "task": {
            "id": "task-run-x", "objective": objective, "status": status, "sequence": 3,
            "binding": {"scenario": "general-research", "spec": spec or {"mode": "open"}},
            "failure": failure,
        },
        "rounds": rounds or [],
        "events": events or [],
        "terminal": {"status": status, "result": result, "failure": failure, "sequence": 3},
        **({"project": project} if project is not None else {}),
    }


def _write_event(seq, round_no, tool, path, *, sha="", bytes_=0, commit="", changed=True):
    return {
        "sequence": seq, "type": "tool_succeeded",
        "payload": {"detail": {
            "round": round_no, "tool": tool, "arguments": {"path": path},
            "result": {"path": path, "changed": changed, "sha256_after": sha,
                       "bytes": bytes_, "commit": commit},
        }},
    }


class DeliveryProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = pathlib.Path(tmp.name) / "run-1"
        self.workspace = self.run_dir / "workspace"
        self.workspace.mkdir(parents=True)

    def test_general_goal_verified_item_is_bound_to_host_evidence(self) -> None:
        (self.workspace / "poster.png").write_bytes(PNG)
        contract = {"version": "fcode.goal-contract/v1", "statement": "生成一张图",
                    "deliverables": [{"id": "image", "kind": "image", "label": "图片",
                                      "required": True}]}
        verdict = {
            "satisfied": True, "summary": "用户目标已通过宿主校验：poster.png",
            "required": [{
                "id": "image", "kind": "image", "label": "图片", "path": "", "required": True,
                "status": "verified", "reason": "",
                "evidence": {"path": "poster.png", "kind": "image", "bytes": len(PNG),
                             "sha256": _sha(PNG), "format": "png", "probe": "host-header"},
            }],
            "artifacts": [{"path": "poster.png", "kind": "image", "bytes": len(PNG)}],
        }
        trace = _trace(
            spec={"mode": "open", "goalContract": contract},
            result={"verified": True, "verification": "file-state-recomputed", "goal": verdict},
            events=[_write_event(1, 1, "write_file", "poster.png",
                                 sha=_sha(PNG), bytes_=len(PNG), commit="abc1234")],
        )
        delivery = build_delivery(self.run_dir, trace)
        self.assertEqual(delivery["version"], DELIVERY_VERSION)
        self.assertEqual(delivery["authority"], "general")
        self.assertEqual(len(delivery["items"]), 1)
        item = delivery["items"][0]
        self.assertEqual(item["path"], "poster.png")
        self.assertEqual(item["kind"], "image")
        self.assertEqual(item["role"], "deliverable")
        self.assertTrue(item["required"])
        self.assertEqual(item["deliverableId"], "image")
        self.assertEqual(item["state"], "verified")
        self.assertEqual(item["verification"]["kind"], "host-header")
        self.assertEqual(item["verification"]["verifier"], "artifact_probe")
        self.assertEqual(item["expected"]["sha256"], _sha(PNG))
        self.assertEqual(item["expected"]["source"], "goal-probe")
        self.assertEqual(item["preview"]["media"], "image")
        self.assertEqual(len(item["history"]), 1)
        self.assertEqual(item["history"][0]["eventSequence"], 1)
        self.assertEqual(item["observed"], None)
        self.assertTrue(delivery["goal"]["satisfied"])
        self.assertEqual(delivery["goal"]["verdictSource"], "succeeded")

    def test_failed_partial_artifact_is_written_never_verified(self) -> None:
        html = b"<!doctype html><html><body>hi</body></html>"
        (self.workspace / "index.html").write_bytes(html)
        failure = {
            "code": "BUDGET_EXCEEDED", "message": "budget exhausted",
            "goal": {
                "satisfied": False, "summary": "用户目标尚未完成",
                "required": [{"id": "web", "kind": "web", "label": "网页", "path": "",
                              "required": True, "status": "missing", "reason": "工作区内没有匹配该交付物的文件",
                              "evidence": None}],
                "artifacts": [{"path": "index.html", "kind": "web", "bytes": len(html)}],
            },
        }
        trace = _trace(
            status="failed", failure=failure, result=None,
            events=[_write_event(2, 1, "write_file", "index.html",
                                 sha=_sha(html), bytes_=len(html), commit="def5678")],
        )
        delivery = build_delivery(self.run_dir, trace)
        self.assertEqual(delivery["authority"], "general")
        self.assertEqual(len(delivery["items"]), 1)
        item = delivery["items"][0]
        self.assertEqual(item["path"], "index.html")
        self.assertEqual(item["role"], "supporting")
        self.assertEqual(item["state"], "written")
        self.assertEqual(item["verification"]["kind"], "none")
        self.assertEqual(item["expected"]["sha256"], _sha(html))
        self.assertEqual(item["expected"]["source"], "write-receipt")
        self.assertEqual(item["preview"]["media"], "html")
        self.assertFalse(delivery["goal"]["satisfied"])
        self.assertEqual(delivery["goal"]["verdictSource"], "failure")

    def test_legacy_video_header_claim_is_not_promoted_to_verified(self) -> None:
        (self.workspace / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)
        contract = {"version": "fcode.goal-contract/v1", "statement": "生成视频",
                    "deliverables": [{"id": "video", "kind": "video", "label": "视频",
                                      "required": True}]}
        verdict = {
            "satisfied": True, "summary": "历史记录",
            "required": [{
                "id": "video", "kind": "video", "label": "视频", "path": "", "required": True,
                "status": "verified", "reason": "",
                "evidence": {"path": "clip.mp4", "kind": "video", "bytes": 40,
                             "sha256": "a" * 64, "format": "mp4", "probe": "host-header"},
            }],
            "artifacts": [],
        }
        trace = _trace(spec={"mode": "open", "goalContract": contract},
                       result={"verified": True, "verification": "file-state-recomputed",
                               "goal": verdict})
        delivery = build_delivery(self.run_dir, trace)
        item = delivery["items"][0]
        self.assertEqual(item["state"], "unverified")
        self.assertEqual(item["verification"]["kind"], "legacy-video-header")
        self.assertIn("抽帧", item["verification"]["reason"])

    def test_project_run_keeps_changed_files_and_operator_receipt_truth(self) -> None:
        (self.workspace / "app.py").write_text("print('new')\n", encoding="utf-8")
        (self.run_dir / "project.json").write_text(json.dumps({
            "name": "demo", "source": "/tmp/demo", "filesChanged": [
                {"status": "M", "path": "app.py"}, {"status": "D", "path": "old.py"},
                {"status": "A", "path": "FCODE_RESULT.md"},
            ], "stat": "2 files changed", "patchBytes": 42, "reportExcluded": "FCODE_RESULT.md",
        }), encoding="utf-8")
        (self.run_dir / "changes.patch").write_text("diff --git a/app.py b/app.py\n", encoding="utf-8")
        (self.run_dir / "apply.json").write_text(json.dumps({
            "applied_at": "2026-12-20T01:02:03Z", "mode": "branch", "branch": "fixaccept/run-1",
            "commit": "abc1234",
        }), encoding="utf-8")
        spec = {"mode": "open", "project": {"path": "/tmp/demo"}, "verification": {"name": "test"}}
        result = {
            "verified": True, "verification": "file-state-recomputed",
            "results": [{"path": "FCODE_RESULT.md", "sha256": "b" * 64, "bytes": 12,
                         "commit": "1111111"}],
            "obligations": [{"name": "test", "exit_code": 0, "expect_exit_code": 0}],
            "result_truth": "runtime-recomputed-command-result",
        }
        trace = _trace(spec=spec, result=result, events=[
            _write_event(1, 1, "write_file", "app.py", sha="c" * 64, bytes_=13, commit="2222222"),
        ])
        delivery = build_delivery(self.run_dir, trace)
        self.assertEqual(delivery["authority"], "project")
        by_path = {item["path"]: item for item in delivery["items"]}
        self.assertEqual(set(by_path), {"app.py", "old.py", "FCODE_RESULT.md"})
        self.assertEqual(by_path["app.py"]["role"], "changed")
        self.assertEqual(by_path["app.py"]["state"], "changed")
        self.assertEqual(by_path["app.py"]["expected"]["sha256"], "c" * 64)
        self.assertEqual(by_path["app.py"]["expected"]["source"], "write-receipt")
        self.assertEqual(by_path["old.py"]["state"], "deleted")
        self.assertEqual(by_path["FCODE_RESULT.md"]["role"], "report")
        self.assertNotIn("verified", {item["state"] for item in delivery["items"]})
        self.assertEqual(delivery["project"]["verification"]["kind"], "command-result-recomputed")
        self.assertEqual(delivery["project"]["delivery"]["stage"], "branch")
        self.assertTrue(delivery["project"]["patchAvailable"])

    def test_capability_quality_pass_verifies_only_the_primary_artifact(self) -> None:
        (self.workspace / "index.html").write_text("<html><body><canvas></canvas></body></html>",
                                                   encoding="utf-8")
        result = {
            "answer": "已生成 index.html",
            "artifact": {"path": "index.html", "bytes": 46, "sha256": "d" * 64},
            "results": [
                {"path": "index.html", "bytes": 46, "sha256": "d" * 64, "status": "已交付"},
                {"path": "FCODE_RESULT.md", "bytes": 10, "sha256": "e" * 64, "status": "交付说明"},
            ],
            "quality": {"status": "pass", "score": 100, "issues": []},
        }
        trace = _trace(spec={"mode": "open", "fastProfile": "motion-render"}, result=result)
        delivery = build_delivery(self.run_dir, trace)
        self.assertEqual(delivery["authority"], "capability")
        by_path = {item["path"]: item for item in delivery["items"]}
        self.assertEqual(by_path["index.html"]["state"], "verified")
        self.assertEqual(by_path["index.html"]["verification"]["kind"], "motion-quality")
        self.assertEqual(by_path["index.html"]["role"], "deliverable")
        self.assertEqual(by_path["FCODE_RESULT.md"]["state"], "written")
        self.assertEqual(by_path["FCODE_RESULT.md"]["role"], "report")

    def test_capability_quality_failure_is_unverified_not_verified(self) -> None:
        result = {
            "artifact": {"path": "index.html", "bytes": 46, "sha256": "d" * 64},
            "results": [{"path": "index.html", "bytes": 46, "sha256": "d" * 64}],
            "quality": {"status": "fail", "score": 69, "issues": ["41.9% slip"]},
        }
        trace = _trace(status="failed", spec={"mode": "open", "fastProfile": "motion-render"},
                       result=result, failure={"code": "MOTION_QUALITY_NOT_VERIFIED",
                                              "message": "quality failed"})
        delivery = build_delivery(self.run_dir, trace)
        item = delivery["items"][0]
        self.assertEqual(item["state"], "written")
        self.assertEqual(item["verification"]["kind"], "tool-receipt")

    def test_repeated_same_path_writes_collapse_to_one_item_with_full_history(self) -> None:
        result = {
            "verified": True, "verification": "file-state-recomputed",
            "results": [
                {"path": "a.txt", "sha256": "1" * 64, "bytes": 1, "commit": "aaa"},
                {"path": "a.txt", "sha256": "1" * 64, "bytes": 1, "commit": "bbb"},
            ],
        }
        trace = _trace(result=result, events=[
            _write_event(1, 1, "write_file", "a.txt", sha="0" * 64, bytes_=1, commit="aaa"),
            _write_event(2, 2, "write_file", "a.txt", sha="1" * 64, bytes_=1, commit="bbb"),
        ])
        delivery = build_delivery(self.run_dir, trace)
        items = [item for item in delivery["items"] if item["path"] == "a.txt"]
        self.assertEqual(len(items), 1)
        self.assertEqual([h["commit"] for h in items[0]["history"]], ["aaa", "bbb"])
        self.assertEqual(items[0]["expected"]["sha256"], "1" * 64)
        self.assertEqual(items[0]["state"], "verified")
        self.assertEqual(items[0]["expected"]["commit"], "bbb")
        self.assertEqual([e["commit"] for e in items[0]["evidence"]], ["aaa", "bbb"])

    def test_result_versions_follow_receipt_sequence_in_both_orders(self):
        rows = [{"path": "a.txt", "sha256": _sha(data), "bytes": len(data)}
                for data in (b"first", b"latest")]
        events = [_write_event(i, i, "write_file", "a.txt", sha=row["sha256"],
                               bytes_=row["bytes"], commit=f"v{i}")
                  for i, row in enumerate(rows, 1)]
        (self.workspace / "a.txt").write_bytes(b"latest")
        for entries in (rows, rows[::-1]):
            for history in (events, events[::-1]):
                with self.subTest(first=entries[0], sequence=history[0]["sequence"]):
                    trace = _trace(result={"verified": True, "results": entries}, events=history)
                    original = json.dumps(trace)
                    item, = build_delivery(self.run_dir, trace, check=True)["items"]
                    self.assertEqual(json.dumps(trace), original)
                    self.assertEqual(item["observed"]["status"], "match")
                    for field in ("expected", "file_state"):
                        self.assertEqual(item[field]["sha256"], _sha(b"latest"))
                        self.assertEqual(item[field]["commit"], "v2")
                        self.assertEqual(item[field]["bytes"], 6)
                    evidence = [e for e in item["evidence"] if e["source"] == "result"]
                    self.assertEqual([e["sha256"] for e in evidence], [r["sha256"] for r in entries])
                    self.assertEqual([e["index"] for e in evidence], [0, 1])
                    self.assertEqual([e["sha256"] for e in evidence if e["selected"]], [_sha(b"latest")])

    def test_ambiguous_results_do_not_use_disk_or_array_order_to_break_ties(self):
        rows = [{"path": "a.txt", "sha256": _sha(data), "commit": data.decode()}
                for data in (b"first", b"latest")]
        (self.workspace / "a.txt").write_bytes(b"first")
        tied = [_write_event(1, 1, "write_file", "a.txt", sha=r["sha256"]) for r in rows]
        for entries in (rows, rows[::-1]):
            for events in ([], tied, [_write_event(3, 2, "write_file", "a.txt", sha="f"*64)]):
                trace = _trace(result={"verified": True, "results": entries}, events=events)
                item, = build_delivery(self.run_dir, trace, check=True)["items"]
                self.assertEqual(item["expected"]["source"], "conflict")
                self.assertFalse(item["expected"]["sha256"])
                self.assertFalse(item["expected"]["commit"])
                self.assertIsNone(item["observed"]["matches"])
                self.assertEqual(item["observed"]["status"], "present")
                self.assertFalse(item["file_state"]["verified"])
                self.assertEqual(item["state"], "unverified")
                self.assertEqual(len(item["evidence"]), 2)

    def test_verified_goal_does_not_borrow_metadata_from_another_version(self):
        accepted = {"path": "a.txt", "sha256": _sha(b"first")}
        later = {"path": "a.txt", "sha256": _sha(b"latest"), "bytes": 6, "commit": "later"}
        goal = {"required": [{"status": "verified", "evidence": accepted}]}
        for rows in ([later], [later, accepted], [accepted, later]):
            trace = _trace(result={"verified": True, "results": rows, "goal": goal},
                           events=[_write_event(2, 2, "write_file", "a.txt", sha=later["sha256"],
                                                bytes_=6, commit="later")])
            item, = build_delivery(self.run_dir, trace)["items"]
            self.assertEqual(item["verification"]["source"], "goal")
            self.assertEqual(item["expected"]["sha256"], accepted["sha256"])
            self.assertIsNone(item["expected"]["bytes"])
            self.assertFalse(item["expected"]["commit"])
            self.assertEqual(item["file_state"]["verified"], accepted in rows)

    def test_quality_pass_binds_the_explicit_artifact(self):
        final = {"path": "clip.mp4", "sha256": "b"*64, "bytes": 20}
        initial = {"path": "clip.mp4", "sha256": "a"*64, "bytes": 10}
        trace = _trace(result={"results": [initial, final], "artifact": final,
                               "quality": {"status": "pass"}})
        item, = build_delivery(self.run_dir, trace)["items"]
        self.assertEqual(item["verification"]["source"], "capability")
        self.assertEqual(item["expected"]["sha256"], final["sha256"])
        self.assertEqual(item["expected"]["bytes"], 20)
        self.assertEqual(len([e for e in item["evidence"] if e["source"] == "result"]), 2)

    def test_round_only_receipts_require_a_unique_final_version(self):
        rows = [{"path": "a.txt", "sha256": h*64} for h in "ab"]
        observations = [{"tool": "write_file", "result": r} for r in rows]
        for rounds, expected in [
            ([{"index": 2, "observation": observations[1]},
              {"index": 1, "observation": observations[0]}], "b"*64),
            ([{"index": 1, "observations": observations}], ""),
        ]:
            trace = _trace(result={"verified": True, "results": rows}, rounds=rounds)
            item, = build_delivery(self.run_dir, trace)["items"]
            self.assertEqual(item["expected"]["sha256"], expected)

    def test_incomplete_newer_receipt_cannot_resurrect_old_digest(self):
        events = [_write_event(1, 1, "write_file", "a.txt", sha="a"*64, commit="old"),
                  _write_event(2, 2, "write_file", "a.txt", bytes_=2)]
        item, = build_delivery(self.run_dir, _trace(events=events))["items"]
        self.assertEqual(item["expected"]["source"], "conflict")
        self.assertFalse(item["expected"]["sha256"])

    def test_no_implicit_round_order_for_unindexed_receipts(self):
        rounds = [{"observation": {"tool": "write_file", "result": {
            "path": "a.txt", "sha256": char*64}}} for char in "ab"]
        item, = build_delivery(self.run_dir, _trace(rounds=rounds))["items"]
        self.assertEqual(item["expected"]["source"], "conflict")

    def test_goal_identity_survives_artifact_without_result_rows(self):
        goal = {"required": [{"status": "verified", "evidence": {
            "path": "a.txt", "sha256": "a"*64}}]}
        trace = _trace(result={"goal": goal, "quality": {"status": "pass"},
                               "artifact": {"path": "a.txt", "sha256": "b"*64, "bytes": 4}})
        item, = build_delivery(self.run_dir, trace)["items"]
        self.assertEqual(item["expected"]["sha256"], "a"*64)
        self.assertIsNone(item["expected"]["bytes"])

    def test_conflicting_goal_digests_are_not_resolved_by_order(self):
        goal = {"required": [{"status": "verified", "evidence": {
            "path": "a.txt", "sha256": char*64}} for char in "ab"]}
        item, = build_delivery(self.run_dir, _trace(result={"goal": goal}))["items"]
        self.assertEqual(item["expected"]["source"], "conflict")
        self.assertFalse(item["expected"]["sha256"])
        self.assertEqual([e["sha256"] for e in item["evidence"]], ["a"*64, "b"*64])

    def test_batch_round_observations_are_history_when_events_are_absent(self) -> None:
        rounds = [{
            "index": 2,
            "observation": {"tool": "write_file", "arguments": {"path": "b.txt"},
                            "result": {"path": "b.txt", "changed": True, "sha256_after": "2" * 64,
                                       "bytes": 2}},
            "observations": [
                {"tool": "write_file", "arguments": {"path": "a.txt"},
                 "result": {"path": "a.txt", "changed": True, "sha256_after": "1" * 64, "bytes": 1}},
                {"tool": "write_file", "arguments": {"path": "b.txt"},
                 "result": {"path": "b.txt", "changed": True, "sha256_after": "2" * 64, "bytes": 2}},
            ],
        }]
        delivery = build_delivery(self.run_dir, _trace(status="failed", rounds=rounds,
                                                       failure={"code": "STOPPED", "message": "stop"}))
        by_path = {item["path"]: item for item in delivery["items"]}
        self.assertEqual(set(by_path), {"a.txt", "b.txt"})
        self.assertEqual(by_path["a.txt"]["history"][0]["round"], 2)
        self.assertEqual(by_path["b.txt"]["history"][0]["sha256"], "2" * 64)

    def test_live_check_reports_match_change_and_deletion_without_rewriting_trace(self) -> None:
        files = {"keep.txt": b"keep", "edit.txt": b"before", "gone.txt": b"gone"}
        for name, data in files.items():
            (self.workspace / name).write_bytes(data)
        contract = {"version": "fcode.goal-contract/v1", "statement": "写文件",
                    "deliverables": [
                        {"id": name, "kind": "document", "label": name, "path": name,
                         "required": True} for name in files]}
        verdict = {"satisfied": True, "summary": "ok", "artifacts": [], "required": [
            {"id": name, "kind": "document", "label": name, "path": name, "required": True,
             "status": "verified", "reason": "",
             "evidence": {"path": name, "kind": "document", "bytes": len(data),
                          "sha256": _sha(data), "format": "txt", "probe": "host-header"}}
            for name, data in files.items()
        ]}
        trace = _trace(spec={"mode": "open", "goalContract": contract},
                       result={"verified": True, "verification": "file-state-recomputed",
                               "goal": verdict})
        saved = json.dumps(trace, ensure_ascii=False, sort_keys=True)
        # External drift after the run finished.
        (self.workspace / "edit.txt").write_bytes(b"after!")
        (self.workspace / "gone.txt").unlink()
        delivery = build_delivery(self.run_dir, trace, check=True)
        by_path = {item["path"]: item for item in delivery["items"]}
        self.assertTrue(by_path["keep.txt"]["observed"]["exists"])
        self.assertTrue(by_path["keep.txt"]["observed"]["matches"])
        self.assertEqual(by_path["keep.txt"]["state"], "verified")
        self.assertFalse(by_path["edit.txt"]["observed"]["matches"])
        self.assertEqual(by_path["edit.txt"]["state"], "changed")
        self.assertFalse(by_path["gone.txt"]["observed"]["exists"])
        self.assertEqual(by_path["gone.txt"]["state"], "deleted")
        self.assertEqual(json.dumps(trace, ensure_ascii=False, sort_keys=True), saved)

    def test_classify_path_uses_one_reverse_map(self) -> None:
        self.assertEqual(classify_path("a.html"), "web")
        self.assertEqual(classify_path("a.mp4"), "video")
        self.assertEqual(classify_path("a.py"), "file")
        self.assertEqual(classify_path("Makefile"), "file")


class DeliveryEndpointTests(unittest.TestCase):
    """The HTTP route serves the same derived projection; check=1 is live."""

    @classmethod
    def setUpClass(cls) -> None:
        from tests.server_harness import ConsoleServer

        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls._tmp.name)
        cls.runs_dir = cls.root / "runs"
        cls.run_id = "run-20261220-000000-dlv1"
        run_dir = cls.runs_dir / cls.run_id
        workspace = run_dir / "workspace"
        workspace.mkdir(parents=True)
        data = b"hello delivery\n"
        (workspace / "note.txt").write_bytes(data)
        contract = {"version": "fcode.goal-contract/v1", "statement": "写 note.txt",
                    "deliverables": [{"id": "note", "kind": "document", "label": "note",
                                      "path": "note.txt", "required": True}]}
        verdict = {"satisfied": True, "summary": "已通过", "artifacts": [], "required": [{
            "id": "note", "kind": "document", "label": "note", "path": "note.txt",
            "required": True, "status": "verified", "reason": "",
            "evidence": {"path": "note.txt", "kind": "document", "bytes": len(data),
                         "sha256": _sha(data), "format": "txt", "probe": "host-header"},
        }]}
        trace = _trace(spec={"mode": "open", "goalContract": contract},
                       result={"verified": True, "verification": "file-state-recomputed",
                               "goal": verdict},
                       events=[_write_event(1, 1, "write_file", "note.txt",
                                            sha=_sha(data), bytes_=len(data), commit="abc1234")])
        (run_dir / "trace.json").write_text(json.dumps(trace, ensure_ascii=False), encoding="utf-8")
        (run_dir / "meta.json").write_text(json.dumps({
            "id": cls.run_id, "template": "general-research", "objective": "写 note.txt",
            "created": "2026-12-20T00:00:00Z", "status": "succeeded", "rounds": 1,
            "events": 1, "tracePath": f"runs/{cls.run_id}/trace.json", "verified": True,
            "taskId": "task-run-x",
        }), encoding="utf-8")
        rows = [{"path": name, "sha256": _sha(b"ok")} for name in ("a.txt", "b.txt")]
        for terminal in ("succeeded", "failed"):
            for index, entries in enumerate((rows, rows[::-1])):
                run = cls.runs_dir / f"run-{terminal}-{index}"
                workspace = run / "workspace"
                workspace.mkdir(parents=True)
                (workspace / "a.txt").write_bytes(b"ok")
                (workspace / "b.txt").write_bytes(b"edited")
                events = [_write_event(i, i, "write_file", row["path"], sha=row["sha256"])
                          for i, row in enumerate(entries, 1)]
                result = {"verified": True, "results": entries} if terminal == "succeeded" else None
                trace = json.dumps(_trace(status=terminal, events=events, result=result))
                (run / "trace.json").write_text(trace)
                (run / "meta.json").write_text(json.dumps({"id": run.name, "status": terminal,
                                                           "template": "general-research"}))
        cls.server = ConsoleServer(
            runs_dir=cls.runs_dir, config_dir=cls.root / "config", timeout=30,
        )
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)
        cls.addClassCleanup(cls._tmp.cleanup)

    def test_live_route_preserves_terminal_status_in_both_file_orders(self):
        from tests.server_harness import request

        for terminal in ("succeeded", "failed"):
            for index in range(2):
                run = self.runs_dir / f"run-{terminal}-{index}"
                trace = (run / "trace.json").read_text()
                for query in ("", "?check=1", ""):
                    code, body = request(self.server.url(f"/api/runs/{run.name}/delivery{query}"))
                    self.assertEqual(code, 200, body)
                    payload = json.loads(body)
                    with self.subTest(run=run.name, query=query):
                        self.assertEqual(payload["status"], terminal)
                        if query:
                            self.assertEqual({i["path"]: i["observed"]["status"] for i in payload["items"]},
                                             {"a.txt": "match", "b.txt": "mismatch"})
                self.assertEqual((run / "trace.json").read_text(), trace)

    def test_delivery_route_and_live_check(self) -> None:
        from tests.server_harness import request

        status, body = request(self.server.url(f"/api/runs/{self.run_id}/delivery"))
        self.assertEqual(status, 200, body)
        payload = json.loads(body)
        self.assertEqual(payload["version"], DELIVERY_VERSION)
        self.assertEqual(payload["items"][0]["state"], "verified")
        self.assertIsNone(payload["items"][0]["observed"])

        # External edit after the run: check=1 sees it, a plain read stays the
        # stored verdict (the trace is never rewritten).
        (self.runs_dir / self.run_id / "workspace" / "note.txt").write_bytes(b"changed!\n")
        status, body = request(self.server.url(f"/api/runs/{self.run_id}/delivery?check=1"))
        self.assertEqual(status, 200, body)
        checked = json.loads(body)
        item = checked["items"][0]
        self.assertFalse(item["observed"]["matches"])
        self.assertEqual(item["state"], "changed")

        status, body = request(self.server.url(f"/api/runs/{self.run_id}/delivery"))
        self.assertEqual(json.loads(body)["items"][0]["state"], "verified")

        status, _ = request(self.server.url("/api/runs/run-nope/delivery"))
        self.assertEqual(status, 404)


class SingleResultTraceShapeTests(unittest.TestCase):
    """Real general single-result traces omit top-level ``verified``."""

    def setUp(self) -> None:
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.run_dir = self.root / "run-single"
        self.workspace = self.run_dir / "workspace"
        self.workspace.mkdir(parents=True)

    def _single_trace(self, verification: str, data: bytes) -> dict:
        # Shape produced by Loop._succeed for one verified write observation:
        # result is dict(verified["result"]) + verification/file_state, with
        # no top-level "verified" key.
        return {
            "task": {"id": "task-run-single", "status": "succeeded", "sequence": 3,
                     "binding": {"spec": {"mode": "open"}}},
            "events": [],
            "rounds": [],
            "terminal": {"status": "succeeded", "failure": None, "sequence": 3, "result": {
                "path": "note.txt",
                "sha256": _sha(data),
                "bytes": len(data),
                "commit": "abc1234",
                "content_truth": "runtime-verified-file-state",
                "verification": verification,
                "file_state": verification,
                "plan": {"revision": 1, "total": 1, "done": 1},
                "obligations": [],
                "result_truth": "no-result-obligation-declared",
            }},
        }

    def test_single_result_file_state_recompute_is_verified(self) -> None:
        data = b"hello single result\n"
        (self.workspace / "note.txt").write_bytes(data)
        for verification in ("file-state-recomputed", "git-history-recomputed"):
            with self.subTest(verification=verification):
                delivery = build_delivery(self.run_dir, self._single_trace(verification, data))
                item = delivery["items"][0]
                self.assertEqual(item["path"], "note.txt")
                self.assertEqual(item["state"], "verified")
                self.assertEqual(item["verification"]["kind"], verification)
                self.assertEqual(item["verification"]["verifier"], "world.verify_observation")
                self.assertEqual(item["verification"]["source"], "result")
                self.assertTrue(item["file_state"]["verified"])
                self.assertEqual(item["expected"]["sha256"], _sha(data))
                self.assertEqual(item["expected"]["source"], "result")

    def test_explicit_verified_false_is_not_promoted(self) -> None:
        data = b"hello single result\n"
        trace = self._single_trace("file-state-recomputed", data)
        trace["terminal"]["result"]["verified"] = False
        item = build_delivery(self.run_dir, trace)["items"][0]
        self.assertEqual(item["state"], "unverified")
        self.assertFalse(item["file_state"]["verified"])


if __name__ == "__main__":
    unittest.main()
