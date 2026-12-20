"""DELIVERY-02A regressions from the independent review counterexamples.

Each class turns one review finding into assertions over real execution paths:
ChatService + real WorkspaceSandbox files, the real RunDriver preview +
RunControl gate, the delivery projection over real workspace files, and the
structured result bound at 2000/4000/16000 characters.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_answer import (  # noqa: E402
    MAX_CHAIN_RESULT_CHARS,
    MAX_RESULT_CHARS,
    _bounded_result,
    _bounded_value,
)
from flowagent.delivery import build_delivery  # noqa: E402
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.general.video_probe import MAX_VIDEO_BYTES  # noqa: E402


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run_chat(original, ops, *, after=None, mutate=None, remember=False,
              deny_after_first=False, path="测试 记录.md"):
    """Drive the real ChatService tool loop; decisions are scripted."""
    with tempfile.TemporaryDirectory() as tmp:
        w = pathlib.Path(tmp) / "ws"
        w.mkdir()
        f = w / path
        if original is not None:
            f.write_text(original, encoding="utf-8")
        service = ChatService(pathlib.Path(tmp) / "chat.sqlite", None, workspace_root=w)
        tools = [dict(name=name, arguments=dict(path=path, **arg)) for name, arg in ops]
        log = {"gates": 0, "results": [], "previews": [], "errors": []}
        try:
            with patch.dict(os.environ, FCODE_CHAT_MOCK_TOOLS=json.dumps(tools)):
                for event in service.send(thread_id=None, text="检查本地写入", model="mock"):
                    typ = event["type"]
                    if typ == "start":
                        tid = event["thread_id"]
                    if typ == "tool_approval":
                        log["gates"] += 1
                        log["previews"].append(event["preview"])
                        if log["gates"] == 1:
                            if after is not None:
                                f.write_text(after, encoding="utf-8")
                            if mutate is not None:
                                mutate(f)
                        allow = not (deny_after_first and log["gates"] > 1)
                        service.decide_tool(tid, event["approval_id"], allow,
                                            remember and log["gates"] == 1)
                    if typ == "tool_result":
                        if event.get("error"):
                            log["results"].append(event["error"].get("code"))
                        else:
                            log["results"].append(event["status"])
                        log["errors"].append(event.get("error"))
                    if typ == "error":
                        log["fail"] = event.get("code")
            log["disk"] = f.read_text(encoding="utf-8") if f.exists() else None
            log["exists"] = f.exists()
            log["replay"] = any(
                block.get("result", {}).get("path") == path
                for block in service.get_thread(tid)["messages"][-1].get("blocks", []))
        finally:
            service.close()
        return log


class ChatApproval02ATests(unittest.TestCase):
    write = ("write_file", {"content": "agent\n"})
    append = ("write_file", {"content": "post\n", "append": True})
    edit = ("edit_file", {"old_text": "price=1", "new_text": "price=2"})

    def test_drift_does_not_leave_a_remembered_authorization(self):
        log = _run_chat("v1\n", [self.write, self.write], after="operator\n",
                        remember=True, deny_after_first=True)
        self.assertEqual(log["gates"], 2, "a drifted write must require a fresh decision")
        self.assertEqual(log["results"], ["TOOL_PRECONDITION_CHANGED", "OPERATOR_DENIED"])
        self.assertEqual(log["disk"], "operator\n")
        self.assertFalse(log["replay"], "the refused write must not produce a result block")

    def test_valid_remember_still_authorizes_same_operation(self):
        log = _run_chat("v1\n", [self.write, self.write], remember=True)
        self.assertEqual(log["gates"], 1, "valid same-operation memory keeps working")
        self.assertEqual(log["results"], ["ok", "ok"])
        self.assertEqual(log["disk"], "agent\n")

    def test_preview_failure_cannot_authorize_and_a_new_preview_can(self):
        log = _run_chat("A" * 65535, [self.append, self.append], after="x\n")
        self.assertEqual(log["gates"], 2)
        self.assertTrue(log["previews"][0].get("preview_error"))
        self.assertEqual(log["results"], ["TOOL_PREVIEW_UNAVAILABLE", "ok"])
        self.assertEqual(log["disk"], "x\npost\n")

    def test_edit_preview_failure_cannot_authorize(self):
        log = _run_chat("line1\nline2\n", [self.edit])
        self.assertTrue(log["previews"][0].get("error") or log["previews"][0].get("preview_error"))
        self.assertEqual(log["results"], ["TOOL_PREVIEW_UNAVAILABLE"])
        self.assertEqual(log["disk"], "line1\nline2\n")

    def test_edit_target_changed_while_approval_pending_is_refused(self):
        log = _run_chat("draft\nprice=1\n", [self.edit], after="final\nprice=1\n")
        self.assertEqual(log["results"], ["TOOL_PRECONDITION_CHANGED"])
        self.assertEqual(log["disk"], "final\nprice=1\n")

    def test_edit_target_deleted_is_refused(self):
        log = _run_chat("draft\nprice=1\n", [self.edit],
                        mutate=lambda f: f.unlink())
        self.assertEqual(log["results"], ["TOOL_PRECONDITION_CHANGED"])
        self.assertFalse(log["exists"])

    def test_edit_target_recreated_differently_is_refused(self):
        def recreate(f):
            f.unlink()
            f.write_text("recreated\nprice=1\n", encoding="utf-8")

        log = _run_chat("draft\nprice=1\n", [self.edit], mutate=recreate)
        self.assertEqual(log["results"], ["TOOL_PRECONDITION_CHANGED"])
        self.assertEqual(log["disk"], "recreated\nprice=1\n")

    def test_edit_target_recreated_identically_is_refused_by_identity(self):
        def recreate(f):
            f.unlink()
            f.write_text("draft\nprice=1\n", encoding="utf-8")

        log = _run_chat("draft\nprice=1\n", [self.edit], mutate=recreate)
        self.assertEqual(log["results"], ["TOOL_PRECONDITION_CHANGED"])
        self.assertEqual(log["disk"], "draft\nprice=1\n")

    def test_edit_unchanged_target_is_allowed(self):
        log = _run_chat("draft\nprice=1\n", [self.edit])
        self.assertEqual(log["results"], ["ok"])
        self.assertEqual(log["disk"], "draft\nprice=2\n")


class WorkRealDriverApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.sandbox = WorkspaceSandbox(self.ws)
        from console_run_driver import RunDriver

        self.driver = RunDriver.__new__(RunDriver)
        self.driver.sandbox = self.sandbox
        self.driver.rt = SimpleNamespace(SCENARIOS={})
        self.driver.subagent_channel = None

    def _control(self):
        from console_runtime import RunControl
        from flowagent.core.plan import Plan
        from flowagent.runtime.budget import BudgetLimits
        from flowagent.runtime.control import RoundControl, ToolControl

        class Harness:
            def __init__(self) -> None:
                self.events: list[tuple[str, dict]] = []

            def record(self, task, event, detail):
                self.events.append((event, detail))
                return task

            def transition(self, task, status, event, detail):
                task.status = status
                self.events.append((event, detail))
                return task

        run = SimpleNamespace(
            id="run-work", approval="consequential", pending=None,
            lock=threading.Lock(), bump=lambda: None,
        )
        task = SimpleNamespace(status="planned")
        harness = Harness()
        runtime = SimpleNamespace(
            Plan=Plan, BudgetLimits=BudgetLimits, RoundControl=RoundControl, ToolControl=ToolControl,
        )
        control = RunControl(
            run, harness, runtime, ("write_file", "edit_file"), 30,
            preview=self.driver._approval_preview,
        )
        return control, task, harness

    def _decide(self, control, task, step, *, remember=False):
        _, approval = control.prepare_approval(round_no=1, task=task, step=step)
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step,
            response={"allow": True, "remember": remember})
        return approval, allowed, flag

    def test_real_driver_preview_error_cannot_be_revived_by_fixing_the_file(self):
        (self.ws / "big.txt").write_text("A" * 65535, encoding="utf-8")
        control, task, _ = self._control()
        step = {"tool": "write_file", "arguments": {
            "path": "big.txt", "content": "post\n", "append": True}}
        _, approval = control.prepare_approval(round_no=1, task=task, step=step)
        self.assertTrue((approval.get("preview") or {}).get("error"))
        (self.ws / "big.txt").write_text("x\n", encoding="utf-8")
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True, "remember": True})
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PREVIEW_UNAVAILABLE")
        self.assertEqual((self.ws / "big.txt").read_text(encoding="utf-8"), "x\n")
        self.assertEqual(control._remembered, set())
        # A fresh proposal/preview after the file was fixed can be approved.
        control2, task2, _ = self._control()
        approval2, allowed2, flag2 = self._decide(control2, task2, step)
        self.assertTrue(allowed2)
        self.assertIsNone(flag2)
        self.assertEqual(approval2["preview"]["append"], True)
        self.assertIn("+post", approval2["preview"]["diff"])
        self.assertNotIn("-x", approval2["preview"]["diff"])

    def test_real_driver_empty_content_preview_cannot_authorize(self):
        self.assertIsNone(self.driver._approval_preview(
            "write_file", {"path": "empty.txt", "content": ""}))
        control, task, _ = self._control()
        step = {"tool": "write_file", "arguments": {"path": "empty.txt", "content": ""}}
        _, allowed, flag = self._decide(control, task, step)
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PREVIEW_UNAVAILABLE")
        self.assertFalse((self.ws / "empty.txt").exists())

    def test_real_driver_normal_append_preview_and_allow(self):
        (self.ws / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        preview = self.driver._approval_preview(
            "write_file", {"path": "README.md", "content": "tail", "append": True})
        self.assertNotIn("error", preview)
        self.assertTrue(preview["precondition"]["exists"])
        self.assertEqual(preview["precondition"]["kind"], "write_file")
        self.assertNotIn("-hello agent", preview["diff"])
        self.assertIn("+tail", preview["diff"])
        control, task, _ = self._control()
        step = {"tool": "write_file", "arguments": {
            "path": "README.md", "content": "tail", "append": True}}
        _, allowed, flag = self._decide(control, task, step, remember=True)
        self.assertTrue(allowed)
        self.assertIsNone(flag)
        prepared = self.sandbox.effective_write_content("README.md", "tail", append=True)
        record = self.sandbox.write(prepared["path"], prepared["content"])
        self.assertEqual(record["sha256_after"], preview["content_sha256"])
        self.assertEqual((self.ws / "README.md").read_text(encoding="utf-8"),
                         "# Demo\nhello agent\ntail")

    def test_real_driver_edit_drift_delete_recreate_and_anchor(self):
        step = {"tool": "edit_file", "arguments": {
            "path": "note.md", "old_text": "price=1", "new_text": "price=2"}}
        (self.ws / "note.md").write_text("draft\nprice=1\n", encoding="utf-8")
        control, task, _ = self._control()
        _, approval = control.prepare_approval(round_no=1, task=task, step=step)
        self.assertEqual(approval["preview"]["precondition"]["kind"], "edit_file")
        (self.ws / "note.md").write_text("final\nprice=1\n", encoding="utf-8")
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True})
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PRECONDITION_CHANGED")
        self.assertEqual((self.ws / "note.md").read_text(encoding="utf-8"),
                         "final\nprice=1\n")

        # Delete while waiting.
        control, task, _ = self._control()
        control.prepare_approval(round_no=1, task=task, step=step)
        (self.ws / "note.md").unlink()
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True})
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PRECONDITION_CHANGED")
        self.assertFalse((self.ws / "note.md").exists())

        # Recreate with the same anchor but different content.
        (self.ws / "note.md").write_text("draft\nprice=1\n", encoding="utf-8")
        control, task, _ = self._control()
        control.prepare_approval(round_no=1, task=task, step=step)
        (self.ws / "note.md").unlink()
        (self.ws / "note.md").write_text("recreated\nprice=1\n", encoding="utf-8")
        task, allowed, flag = control.apply_approval_response(
            round_no=1, task=task, step=step, response={"allow": True})
        self.assertFalse(allowed)
        self.assertEqual(flag["code"], "TOOL_PRECONDITION_CHANGED")
        self.assertEqual((self.ws / "note.md").read_text(encoding="utf-8"),
                         "recreated\nprice=1\n")

        # Unchanged target is allowed.
        (self.ws / "note.md").write_text("draft\nprice=1\n", encoding="utf-8")
        control, task, _ = self._control()
        _, allowed, flag = self._decide(control, task, step)
        self.assertTrue(allowed)
        self.assertIsNone(flag)


class DeliveryLayers02ATests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.run_dir = self.root / "run-1"
        self.ws = self.run_dir / "workspace"
        self.ws.mkdir(parents=True)

    def _legacy_trace(self, *, with_result=False):
        data = (self.ws / "clip.mp4").read_bytes() if (self.ws / "clip.mp4").exists() else b"x"
        sha = _sha(data)
        evidence = {"path": "clip.mp4", "kind": "video", "sha256": sha,
                    "bytes": len(data), "probe": "host-header"}
        row = {"id": "video", "kind": "video", "status": "verified",
               "required": True, "evidence": evidence}
        result = {"verified": True, "verification": "file-state-recomputed",
                  "goal": {"satisfied": True, "required": [row]}}
        if with_result:
            result["results"] = [{"path": "clip.mp4", "sha256": sha, "bytes": len(data)}]
        return {"terminal": {"status": "succeeded", "result": result, "failure": None}}

    def test_file_state_recompute_cannot_upgrade_a_legacy_video_goal(self):
        (self.ws / "clip.mp4").write_bytes(b"placeholder")
        item = build_delivery(self.run_dir, self._legacy_trace(with_result=True))["items"][0]
        self.assertEqual(item["state"], "unverified")
        self.assertEqual(item["verification"]["kind"], "legacy-video-header")
        self.assertEqual(item["verification"]["verifier"], "artifact_probe")
        self.assertEqual(item["verification"]["source"], "goal")
        self.assertEqual(item["file_state"]["kind"], "file-state-recomputed")
        self.assertTrue(item["file_state"]["verified"])
        self.assertEqual(item["file_state"]["verifier"], "world.verify_observation")
        self.assertEqual([e["source"] for e in item["evidence"]], ["goal", "result"])
        self.assertEqual([e["state"] for e in item["evidence"]], ["unverified", "verified"])

    def test_goal_missing_is_not_overwritten_by_a_file_state_result(self):
        (self.ws / "out.txt").write_bytes(b"hello\n")
        data = b"hello\n"
        trace = {"terminal": {"status": "succeeded", "result": {
            "verified": True, "verification": "file-state-recomputed",
            "results": [{"path": "out.txt", "sha256": _sha(data), "bytes": len(data)}],
            "goal": {"satisfied": False, "required": [{
                "id": "doc", "kind": "document", "label": "doc", "path": "out.txt",
                "status": "missing", "required": True, "evidence": None,
                "reason": "工作区内没有匹配该交付物的文件",
            }]},
        }, "failure": None}}
        item = build_delivery(self.run_dir, trace)["items"][0]
        self.assertEqual(item["state"], "missing")
        self.assertEqual(item["verification"]["source"], "goal")
        self.assertTrue(item["file_state"]["verified"])

    def test_capability_quality_failure_is_not_overwritten_by_result_verified(self):
        trace = {"terminal": {"status": "succeeded", "result": {
            "verified": True,
            "artifact": {"path": "index.html", "sha256": "d" * 64, "bytes": 46},
            "results": [{"path": "index.html", "sha256": "d" * 64, "bytes": 46}],
            "quality": {"status": "fail", "score": 40, "issues": ["bad motion"]},
        }, "failure": None}, "task": {"binding": {"spec": {"fastProfile": "motion-render"}}}}
        item = build_delivery(self.run_dir, trace)["items"][0]
        self.assertEqual(item["state"], "unverified")
        self.assertEqual(item["verification"]["kind"], "motion-quality")
        self.assertIn("bad motion", item["verification"]["reason"])

    def test_check_distinguishes_match_mismatch_missing_too_large_unavailable_unreadable(self):
        # Normal verified document.
        data = b"hello\n"
        (self.ws / "note.txt").write_bytes(data)
        trace = {"terminal": {"status": "succeeded", "result": {
            "verified": True, "verification": "file-state-recomputed",
            "goal": {"satisfied": True, "required": [{
                "id": "note", "kind": "document", "label": "note", "path": "note.txt",
                "required": True, "status": "verified", "reason": "",
                "evidence": {"path": "note.txt", "kind": "document", "bytes": len(data),
                             "sha256": _sha(data), "format": "txt", "probe": "host-header"},
            }]},
        }, "failure": None}}
        item = build_delivery(self.run_dir, trace, check=True)["items"][0]
        self.assertEqual((item["state"], item["observed"]["status"], item["observed"]["matches"]),
                         ("verified", "match", True))

        (self.ws / "note.txt").write_bytes(b"changed\n")
        item = build_delivery(self.run_dir, trace, check=True)["items"][0]
        self.assertEqual(item["state"], "changed")
        self.assertEqual(item["observed"]["status"], "mismatch")
        self.assertIs(item["observed"]["exists"], True)
        self.assertIs(item["observed"]["matches"], False)
        self.assertEqual(item["observed"]["historicalState"], "verified")
        self.assertEqual(item["verification"]["kind"], "host-header")

        (self.ws / "note.txt").unlink()
        item = build_delivery(self.run_dir, trace, check=True)["items"][0]
        self.assertEqual(item["state"], "deleted")
        self.assertEqual(item["observed"]["status"], "missing")
        self.assertIs(item["observed"]["exists"], False)

        # Path exists but is a directory: unreadable, never deleted.
        (self.ws / "note.txt").mkdir()
        item = build_delivery(self.run_dir, trace, check=True)["items"][0]
        self.assertEqual(item["observed"]["status"], "unreadable")
        self.assertIs(item["observed"]["exists"], True)
        self.assertEqual(item["state"], "verified")
        (self.ws / "note.txt").rmdir()

        # Oversized sparse video: exists, too_large, not deleted.
        video_bytes = b"placeholder"
        (self.ws / "clip.mp4").write_bytes(video_bytes)
        vtrace = {"terminal": {"status": "succeeded", "result": {
            "verified": True, "verification": "file-state-recomputed",
            "goal": {"satisfied": True, "required": [{
                "id": "video", "kind": "video", "label": "video", "path": "clip.mp4",
                "required": True, "status": "verified", "reason": "",
                "evidence": {"path": "clip.mp4", "kind": "video", "bytes": len(video_bytes),
                             "sha256": _sha(video_bytes), "probe": "host-video-frames",
                             "video": {"sampledFrames": 2}},
            }]},
        }, "failure": None}}
        with (self.ws / "clip.mp4").open("wb") as handle:
            handle.truncate(MAX_VIDEO_BYTES + 1)
        item = build_delivery(self.run_dir, vtrace, check=True)["items"][0]
        self.assertEqual(item["state"], "verified")
        self.assertEqual(item["observed"]["status"], "too_large")
        self.assertIs(item["observed"]["exists"], True)
        self.assertIsNone(item["observed"]["matches"])
        self.assertEqual(item["observed"]["bytes"], MAX_VIDEO_BYTES + 1)

        # Workspace directory removed: observed explains unavailability; history stays.
        (self.ws / "clip.mp4").unlink()
        self.ws.rmdir()
        item = build_delivery(self.run_dir, vtrace, check=True)["items"][0]
        self.assertEqual(item["state"], "verified")
        self.assertIsNotNone(item["observed"])
        self.assertEqual(item["observed"]["status"], "workspace_unavailable")
        self.assertIsNone(item["observed"]["exists"])
        self.assertIsNone(item["observed"]["matches"])


    def test_conflicting_failed_result_does_not_downgrade_goal_verdict(self):
        data = b"hello\n"
        (self.ws / "note.txt").write_bytes(data)
        trace = {"terminal": {"status": "succeeded", "result": {
            "verified": False, "verification": "file-state-recomputed",
            "results": [{"path": "note.txt", "sha256": "0" * 64, "bytes": 1}],
            "goal": {"satisfied": True, "required": [{
                "id": "note", "kind": "document", "label": "note", "path": "note.txt",
                "required": True, "status": "verified", "reason": "",
                "evidence": {"path": "note.txt", "kind": "document", "bytes": len(data),
                             "sha256": _sha(data), "format": "txt", "probe": "host-header"},
            }]},
        }, "failure": None}}
        item = build_delivery(self.run_dir, trace)["items"][0]
        self.assertEqual(item["state"], "verified")
        self.assertEqual(item["verification"]["source"], "goal")
        self.assertEqual(item["expected"]["sha256"], _sha(data))
        self.assertFalse(item["file_state"]["verified"])
        self.assertEqual([e["source"] for e in item["evidence"]], ["goal", "result"])
        self.assertEqual([e["state"] for e in item["evidence"]], ["verified", "unverified"])


class StructuredBudget02ATests(unittest.TestCase):
    def _assert_valid_under(self, value, limit):
        text = json.dumps(value, ensure_ascii=False)
        self.assertLessEqual(len(text), limit)
        parsed = json.loads(text)
        self.assertIsInstance(parsed, dict)
        return parsed

    def test_many_numeric_fields_stay_valid_json_in_every_budget(self):
        for count in (400, 1300):
            raw = {f"field{i}": i for i in range(count)}
            preview, stored, model, flag = _bounded_result(raw)
            self.assertTrue(flag)
            self._assert_valid_under(preview, MAX_RESULT_CHARS)
            self.assertLessEqual(len(model), MAX_RESULT_CHARS)
            self.assertIsInstance(json.loads(model), dict)
            self._assert_valid_under(stored, MAX_CHAIN_RESULT_CHARS)
            bounded, text, truncated = _bounded_value(raw, 2000)
            self.assertTrue(truncated)
            self.assertLessEqual(len(text), 2000)
            self.assertIsInstance(json.loads(text), dict)

    def test_long_path_and_escaped_text_keep_identity_within_budget(self):
        path = "目录/" * 300 + 'quote"back\\slash\n.txt'
        diff = ('line "quoted" \\ backslash\n\t控制\x01' * 500)
        raw = {"path": path, "bytes": 12345, "changed": True,
               "sha256_after": "a" * 64, "sha256_before": None, "commit": "abc1234",
               "diff": diff, "computed": True}
        for limit in (2000, 4000):
            bounded, text, truncated = _bounded_value(raw, limit)
            self.assertTrue(truncated)
            parsed = self._assert_valid_under(bounded, limit)
            self.assertTrue(path.startswith(parsed["path"]))
            self.assertTrue(parsed["path"].startswith("目录/"))
            self.assertEqual(parsed["bytes"], 12345)
            self.assertIs(parsed["changed"], True)
            self.assertEqual(parsed["sha256_after"], "a" * 64)
            self.assertEqual(parsed["commit"], "abc1234")
            self.assertIs(parsed["truncated"], True)
            self.assertEqual(parsed["original_chars"], len(json.dumps(raw, ensure_ascii=False)))

    def test_nested_fields_and_small_container_stay_parseable(self):
        raw = {"path": "a.py", "bytes": 10, "changed": True,
               "sha256_after": "b" * 64, "small": {"k": [1, 2, 3]},
               "meta": {"rows": [{"k": i, "s": "x" * 80} for i in range(120)]},
               "diff": "+" + "z" * 7000}
        bounded, text, truncated = _bounded_value(raw, 2000)
        self.assertTrue(truncated)
        parsed = self._assert_valid_under(bounded, 2000)
        self.assertEqual(parsed["path"], "a.py")
        self.assertEqual(parsed["bytes"], 10)
        self.assertEqual(parsed["small"], {"k": [1, 2, 3]})
        self.assertIn("meta", parsed)

    def test_large_non_dict_result_still_has_valid_json_model_text(self):
        raw = list(range(4000))
        preview, stored, model, flag = _bounded_result(raw)
        self.assertTrue(flag)
        self.assertLessEqual(len(model), MAX_RESULT_CHARS)
        self.assertIsInstance(json.loads(model), dict)
        self._assert_valid_under(preview, MAX_RESULT_CHARS)
        self._assert_valid_under(stored, MAX_CHAIN_RESULT_CHARS)

    def test_budget_boundary_and_tiny_identity_fallback(self):
        # Just over the limit must shrink; at/below stays unchanged.
        raw = {"path": "x.txt", "bytes": 1, "changed": True, "diff": "d" * 1950}
        full_len = len(json.dumps(raw, ensure_ascii=False))
        bounded, text, truncated = _bounded_value(raw, full_len)
        self.assertFalse(truncated)
        self.assertEqual(text, json.dumps(raw, ensure_ascii=False))
        bounded, text, truncated = _bounded_value(raw, full_len - 1)
        self.assertTrue(truncated)
        self.assertLessEqual(len(text), full_len - 1)
        self.assertIsInstance(json.loads(text), dict)
        # A record whose only field is an unbreakable huge path still yields JSON.
        huge = {"path": "p/" * 5000, "diff": "y" * 100}
        bounded, text, _ = _bounded_value(huge, 2000)
        parsed = self._assert_valid_under(bounded, 2000)
        self.assertTrue(parsed["path"].startswith("p/p/p/"))


if __name__ == "__main__":
    unittest.main()
