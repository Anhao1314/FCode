"""REFORM-01A2 §5：真实进程中断下的 Chat 恢复。

这里没有"用异常模拟崩溃"：每个用例都启动一个**独立子进程**，让它在真实
代码路径的指定位置停下来（写一个标记文件后阻塞），父进程再 ``SIGKILL`` 它。
没有 finally、没有 flush、没有清理。

随后父进程用真实 ``ChatService`` 打开同一个 SQLite 文件，执行启动恢复，
并核对：链上的事件、真实副作用次数、是否重发、是否幂等、链是否仍然有效。
"""

from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "chat_crash_child.py"
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402


class CrashCase:
    """One isolated directory: db, workspace, ledger, marker."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.db = root / "chat.sqlite"
        self.ws = root / "ws"
        self.ws.mkdir(exist_ok=True)
        self.ledger = root / "ledger.log"
        self.marker = root / "marker"

    def spawn(self, mode: str, *, thread_id: str = "", call_id: str = "") -> tuple[str, str]:
        proc = subprocess.Popen(
            [sys.executable, str(FIXTURE),
             "--db", str(self.db), "--ws", str(self.ws),
             "--ledger", str(self.ledger), "--marker", str(self.marker),
             "--mode", mode, "--thread-id", thread_id, "--call-id", call_id],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        if mode == "before_start":
            out, err = proc.communicate(timeout=60)
            return out, err
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.marker.exists():
                break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        if not self.marker.exists():
            out, err = proc.communicate(timeout=10)
            raise AssertionError(f"child never reached {mode}: {out}\n{err}")
        os.kill(proc.pid, signal.SIGKILL)
        out, err = proc.communicate(timeout=10)
        return out, err

    def ledger_lines(self) -> int:
        return len(self.ledger.read_text(encoding="utf-8").splitlines()) if self.ledger.exists() else 0

    def service(self) -> ChatService:
        return ChatService(self.db, None, workspace_root=self.ws)

    def thread_id(self) -> str:
        service = self.service()
        try:
            ids = service.store.ids("chat-")
            assert len(ids) == 1, ids
            return ids[0]
        finally:
            service.close()


def _events(service: ChatService, thread_id: str) -> list[dict]:
    return service.store.events(thread_id)


def _count(service: ChatService, thread_id: str, kind: str) -> int:
    return sum(1 for event in _events(service, thread_id) if event["type"] == kind)


class RealInterruptionTests(unittest.TestCase):
    def _case(self) -> CrashCase:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return CrashCase(pathlib.Path(tmp.name))

    def test_01_crash_before_the_call_is_recorded_leaves_nothing_to_recover(self) -> None:
        case = self._case()
        case.spawn("before_start")
        service = case.service()
        self.addCleanup(service.close)
        self.assertEqual(service.store.ids("chat-"), [])
        self.assertEqual(service.recover_open_tool_calls()["recovered"], [])

    def test_02_crash_after_start_before_dispatch(self) -> None:
        case = self._case()
        case.spawn("start_before_dispatch")
        thread_id = case.thread_id()
        service = case.service()
        self.addCleanup(service.close)
        self.assertEqual(_count(service, thread_id, "chat_tool_started"), 1)
        self.assertEqual(_count(service, thread_id, "chat_tool_result"), 0)
        self.assertEqual(len(service.open_tool_calls(thread_id)), 1)
        self.assertEqual(case.ledger_lines(), 0)

        summary = service.recover_open_tool_calls()
        self.assertEqual(len(summary["recovered"]), 1)
        self.assertEqual(_count(service, thread_id, "chat_tool_unknown"), 1)
        self.assertEqual(_count(service, thread_id, "chat_tool_result"), 1)
        self.assertEqual(_count(service, thread_id, "chat_error"), 1)
        service.store.verify_chain(thread_id)
        self.assertEqual(case.ledger_lines(), 0, "恢复不得产生副作用")

    def test_03_crash_after_dispatch_without_effect_is_still_unknown(self) -> None:
        """没有结果记录不等于没有执行——保守记为 UNKNOWN。"""
        case = self._case()
        case.spawn("dispatched_no_effect")
        thread_id = case.thread_id()
        service = case.service()
        self.addCleanup(service.close)
        self.assertEqual(case.ledger_lines(), 0)
        service.recover_open_tool_calls()
        self.assertEqual(_count(service, thread_id, "chat_tool_unknown"), 1)
        detail = next(event["payload"]["detail"] for event in _events(service, thread_id)
                      if event["type"] == "chat_tool_unknown")
        self.assertEqual(detail["outcome"], "unknown")
        self.assertFalse(detail["retryable"])

    def test_04_crash_after_the_effect_before_the_result(self) -> None:
        case = self._case()
        case.spawn("effect_before_result")
        thread_id = case.thread_id()
        self.assertEqual(case.ledger_lines(), 1, "副作用真的发生了")
        service = case.service()
        self.addCleanup(service.close)
        service.recover_open_tool_calls()
        self.assertEqual(case.ledger_lines(), 1, "恢复不得重发，副作用仍是一次")
        self.assertEqual(_count(service, thread_id, "chat_tool_unknown"), 1)
        service.store.verify_chain(thread_id)

    def test_05_recovery_is_idempotent_across_restarts(self) -> None:
        case = self._case()
        case.spawn("effect_before_result")
        thread_id = case.thread_id()
        first = case.service()
        first.recover_open_tool_calls()
        first.close()
        second = case.service()
        self.addCleanup(second.close)
        self.assertEqual(second.recover_open_tool_calls()["recovered"], [])
        self.assertEqual(_count(second, thread_id, "chat_tool_unknown"), 1,
                         "再次启动不得写第二条未知记录")
        self.assertEqual(case.ledger_lines(), 1)

    def test_06_operator_reconciliation_after_restart(self) -> None:
        case = self._case()
        case.spawn("effect_before_result")
        thread_id = case.thread_id()
        service = case.service()
        self.addCleanup(service.close)
        service.recover_open_tool_calls()
        call_id = service.open_tool_calls(thread_id)
        # recovered calls are terminal; get the call id from the unknown event
        unknown = next(event["payload"]["detail"] for event in _events(service, thread_id)
                       if event["type"] == "chat_tool_unknown")
        record = service.reconcile_tool_call(
            thread_id, unknown["call_id"], side_effect="observed",
            evidence={"source": "ledger", "method": "line count",
                      "checked": ["effects ledger"], "detail": {"lines": 1}},
            operator="alice",
        )
        self.assertEqual(record["side_effect"], "observed")
        self.assertTrue(record["requires_operator_review"])
        self.assertTrue(record["unknown_cleared"])
        self.assertEqual(case.ledger_lines(), 1, "对账不得重发")

    def test_07_two_concurrent_recovery_passes_write_one_record(self) -> None:
        case = self._case()
        case.spawn("effect_before_result")
        thread_id = case.thread_id()
        first = case.service()
        second = case.service()
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        errors: list[BaseException] = []

        def run(service: ChatService) -> None:
            try:
                service.recover_open_tool_calls()
            except BaseException as error:  # noqa: BLE001 - surfaced below
                errors.append(error)

        threads = [threading.Thread(target=run, args=(service,)) for service in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(_count(first, thread_id, "chat_tool_unknown"), 1,
                         "并发恢复只能产生一条未知记录")
        self.assertEqual(_count(first, thread_id, "chat_tool_result"), 1)
        first.store.verify_chain(thread_id)

    def test_08_reconciliation_submission_killed_inside_the_write(self) -> None:
        """对账提交在链写入中被杀：不得留下半条记录；之后重试成功。"""
        case = self._case()
        case.spawn("effect_before_result")
        thread_id = case.thread_id()
        service = case.service()
        service.recover_open_tool_calls()
        unknown = next(event["payload"]["detail"] for event in _events(service, thread_id)
                       if event["type"] == "chat_tool_unknown")
        service.close()

        case.marker.unlink(missing_ok=True)
        case.spawn("reconcile_in_write", thread_id=thread_id,
                   call_id=unknown["call_id"])

        after = case.service()
        self.addCleanup(after.close)
        self.assertEqual(_count(after, thread_id, "chat_recovery_reconciled"), 0,
                         "被杀的对账不得留下记录")
        after.store.verify_chain(thread_id)
        record = after.reconcile_tool_call(
            thread_id, unknown["call_id"], side_effect="not_observed",
            evidence={"source": "operator", "method": "manual",
                      "checked": ["workspace file hashes"]},
            operator="alice",
        )
        self.assertTrue(record["unknown_cleared"])
        self.assertEqual(_count(after, thread_id, "chat_recovery_reconciled"), 1)
        self.assertEqual(case.ledger_lines(), 1)


if __name__ == "__main__":
    unittest.main()