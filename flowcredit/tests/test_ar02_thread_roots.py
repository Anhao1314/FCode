"""Interleaved mock turns use real registries, previews and temporary directories."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from flowagent.chat import ChatService
from flowagent.chat_tools import approval_preview
from flowagent.core.contracts import AgentError


class ThreadFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "shared"
        self.project.mkdir()
        self.db = self.root / "chat.sqlite"
        self.s = self.open()
        self.addCleanup(lambda: self.s.close())

    def open(self):
        return ChatService(self.db, workspace_root=self.project,
                           workspaces_root=self.root / "threads")

    def pending(self, content):
        tools = [{"name": "write_file", "arguments": {"path": "note.txt", "content": content}}]
        stream = self.s.send(thread_id=None, text="write", model="mock", approval="all")
        self.addCleanup(stream.close)
        with patch.dict(os.environ, FCODE_CHAT_MOCK_TOOLS=json.dumps(tools)):
            tid = next(stream)["thread_id"]
            key = next(e for e in stream if e["type"] == "tool_approval")["approval_id"]
        return stream, tid, key

    def test_interleaved_approvals_and_restart(self):
        a, ta, ka = self.pending("first")
        b, tb, kb = self.pending("second")
        self.assertIsNone(self.s.decide_tool(tb, ka, True))
        for stream, tid, key in [(b, tb, kb), (a, ta, ka)]:
            self.assertIsNotNone(self.s.decide_tool(tid, key, True))
            self.assertEqual(list(stream)[-1]["type"], "done")
        self.assertFalse((self.project / "note.txt").exists())
        before = self.s.chat_workspace(ta)
        self.s.close()
        self.s = self.open()
        self.assertEqual(before, self.s.chat_workspace(ta))
        previews = []
        for tid, expected in [(ta, "first"), (tb, "second")]:
            self.assertEqual(self.s.read_workspace_file("note.txt", thread_id=tid)["text"], expected)
            self.assertEqual(self.s.list_workspace_files("note", thread_id=tid)["total"], 1)
            ctx = self.s._tool_context(tid)
            preview = approval_preview(ctx, "write_file", {"path": "note.txt", "content": "update"})
            previews.append(preview["sha256_before"])
        self.assertNotEqual(*previews)

    def test_unknown_and_linked_threads_do_not_fall_back(self):
        (self.project / "note.txt").write_text("shared")
        self.assertEqual(self.s.read_workspace_file("note.txt")["text"], "shared")
        for tid in ["", "chat-unknown"]:
            with self.assertRaises(AgentError):
                self.s.read_workspace_file("note.txt", thread_id=tid)
        tid = self.s._create_thread("test").id
        parent = self.root / "threads"
        parent.mkdir(exist_ok=True)
        try:
            (parent / tid).symlink_to(self.project, target_is_directory=True)
        except OSError:
            self.skipTest("directory links unavailable")
        with self.assertRaises(AgentError):
            self.s.chat_workspace(tid)
