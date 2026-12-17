"""REFORM-01A2-FINAL §4：GovChat 的真实进程中断与恢复。

治理 Chat 与主 Chat 共用同一个 ChatService 循环与同一条链，但工具集不同
（只读治理检索）。这里用真实子进程 + SIGKILL 验证：它的恢复不走另一套规则。
"""

from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "gov_chat_crash_child.py"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import AgentError  # noqa: E402
from gov_chat import GovChatService  # noqa: E402


class GovChatCrashTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = pathlib.Path(self._tmp.name)
        self.db = root / "governance-chat.sqlite"
        self.ledger = root / "ledger.log"
        self.marker = root / "marker"

    def _crash(self) -> str:
        proc = subprocess.Popen(
            [sys.executable, str(FIXTURE), str(self.db), str(self.ledger),
             str(self.marker)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.marker.exists():
                break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        if not self.marker.exists():
            out, err = proc.communicate(timeout=10)
            raise AssertionError(f"gov child never reached the crash point: {out}\n{err}")
        os.kill(proc.pid, signal.SIGKILL)
        proc.communicate(timeout=10)
        service = self._service()
        try:
            ids = service.store.ids("chat-")
            self.assertEqual(len(ids), 1, ids)
            return ids[0]
        finally:
            service.close()

    def _service(self) -> GovChatService:
        return GovChatService(self.db, None, None, policy_root=None)

    def _events(self, service: GovChatService, thread_id: str) -> list[dict]:
        return service.store.events(thread_id)

    def _lines(self) -> int:
        return len(self.ledger.read_text(encoding="utf-8").splitlines())

    def test_crash_between_effect_and_result_recovers_as_unknown_without_replay(self) -> None:
        thread_id = self._crash()
        self.assertEqual(self._lines(), 1, "副作用真的发生了")

        service = self._service()
        self.addCleanup(service.close)
        self.assertEqual(len(service.open_tool_calls(thread_id)), 1)
        summary = service.recover_open_tool_calls()
        self.assertEqual(len(summary["recovered"]), 1)

        kinds = [event["type"] for event in self._events(service, thread_id)]
        self.assertIn("chat_tool_unknown", kinds)
        self.assertIn("chat_tool_result", kinds)
        self.assertIn("chat_error", kinds)
        unknown = next(event["payload"]["detail"]
                       for event in self._events(service, thread_id)
                       if event["type"] == "chat_tool_unknown")
        self.assertEqual(unknown["outcome"], "unknown")
        self.assertEqual(unknown["actor_kind"], "system")
        self.assertEqual(self._lines(), 1, "恢复不得重发")
        service.store.verify_chain(thread_id)
        self.assertEqual(service.recover_open_tool_calls()["recovered"], [],
                         "再次恢复必须幂等")

    def test_gov_chat_reconciliation_uses_the_same_evidence_rules(self) -> None:
        thread_id = self._crash()
        service = self._service()
        self.addCleanup(service.close)
        service.recover_open_tool_calls()
        call = next(event["payload"]["detail"]
                    for event in self._events(service, thread_id)
                    if event["type"] == "chat_tool_unknown")["call_id"]

        with self.assertRaises(AgentError) as error:
            service.reconcile_tool_call(
                thread_id, call, side_effect="not_observed",
                evidence={"source": "operator", "method": "log_scan", "checked": []},
                operator="alice",
            )
        self.assertEqual(error.exception.code, "CHAT_EVIDENCE_INVALID")

        record = service.reconcile_tool_call(
            thread_id, call, side_effect="observed",
            evidence={"source": "ledger", "method": "line count",
                      "checked": ["effects ledger"]},
            operator="alice", auth="token",
        )
        self.assertEqual(record["operator"], "alice")
        self.assertEqual(record["operator_auth"], "token")
        self.assertEqual(record["actor_kind"], "operator")
        self.assertEqual(record["trust_level"], "operator_attestation")
        self.assertFalse(record["retry_dispatched"])
        self.assertEqual(self._lines(), 1)

        with self.assertRaises(AgentError) as conflict:
            service.reconcile_tool_call(
                thread_id, call, side_effect="not_observed",
                evidence={"source": "ledger", "method": "line count",
                          "checked": ["effects ledger"]},
                operator="alice", auth="token",
            )
        self.assertEqual(conflict.exception.code, "CHAT_RECONCILIATION_CONFLICT")
        service.store.verify_chain(thread_id)


if __name__ == "__main__":
    unittest.main()