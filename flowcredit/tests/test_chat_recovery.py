"""REFORM-01A2：Chat 的恢复与对账（单元层）。

钉死的规则：
1. 有 ``chat_tool_started``、没有 ``chat_tool_result`` 的调用，就是未完成；
2. 启动恢复把它记为 UNKNOWN，事件形状与 01A 的实时路径一致（重放读得懂）；
3. 恢复与对账都**不分发**任何工具；
4. 恢复幂等：第二次扫描不写任何东西；
5. 对账只追加，不改历史；三种事实各有约束，UNKNOWN 不自动关闭；
6. 原有哈希链校验语义不变。

真实进程中断实验在 ``test_chat_crash_recovery.py``。
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.core.contracts import AgentError  # noqa: E402

WS = "/tmp/chat-recovery-ws"


def _service(root: pathlib.Path) -> ChatService:
    workspace = root / "ws"
    workspace.mkdir(exist_ok=True)
    return ChatService(root / "chat.sqlite", None, workspace_root=workspace)


def _thread_with_open_call(service: ChatService, call_id: str = "call-1",
                           name: str = "write_file") -> str:
    thread = service._create_thread("恢复测试")
    thread = service._append(thread, "chat_user", {"id": "m-1", "text": "写个文件"})
    thread = service._append(thread, "chat_tool_started", {
        "call_id": call_id, "name": name, "arguments": "{}", "round": 1,
    })
    return thread.id


def _events(service: ChatService, thread_id: str) -> list[dict]:
    return service.store.events(thread_id)


class DiscoveryTests(unittest.TestCase):
    def test_a_started_call_with_no_result_is_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            found = service.open_tool_calls(thread_id)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["call_id"], "call-1")
            self.assertEqual(found[0]["tool"], "write_file")
            self.assertEqual(found[0]["thread_id"], thread_id)

    def test_a_finished_call_is_not_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            thread = service._load_task(thread_id)
            service._append(thread, "chat_tool_result", {
                "call_id": "call-1", "name": "write_file", "round": 1,
                "status": "ok", "result": {},
            })
            self.assertEqual(service.open_tool_calls(thread_id), [])

    def test_a_thread_with_no_tool_call_is_not_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread = service._create_thread("纯对话")
            service._append(thread, "chat_user", {"id": "m-1", "text": "hi"})
            self.assertEqual(service.open_tool_calls(thread.id), [])


class StartupRecoveryTests(unittest.TestCase):
    def test_recovery_writes_the_same_three_events_as_the_live_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            summary = service.recover_open_tool_calls()
            self.assertEqual(len(summary["recovered"]), 1)
            self.assertEqual(summary["recovered"][0]["call_id"], "call-1")

            kinds = [event["type"] for event in _events(service, thread_id)]
            self.assertIn("chat_tool_unknown", kinds)
            self.assertIn("chat_tool_result", kinds)
            self.assertIn("chat_error", kinds)
            unknown = next(event for event in _events(service, thread_id)
                           if event["type"] == "chat_tool_unknown")
            detail = unknown["payload"]["detail"]
            self.assertEqual(detail["outcome"], "unknown")
            self.assertFalse(detail["retryable"])
            self.assertTrue(detail["recovered"])
            self.assertEqual(detail["code"], "PROCESS_INTERRUPTED")
            result = next(event for event in _events(service, thread_id)
                          if event["type"] == "chat_tool_result")
            self.assertEqual(result["payload"]["detail"]["status"], "unknown")
            error = next(event for event in _events(service, thread_id)
                         if event["type"] == "chat_error")
            self.assertEqual(error["payload"]["detail"]["code"], "TOOL_OUTCOME_UNKNOWN")

    def test_recovery_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            first = service.recover_open_tool_calls()
            count_after_first = len(_events(service, thread_id))
            second = service.recover_open_tool_calls()
            self.assertEqual(len(first["recovered"]), 1)
            self.assertEqual(second["recovered"], [])
            self.assertEqual(len(_events(service, thread_id)), count_after_first,
                             "第二次恢复不得追加任何事件")
            self.assertEqual(service.open_tool_calls(thread_id), [])

    def test_recovery_never_dispatches_a_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            _thread_with_open_call(service)
            with mock.patch("flowagent.tools.registry.ToolRegistry.execute",
                            side_effect=AssertionError("恢复不得分发工具")):
                service.recover_open_tool_calls()

    def test_the_chain_still_verifies_after_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            service.recover_open_tool_calls()
            service.store.verify_chain(thread_id)   # 不改写历史，链仍然有效

    def test_recovery_survives_a_second_process_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            first = _service(root)
            thread_id = _thread_with_open_call(first)
            first.close()
            second = _service(root)
            self.addCleanup(second.close)
            self.assertEqual(len(second.open_tool_calls(thread_id)), 1,
                             "重启后必须能发现未完成的调用")
            self.assertEqual(len(second.recover_open_tool_calls()["recovered"]), 1)


class ReconciliationTests(unittest.TestCase):
    def _recovered(self, root: pathlib.Path):
        service = _service(root)
        thread_id = _thread_with_open_call(service)
        service.recover_open_tool_calls()
        return service, thread_id

    def test_not_observed_needs_named_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            with self.assertRaises(AgentError) as error:
                service.reconcile_tool_call(
                    thread_id, "call-1", side_effect="not_observed",
                    evidence={"source": "operator", "method": "log_scan", "checked": []},
                    operator="alice",
                )
            self.assertEqual(error.exception.code, "CHAT_EVIDENCE_INVALID")
            self.assertIn("log", error.exception.message)

    def test_evidence_needs_a_source_and_a_method(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            for evidence in ({}, {"source": "x"}, {"method": "y"}, "claim"):
                with self.assertRaises(AgentError):
                    service.reconcile_tool_call(
                        thread_id, "call-1", side_effect="observed",
                        evidence=evidence, operator="alice",
                    )

    def test_an_unknown_side_effect_is_recorded_but_not_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            record = service.reconcile_tool_call(
                thread_id, "call-1", side_effect="unknown",
                evidence={"source": "operator", "method": "manual"},
                operator="alice",
            )
            self.assertFalse(record["unknown_cleared"])
            self.assertTrue(record["requires_operator_review"])
            self.assertFalse(record["retry_dispatched"])
            status = service.recovery_status(thread_id)
            self.assertEqual([item["call_id"] for item in status["awaiting_operator"]],
                             ["call-1"], "UNKNOWN 不允许自动关闭")

    def test_not_observed_clears_the_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            record = service.reconcile_tool_call(
                thread_id, "call-1", side_effect="not_observed",
                evidence={"source": "git", "method": "hash compare",
                          "checked": ["workspace file hashes", "remote receipt"]},
                operator="alice",
            )
            self.assertTrue(record["unknown_cleared"])
            self.assertFalse(record["requires_operator_review"])
            self.assertEqual(service.recovery_status(thread_id)["awaiting_operator"], [])
            self.assertEqual(record["evidence"]["checked"],
                             ["workspace file hashes", "remote receipt"])

    def test_reconciliation_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            kwargs = dict(side_effect="observed",
                          evidence={"source": "s3", "method": "object listing"},
                          operator="alice")
            first = service.reconcile_tool_call(thread_id, "call-1", **kwargs)
            second = service.reconcile_tool_call(thread_id, "call-1", **kwargs)
            self.assertFalse(first["duplicate"])
            self.assertTrue(second["duplicate"])
            reconciled = [event for event in _events(service, thread_id)
                          if event["type"] == "chat_recovery_reconciled"]
            self.assertEqual(len(reconciled), 1, "重复对账不得写第二条记录")
            self.assertEqual(second["recorded_at"], first["recorded_at"])

    def test_reconciliation_never_rewrites_the_unknown_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            before = [dict(event) for event in _events(service, thread_id)
                      if event["type"] == "chat_tool_unknown"]
            service.reconcile_tool_call(
                thread_id, "call-1", side_effect="not_observed",
                evidence={"source": "fs", "method": "stat", "checked": ["path"]},
                operator="alice",
            )
            after = [dict(event) for event in _events(service, thread_id)
                     if event["type"] == "chat_tool_unknown"]
            self.assertEqual(before, after, "历史未知事件不得被覆盖")

    def test_reconciliation_records_who_when_and_where_from(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            record = service.reconcile_tool_call(
                thread_id, "call-1", side_effect="unknown",
                evidence={"source": "operator", "method": "manual"},
                operator="alice",
            )
            self.assertEqual(record["operator"], "alice")
            self.assertTrue(record["recorded_at"].endswith("+00:00"))
            self.assertEqual(record["evidence"]["source"], "operator")
            self.assertEqual(record["tool"], "write_file")
            # An attestation is recorded as an attestation, never as a
            # verified fact: nothing in this runtime checks the claim.
            self.assertEqual(record["actor_kind"], "operator")
            self.assertEqual(record["trust_level"], "operator_attestation")
            self.assertEqual(record["operator_auth"], "unknown")

    def test_recovery_events_are_marked_as_system_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            service.recover_open_tool_calls()
            unknown = next(event["payload"]["detail"]
                           for event in _events(service, thread_id)
                           if event["type"] == "chat_tool_unknown")
            error = next(event["payload"]["detail"]
                         for event in _events(service, thread_id)
                         if event["type"] == "chat_error")
            self.assertEqual(unknown["actor_kind"], "system")
            self.assertEqual(error["actor_kind"], "system")

    def _recovered_call(self, service):
        thread_id = _thread_with_open_call(service)
        service.recover_open_tool_calls()
        return thread_id

    def test_a_different_side_effect_is_a_conflict_not_a_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = self._recovered_call(service)
            service.reconcile_tool_call(
                thread_id, "call-1", side_effect="not_observed",
                evidence={"source": "git", "method": "hash", "checked": ["hashes"]},
                operator="alice",
            )
            with self.assertRaises(AgentError) as error:
                service.reconcile_tool_call(
                    thread_id, "call-1", side_effect="observed",
                    evidence={"source": "git", "method": "hash", "checked": ["hashes"]},
                    operator="alice",
                )
            self.assertEqual(error.exception.code, "CHAT_RECONCILIATION_CONFLICT")
            records = [event for event in _events(service, thread_id)
                       if event["type"] == "chat_recovery_reconciled"]
            self.assertEqual(len(records), 1, "冲突不得追加记录")
            service.store.verify_chain(thread_id)

    def test_the_same_side_effect_with_different_evidence_is_a_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = self._recovered_call(service)
            service.reconcile_tool_call(
                thread_id, "call-1", side_effect="not_observed",
                evidence={"source": "git", "method": "hash", "checked": ["hashes"]},
                operator="alice",
            )
            with self.assertRaises(AgentError) as error:
                service.reconcile_tool_call(
                    thread_id, "call-1", side_effect="not_observed",
                    evidence={"source": "git", "method": "hash", "checked": ["a different check"]},
                    operator="alice",
                )
            self.assertEqual(error.exception.code, "CHAT_RECONCILIATION_CONFLICT")

    def test_an_identical_repeat_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = self._recovered_call(service)
            kwargs = dict(side_effect="not_observed",
                          evidence={"source": "git", "method": "hash",
                                    "checked": ["hashes"]},
                          operator="alice")
            first = service.reconcile_tool_call(thread_id, "call-1", **kwargs)
            second = service.reconcile_tool_call(thread_id, "call-1", **kwargs)
            self.assertFalse(first["duplicate"])
            self.assertTrue(second["duplicate"])
            self.assertEqual(len([event for event in _events(service, thread_id)
                                  if event["type"] == "chat_recovery_reconciled"]), 1)

    def test_reconciling_an_unknown_call_id_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, thread_id = self._recovered(pathlib.Path(tmp))
            self.addCleanup(service.close)
            with self.assertRaises(AgentError) as error:
                service.reconcile_tool_call(
                    thread_id, "no-such-call", side_effect="observed",
                    evidence={"source": "x", "method": "y"}, operator="alice",
                )
            self.assertEqual(error.exception.code, "CHAT_CALL_NOT_FOUND")


class ConcurrentConflictingReconciliationTests(unittest.TestCase):
    """两个独立服务并发提交相反结论：只留一条，另一条明确被拒。"""

    def test_concurrent_conflicting_findings_keep_exactly_one(self) -> None:
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            setup = _service(root)
            thread_id = _thread_with_open_call(setup)
            setup.recover_open_tool_calls()
            setup.close()
            first = _service(root)
            second = _service(root)
            self.addCleanup(first.close)
            self.addCleanup(second.close)
            outcomes: dict[str, object] = {}

            def submit(name: str, service: ChatService, side_effect: str) -> None:
                try:
                    outcomes[name] = service.reconcile_tool_call(
                        thread_id, "call-1", side_effect=side_effect,
                        evidence={"source": "s", "method": "m", "checked": ["c"]},
                        operator=name,
                    )
                except AgentError as error:
                    outcomes[name] = error

            workers = [
                threading.Thread(target=submit, args=("a", first, "observed")),
                threading.Thread(target=submit, args=("b", second, "not_observed")),
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(30)

            errors = [value for value in outcomes.values() if isinstance(value, AgentError)]
            self.assertEqual(len(errors), 1, outcomes)
            self.assertEqual(errors[0].code, "CHAT_RECONCILIATION_CONFLICT")
            records = [event for event in first.store.events(thread_id)
                       if event["type"] == "chat_recovery_reconciled"]
            self.assertEqual(len(records), 1, "并发冲突只能留一条记录")
            first.store.verify_chain(thread_id)


class ReconciliationOnAnOpenCallTests(unittest.TestCase):
    """对账先于重启到达：先按 UNKNOWN 关闭，再落对账——链上不得自相矛盾。"""

    def test_reconciling_an_open_call_closes_it_as_unknown_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _service(pathlib.Path(tmp))
            self.addCleanup(service.close)
            thread_id = _thread_with_open_call(service)
            record = service.reconcile_tool_call(
                thread_id, "call-1", side_effect="observed",
                evidence={"source": "ledger", "method": "line count"},
                operator="alice",
            )
            kinds = [event["type"] for event in _events(service, thread_id)]
            self.assertLess(kinds.index("chat_tool_unknown"),
                            kinds.index("chat_recovery_reconciled"))
            self.assertEqual(kinds.count("chat_tool_result"), 1)
            self.assertEqual(service.open_tool_calls(thread_id), [])
            self.assertTrue(record["unknown_cleared"])
            service.store.verify_chain(thread_id)


if __name__ == "__main__":
    unittest.main()