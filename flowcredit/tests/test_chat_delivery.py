"""DELIVERY-03: Chat owns durable, isolated, replayable file deliveries."""
from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.pacing import reset  # noqa: E402


class ChatDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        patcher = mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_DELAY": "0"}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        reset()
        self.addCleanup(reset)

    def service(self) -> ChatService:
        service = ChatService(
            self.root / "chat.sqlite",
            workspace_root=self.root / "project",
            workspaces_root=self.root / "chat-workspaces",
        )
        self.addCleanup(service.close)
        return service

    def test_threads_have_distinct_persistent_workspaces(self) -> None:
        service = self.service()
        first = list(service.send(thread_id=None, text="first", model="mock"))[0]["thread_id"]
        second = list(service.send(thread_id=None, text="second", model="mock"))[0]["thread_id"]
        self.assertNotEqual(service.chat_workspace(first), service.chat_workspace(second))
        self.assertEqual(service.chat_workspace(first), service.chat_workspace(first))
        self.assertTrue((self.root / "chat-workspaces" / first / "workspace").is_dir())


if __name__ == "__main__":
    unittest.main()
