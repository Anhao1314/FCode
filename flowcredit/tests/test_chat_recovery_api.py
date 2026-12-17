"""REFORM-01A2：产品入口的恢复与对账（真实服务器进程）。

单元测试证明规则；这里证明**重启**真的触发恢复，且操作员入口可用：

* 服务启动时，``console_manager`` 构造 ChatService 后执行恢复；
* ``GET /api/chat/recovery`` 只读地列出待对账项；
* ``POST /api/chat/threads/<id>/tool-recovery`` 记录三种事实之一；
* 证据不足的 ``not_observed`` 被拒绝；重复提交幂等。
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from flowagent.chat import ChatService  # noqa: E402
from server_harness import ConsoleServer  # noqa: E402


def _post(base: str, path: str, payload: dict,
          headers: dict | None = None) -> tuple[int, dict]:
    merged = {"Content-Type": "application/json"}
    merged.update(headers or {})
    request = urllib.request.Request(
        base + path, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers=merged,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def _get(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=10) as response:
        return json.loads(response.read())


class ChatRecoveryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(cls._tmp.name)
        cls.root = root
        cls.db = root / "chat.sqlite"
        # Seed a thread that died mid-call, then boot the product server.
        service = ChatService(cls.db, None, workspace_root=root)
        thread = service._create_thread("崩溃现场")
        thread = service._append(thread, "chat_user", {"id": "m-1", "text": "写文件"})
        thread = service._append(thread, "chat_tool_started", {
            "call_id": "call-crash", "name": "write_file",
            "arguments": "{}", "round": 1,
        })
        cls.thread_id = thread.id
        service.close()

        # Same shape for the governance chat: its own database, its own thread.
        sys.path.insert(0, str(ROOT / "viewer"))
        from gov_chat import GovChatService

        gov_service = GovChatService(root / "governance-chat.sqlite", None, None,
                                     policy_root=None)
        gov_thread = gov_service._create_thread("治理崩溃现场")
        gov_thread = gov_service._append(gov_thread, "chat_user",
                                         {"id": "m-1", "text": "查一下"})
        gov_thread = gov_service._append(gov_thread, "chat_tool_started", {
            "call_id": "gov-call-crash", "name": "gov_query",
            "arguments": "{}", "round": 1,
        })
        cls.gov_thread_id = gov_thread.id
        gov_service.close()

        cls.server = ConsoleServer(runs_dir=root / "runs", config_dir=root / "config",
                                   extra_args=["--repo", str(ROOT)])
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)
        cls.base = f"http://127.0.0.1:{cls.server.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_01_startup_recovery_closed_the_interrupted_call(self) -> None:
        status = _get(self.base, "/api/chat/recovery")
        self.assertEqual(status["open"], [],
                         "服务重启后不应留下未完成的调用")
        self.assertEqual([item["call_id"] for item in status["awaiting_operator"]],
                         ["call-crash"])
        chain = ChatService(self.db, None, workspace_root=self.root)
        try:
            kinds = [event["type"] for event in chain.store.events(self.thread_id)]
            chain.store.verify_chain(self.thread_id)
        finally:
            chain.close()
        self.assertIn("chat_tool_unknown", kinds)
        self.assertIn("chat_tool_result", kinds)

    def test_02_not_observed_without_named_checks_is_refused(self) -> None:
        status, body = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
            {"callId": "call-crash", "sideEffect": "not_observed",
             "evidence": {"source": "operator", "method": "log_scan", "checked": []}},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body.get("code"), "CHAT_EVIDENCE_INVALID")

    def test_03_operator_records_evidence_and_repeat_is_idempotent(self) -> None:
        payload = {
            "callId": "call-crash", "sideEffect": "not_observed",
            "evidence": {"source": "git", "method": "hash compare",
                         "checked": ["workspace file hashes"]},
            "operator": "alice",
        }
        status, body = _post(self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
                             payload)
        self.assertEqual(status, 200, body)
        record = body["record"]
        self.assertTrue(record["unknown_cleared"])
        self.assertFalse(record["retry_dispatched"])
        # The body said "alice"; the server did not believe it.
        self.assertEqual(record["operator"], "console-operator")
        self.assertEqual(record["operator_auth"], "open-loopback")
        self.assertEqual(record["actor_kind"], "operator")
        self.assertEqual(record["trust_level"], "operator_attestation")

        again_status, again = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery", payload)
        self.assertEqual(again_status, 200)
        self.assertTrue(again["record"]["duplicate"], "重复提交必须幂等")

        status_now = _get(self.base, "/api/chat/recovery")
        self.assertEqual(status_now["awaiting_operator"], [])

    def test_03b_a_conflicting_finding_is_refused_with_409(self) -> None:
        status, body = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
            {"callId": "call-crash", "sideEffect": "observed",
             "evidence": {"source": "ledger", "method": "line count"}},
        )
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "CHAT_RECONCILIATION_CONFLICT")
        chain = ChatService(self.db, None, workspace_root=self.root)
        try:
            reconciled = [event for event in chain.store.events(self.thread_id)
                          if event["type"] == "chat_recovery_reconciled"]
        finally:
            chain.close()
        self.assertEqual(len(reconciled), 1, "冲突不得追加第二条记录")

    def test_05_gov_chat_recovery_ran_on_startup(self) -> None:
        service = self._gov_service()
        try:
            self.assertEqual(service.open_tool_calls(self.gov_thread_id), [])
            kinds = [event["type"] for event in service.store.events(self.gov_thread_id)]
            service.store.verify_chain(self.gov_thread_id)
        finally:
            service.close()
        self.assertIn("chat_tool_unknown", kinds)

    def test_06_gov_chat_reconciliation_obeys_the_same_identity_and_evidence_rules(self) -> None:
        base = f"/api/gov/chat/threads/{self.gov_thread_id}/tool-recovery"
        status, body = _post(
            self.base, base,
            {"callId": "gov-call-crash", "sideEffect": "not_observed",
             "evidence": {"source": "operator", "method": "log_scan", "checked": []}},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body.get("code"), "CHAT_EVIDENCE_INVALID")

        status, body = _post(
            self.base, base,
            {"callId": "gov-call-crash", "sideEffect": "not_observed",
             "evidence": {"source": "git", "method": "hash",
                          "checked": ["workspace hashes"]},
             "operator": "mallory"},
        )
        self.assertEqual(status, 200, body)
        record = body["record"]
        self.assertEqual(record["operator"], "console-operator", "请求正文不能命名操作员")
        self.assertEqual(record["operator_auth"], "open-loopback")
        self.assertEqual(record["trust_level"], "operator_attestation")

        status, body = _post(
            self.base, base,
            {"callId": "gov-call-crash", "sideEffect": "observed",
             "evidence": {"source": "git", "method": "hash",
                          "checked": ["workspace hashes"]}},
        )
        self.assertEqual(status, 409, body)
        self.assertEqual(body.get("code"), "CHAT_RECONCILIATION_CONFLICT")

    def _gov_service(self):
        from gov_chat import GovChatService

        return GovChatService(self.root / "governance-chat.sqlite", None, None,
                              policy_root=None)

    def test_04_unknown_call_id_is_a_404(self) -> None:
        status, body = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
            {"callId": "no-such-call", "sideEffect": "observed",
             "evidence": {"source": "x", "method": "y"}},
        )
        self.assertEqual(status, 404)
        self.assertEqual(body.get("code"), "CHAT_CALL_NOT_FOUND")


class TokenModeIdentityTests(unittest.TestCase):
    """桌面 token 模式：没有凭据的对账请求在到达处理器之前就被拒绝。"""

    TOKEN = "test-token-0123456789"

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(cls._tmp.name)
        cls.root = root
        cls.db = root / "chat.sqlite"
        service = ChatService(cls.db, None, workspace_root=root)
        thread = service._create_thread("token 模式")
        thread = service._append(thread, "chat_user", {"id": "m-1", "text": "x"})
        thread = service._append(thread, "chat_tool_started", {
            "call_id": "call-token", "name": "write_file",
            "arguments": "{}", "round": 1,
        })
        cls.thread_id = thread.id
        service.close()

        cls.server = ConsoleServer(
            runs_dir=root / "runs", config_dir=root / "config",
            token=cls.TOKEN,
        )
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)
        cls.base = f"http://127.0.0.1:{cls.server.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_01_without_credentials_the_request_is_unauthorized(self) -> None:
        status, _body = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
            {"callId": "call-token", "sideEffect": "observed",
             "evidence": {"source": "x", "method": "y"}},
        )
        self.assertEqual(status, 401)

    def test_02_with_the_token_the_operator_auth_is_recorded(self) -> None:
        status, body = _post(
            self.base, f"/api/chat/threads/{self.thread_id}/tool-recovery",
            {"callId": "call-token", "sideEffect": "observed",
             "evidence": {"source": "ledger", "method": "line count"}},
            headers={"Authorization": f"Bearer {self.TOKEN}"},
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["record"]["operator_auth"], "token")
        self.assertEqual(body["record"]["operator"], "console-operator")
        self.assertEqual(body["record"]["trust_level"], "operator_attestation")


if __name__ == "__main__":
    unittest.main()