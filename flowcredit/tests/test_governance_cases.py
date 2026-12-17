"""Governance investigation boundary, using temporary state only."""
from pathlib import Path
import hashlib
import json
import sys
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))
from flowagent.core.hashing import digest
from gov_cases import WorkCases
from gov_chat import GovChatService
from gov_fixes import GovFixService


class WorkCaseTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run = SimpleNamespace(task_id="task-run-one", objective="audit task",
                                   status="succeeded", finished=True)
        self.manager = SimpleNamespace(runs_dir=self.root / "runs",
                                       get=lambda rid: self.run if rid == "run-one" else None,
                                       runtime=Mock())
        self.manager.runtime.verify_trace.return_value = dict(verified=True, head_hash="aa")
        self.chat = GovChatService(self.root / "chat.sqlite", None, None)
        self.cases = WorkCases(self.manager, self.chat)
        self.chat.work_cases = self.cases
        self.folder = self.manager.runs_dir / "run-one"
        self.file = self.folder / "workspace" / "out.txt"
        self.file.parent.mkdir(parents=True)
        self.file.write_text("ok")
        self.trace = self.folder / "trace.json"
        self.trace.write_text(json.dumps(dict(task={"id": self.run.task_id},
            terminal=dict(status="succeeded", result=dict(path="out.txt",
                sha256=hashlib.sha256(b"ok").hexdigest())))))

        trace = json.loads(self.trace.read_text())
        terminal = trace["terminal"]
        terminal.update(sequence=1, failure=None)
        body = dict(id=self.run.task_id, objective=self.run.objective, **terminal)
        trace["events"] = [dict(payload=dict(body_hash=digest(body)))]
        self.trace.write_text(json.dumps(trace))
        db = sqlite3.connect(self.folder / "task.sqlite")
        with db:
            db.execute("CREATE TABLE task (id, head_hash, body, body_hash, sequence, status)")
            db.execute("INSERT INTO task VALUES (?,?,?,?,?,?)", (
                body["id"], "aa", json.dumps(body), digest(body), 1, body["status"]))
        db.close()

    def test_terminal_cannot_substitute_a_different_file(self):
        trace = json.loads(self.trace.read_text())
        trace["terminal"]["result"]["path"] = "other.txt"
        self.trace.write_text(json.dumps(trace))
        case = self.cases.open("run-one")
        self.assertEqual(case["state"], "证据不足")
        self.assertFalse(case["evidence"]["artifacts"])

    def test_missing_store_not_recreated(self):
        path = self.folder / "task.sqlite"
        path.unlink()
        self.assertEqual(self.cases.open("run-one")["state"], "证据不足")
        self.assertFalse(path.exists())

    def test_idempotent_reopen_and_history(self):
        a = self.cases.open("run-one")
        self.assertEqual(a["evidence"]["chain"], "intact")
        self.assertEqual(a["evidence"]["artifacts"][0]["state"], "sampled")
        self.assertEqual(a["state"], "待人工复核")
        self.assertEqual(a, WorkCases(self.manager, self.chat).open("run-one"))
        self.assertEqual(self.chat.thread_count(), 1)
        self.assertFalse(self.chat.get_thread(a["thread"])["messages"])
        self.file.write_text("changed")
        b = self.cases.open("run-one", recheck=True)
        self.assertEqual(b["thread"], a["thread"])
        self.assertEqual(b["history"][0]["artifacts"], ["changed"])
        self.assertEqual(b["history"][1]["artifacts"], ["sampled"])
        self.assertEqual(self.cases.detail(thread=a["thread"]), b)
        self.assertEqual(self.cases.recent()["items"][0]["state"], "原件待核实")

    def test_case_prompt_bound_only_to_own_thread(self):
        a = self.cases.open("run-one")
        self.chat.snapshot = Mock(return_value=dict(text="none", sha256="", chars=0, sections=[], trimmed=False))
        for tid, expected in [(a["thread"], True), (self.chat.create_investigation("other"), False)]:
            msgs = self.chat._prompt_messages(tid)
            self.assertEqual("run-one" in msgs[0]["content"], expected)

    def test_reject_nonterminal_unknown_and_path(self):
        self.run.finished = False
        for rid in ["run-one", "run-other", "../run-one", "", None, "/tmp", "run-one/../two"]:
            with self.assertRaises(ValueError):
                self.cases.open(rid)
        self.assertEqual(self.chat.thread_count(), 0)

    def test_unverifiable_chain_cannot_support_checks(self):
        self.manager.runtime.verify_trace.side_effect = ValueError
        a = self.cases.open("run-one")
        self.assertEqual(a["state"], "证据不足")
        self.assertFalse(a["evidence"]["artifacts"])

    def test_missing_or_mismatched_trace(self):
        self.run.task_id = "different"
        self.assertEqual(self.cases.open("run-one")["state"], "证据不足")
        self.trace.unlink()
        self.assertEqual(self.cases.open("run-one", recheck=True)["state"], "证据不足")

    def test_outside_file_never_read(self):
        self.file.unlink()
        self.file.symlink_to(self.trace)
        a = self.cases.open("run-one")
        self.assertNotIn("observed", a["evidence"]["artifacts"][0])

    def test_failed_is_not_approval(self):
        self.run.status = "failed"
        self.assertEqual(self.cases.open("run-one")["state"], "待排查")

    def test_index_no_execution_and_precise_lookup(self):
        service = GovFixService(SimpleNamespace(root=self.root / "audit"), None, root=self.root / "fixes")
        for i in range(26):
            fid = f"fix-{i}"
            service._write(service.root / fid, dict(id=fid, status="delegated", work_run_id=f"work-{i}"))
        service._refresh = Mock(side_effect=lambda fix: fix)
        self.assertEqual(len(service.index()), 26)
        self.assertEqual(len(service.list()), 20)
        self.assertEqual(service.peek("fix-0")["id"], "fix-0")
        service._refresh.assert_not_called()
        self.assertEqual(service.get("fix-0")["work_run_id"], "work-0")
        service._refresh.assert_called_once()
        self.assertIsNone(service.get("../fix-0"))
