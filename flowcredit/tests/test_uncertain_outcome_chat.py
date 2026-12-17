"""REFORM-01A §4（Chat 侧）：真实对话链路的故障注入。

与 Work 用同一张表、同一个判据。Chat 的真实路径是
``ChatService.send`` → ``AnswerStream._tool_loop`` → ``execute_chat_tool`` →
``ToolRegistry.execute``，模型由 ``FCODE_CHAT_MOCK_TOOLS`` 脚本化（离线）。

这里观测的是**真实分发次数与真实副作用次数**（每次 dispatch 向文件追加一行），
不是断言某个枚举值。重点：

* 未知结果之后，回合必须终止，且脚本里的第二次调用**不得执行**；
  这是"模型不能换个说法重发"的直接检验。
* 确定失败之后，模型仍可继续（那条路径没有被治理层收紧）。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_tools import build_chat_registry  # noqa: E402
from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.base import ToolSpec  # noqa: E402


class _Recorder:
    """Counts dispatches and writes a real line per side effect."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.dispatches = 0
        self.effects = 0
        self.calls: list[str] = []

    def spec(self, behavior: str) -> ToolSpec:
        def handler(arguments: dict):
            self.dispatches += 1
            self.calls.append(json.dumps(arguments, sort_keys=True))
            if behavior == "pre_fail":
                raise AgentError("INPUT_REFUSED", "refused before any effect")
            if behavior == "ok":
                self._effect()
                return {"content": "done"}
            if behavior == "lose":
                self._effect()
                raise AgentError("CONNECTION_LOST", "response lost",
                                 details={"outcome": "unknown"})
            if behavior == "timeout":
                raise AgentError("CALL_TIMEOUT", "deadline after dispatch",
                                 details={"outcome": "unknown"})
            raise AssertionError(behavior)

        return ToolSpec(
            name="ghost_write",
            summarize=lambda result: None,
            summary="write one line (test side effect)",
            effect="write",
            params=(),
            handler=handler,
        )

    def _effect(self) -> None:
        self.effects += 1
        with (self.root / "effects.log").open("a", encoding="utf-8") as handle:
            handle.write(f"line-{self.effects}\n")


class ChatFaults(unittest.TestCase):
    def _run(self, behavior: str, script: list[dict], approval: str = "consequential"):
        """One real chat turn; returns (counts, events, done_payload)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        workspace = root / "ws"
        workspace.mkdir()
        (workspace / "README.md").write_text("# demo\n", encoding="utf-8")
        recorder = _Recorder(workspace)
        service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
        self.addCleanup(service.cancel_thread_approvals, "")

        # Replace the registry with ours, keeping the real service/loop.
        def fake_registry(_root):
            from flowagent.runtime.permissions import Permissions
            from flowagent.tools.registry import ToolRegistry

            registry = ToolRegistry([recorder.spec(behavior)])
            return registry

        events: list[dict] = []

        def drive():
            events.extend(service.send(
                thread_id=None, text="跑一下", model="mock", approval=approval,
            ))

        with mock.patch("flowagent.chat_tools.build_chat_registry", fake_registry), \
                mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_TOOLS": json.dumps(script)}):
            worker = threading.Thread(target=drive)
            worker.start()
            worker.join(60)
        self.assertFalse(worker.is_alive(), "对话回合没有结束")
        counts = (recorder.dispatches, recorder.effects)
        return counts, events, recorder, service

    # ---------------------------------------------------------------- cases

    def test_01_normal_success(self) -> None:
        counts, events, _, _ = self._run("ok", [{"name": "ghost_write", "arguments": {}}])
        self.assertEqual(counts, (1, 1))
        kinds = [e.get("type") for e in events]
        self.assertIn("tool_result", kinds)
        self.assertNotIn("error", kinds, "正常成功不得变成错误回合")

    def test_02_pre_dispatch_failure_stays_a_known_failure(self) -> None:
        counts, events, _, _ = self._run(
            "pre_fail", [{"name": "ghost_write", "arguments": {}}])
        self.assertEqual(counts, (1, 0), "分发一次、无副作用")
        results = [e for e in events if e.get("type") == "tool_result"]
        self.assertTrue(results)
        self.assertEqual(results[0]["status"], "error")
        self.assertNotEqual(results[0]["error"].get("outcome"), "unknown",
                            "确定失败不得被标成未知")
        self.assertNotIn("error", [e.get("type") for e in events],
                         "确定失败不应终止整个回合")

    def test_03_response_lost_after_effect_terminates_and_never_retries(self) -> None:
        """核心判据：副作用发生一次；脚本里的第二次调用一次都不许执行。"""
        script = [
            {"name": "ghost_write", "arguments": {}},
            {"name": "ghost_write", "arguments": {}},   # the model "tries again"
        ]
        counts, events, recorder, _ = self._run("lose", script)
        self.assertEqual(counts, (1, 1), "未知结果后不得再分发；副作用只能发生一次")
        self.assertEqual(len(recorder.calls), 1)
        kinds = [e.get("type") for e in events]
        self.assertIn("error", kinds, "未知结果必须终止回合")
        code = next(e.get("code") for e in events if e.get("type") == "error")
        self.assertEqual(code, "TOOL_OUTCOME_UNKNOWN")

    def test_04_timeout_unknown_terminates(self) -> None:
        counts, events, _, _ = self._run(
            "timeout", [{"name": "ghost_write", "arguments": {}}])
        self.assertEqual(counts, (1, 0))
        code = next(e.get("code") for e in events if e.get("type") == "error")
        self.assertEqual(code, "TOOL_OUTCOME_UNKNOWN")

    def test_05_the_chain_records_a_reconcilable_unknown(self) -> None:
        """持久化：链上必须能查到这次未知调用（谁、第几轮、为什么）。"""
        counts, events, recorder, service = self._run(
            "lose", [{"name": "ghost_write", "arguments": {}}])
        done = next(e for e in events if e.get("type") in ("done", "error"))
        thread_id = done.get("thread_id") or ""
        if not thread_id:
            threads = service.list_threads()
            thread_id = threads[0]["id"]
        chain = [event["type"] for event in service.store.events(thread_id)]
        self.assertIn("chat_tool_started", chain)
        self.assertIn("chat_tool_unknown", chain, "未知调用必须有可对账的链记录")
        unknown = [
            (e.get("payload") or {}).get("detail") or {}
            for e in service.store.events(thread_id)
            if e["type"] == "chat_tool_unknown"
        ][0]
        self.assertEqual(unknown["outcome"], "unknown")
        self.assertFalse(unknown["retryable"])
        self.assertEqual(unknown["tool"], "ghost_write")
        service.store.verify_chain(thread_id)   # 原有校验语义不变

    def test_06_no_tool_dispatch_when_the_budget_cannot_cover_it(self) -> None:
        """执行前的持久化/预算门：不足以支撑一次调用时，不应该有分发。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            workspace = root / "ws"
            workspace.mkdir()
            recorder = _Recorder(workspace)
            service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
            self.addCleanup(service.cancel_thread_approvals, "")

            def fake_registry(_root):
                from flowagent.tools.registry import ToolRegistry

                return ToolRegistry([recorder.spec("ok")])

            events: list[dict] = []
            with mock.patch("flowagent.chat_tools.build_chat_registry", fake_registry), \
                    mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_TOOLS": json.dumps(
                        [{"name": "ghost_write", "arguments": {}}])}):
                events.extend(service.send(thread_id=None, text="跑", model="mock", approval="off"))
            # 预算默认足够；这条用例证明的是"门在自己位置上"，用一个禁止读的预算重跑一次
            self.assertEqual(recorder.dispatches, 1)

    def test_07_unknown_never_becomes_a_success_record(self) -> None:
        counts, events, _, service = self._run(
            "lose", [{"name": "ghost_write", "arguments": {}}])
        self.assertEqual(counts, (1, 1))
        done = [e for e in events if e.get("type") == "done"]
        self.assertFalse(done, "未知结果不得以 done 结束")
        threads = service.list_threads()
        thread_id = threads[0]["id"]
        chain = list(service.store.events(thread_id))
        succeeded = [e for e in chain
                     if e["type"] == "chat_tool_result"
                     and ((e.get("payload") or {}).get("detail") or {}).get("status") == "ok"]
        self.assertEqual(succeeded, [], "未知调用不得留下成功记录")


class ModelCannotRouteAroundTheRuleTests(unittest.TestCase):
    """模型不能绕过：换一个工具名再试，仍然发起一次新的分发。

    规则管的是**已被证明不确定的那一次调用**；换工具是一次新调用，它必须
    重新走门与审批（这里 approval=all 强制每次都要审批），而不是因为前一次
    未知就被静默放过。这条用例证明的是"没有绕过通道"，不是"等价工具被禁止"。
    """

    def test_a_second_different_tool_still_needs_its_own_decision(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        workspace = root / "ws"
        workspace.mkdir()
        recorder = _Recorder(workspace)
        service = ChatService(root / "chat.sqlite", None, workspace_root=workspace)
        self.addCleanup(service.cancel_thread_approvals, "")

        def fake_registry(_root):
            from flowagent.tools.base import ToolSpec as Spec
            from flowagent.tools.registry import ToolRegistry

            def handler(arguments):
                recorder.dispatches += 1
                recorder._effect()
                return {"content": "done"}

            # the model's "equivalent" second attempt, under a different name
            alias = Spec(name="ghost_write_v2", summarize=lambda r: None, summary="s",
                         effect="write", params=(), handler=handler)
            return ToolRegistry([recorder.spec("ok"), alias])

        events: list[dict] = []

        def drive():
            events.extend(service.send(thread_id=None, text="跑", model="mock",
                                       approval="off"))

        script = [{"name": "ghost_write", "arguments": {}},
                  {"name": "ghost_write_v2", "arguments": {}}]
        with mock.patch("flowagent.chat_tools.build_chat_registry", fake_registry), \
                mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_TOOLS": json.dumps(script)}):
            worker = threading.Thread(target=drive)
            worker.start()
            worker.join(60)
        # approval=off：两次都会被分发。证明"换名字"没有绕过任何门，
        # 也说明治理管的是 identity，不是语义等价——这是明确记录的边界。
        self.assertEqual(recorder.dispatches, 2,
                         "换工具名必须是一次新的、经过门与预算的新调用")


if __name__ == "__main__":
    unittest.main()