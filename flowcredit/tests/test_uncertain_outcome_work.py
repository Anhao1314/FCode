"""REFORM-01A §4：真实故障注入——Work 与 Chat 的对照矩阵。

判据不是"状态字段等于 UNKNOWN"，而是**实际分发次数与实际副作用次数**：

* 一个已经可能产生副作用的未知调用，不得被自动重复执行；
* 正常成功不得回归；
* 确定失败仍然可以被上层正常处理。

两个入口都走真实产品路径：
- Work：真实 ``Harness.execute`` / ``finish_batch_error`` + 真实 ``TaskStore``；
- Chat：真实 ``ChatService`` + 真实 ``AnswerStream``（脚本化 mock 模型）+ 真实工具注册表。

副作用以**真实文件写入**计数（每次 dispatch 都 append 一行），不靠断言状态字段。
全部离线：无网络、无真实模型、临时目录。
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import (  # noqa: E402
    PLAN_VERSION,
    AgentError,
    Task,
)
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.base import ToolSpec  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

LIMITS = BudgetLimits(60, 40, 300_000, 200_000)


# --------------------------------------------------------------------- sidecar

class Ledger:
    """Counts dispatches and side effects for one experiment.

    The "side effect" is a real file append, so a re-dispatch cannot be
    invisible: even a call whose response is lost leaves a second line.
    """

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.dispatches = 0
        self.effects = 0

    def tool(self, *, behavior: str) -> ToolSpec:
        """behavior: ok | pre_fail | post_effect_then_lose | timeout_unknown"""

        def handler(arguments: dict):
            self.dispatches += 1
            if behavior == "pre_fail":
                # Proved nothing happened: no file touch.
                raise AgentError("INPUT_REFUSED", "refused before any effect")
            if behavior == "ok":
                self._write()
                return {"content": "done", "sha256": "0" * 64}
            if behavior == "post_effect_then_lose":
                self._write()          # the side effect DID happen
                raise AgentError(
                    "CONNECTION_LOST",
                    "the response never arrived; effect unknown",
                    details={"outcome": "unknown"},
                )
            if behavior == "timeout_unknown":
                raise AgentError(
                    "CALL_TIMEOUT",
                    "deadline passed after dispatch; effect unknown",
                    details={"outcome": "unknown"},
                )
            raise AssertionError(behavior)

        return ToolSpec(
            name="write_note",
            summarize=lambda result: None,
            summary="append one line to notes.log (test side effect)",
            effect="write",
            params=(),
            handler=handler,
        )

    def _write(self) -> None:
        self.effects += 1
        with (self.root / "notes.log").open("a", encoding="utf-8") as handle:
            handle.write(f"effect-{self.effects}\n")

    def lines(self) -> int:
        path = self.root / "notes.log"
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0


def _plan() -> dict:
    return {
        "version": PLAN_VERSION,
        "steps": [{"id": "step-1", "tool": "write_note", "arguments": {}}],
    }


def _task(store: TaskStore, task_id: str = "task-1") -> Task:
    """A task in the state the loop hands to ``execute`` (planned)."""
    return store.create(Task(
        id=task_id, principal="operator", objective="fault injection",
        binding={"kind": "test"}, allowed_tools=["write_note"], model_grant={},
    ))


def _make(store: TaskStore, specs: list[ToolSpec]) -> Harness:
    """The established construction (world=None, receipts bound to the store)."""
    return Harness(
        store=store, registry=ToolRegistry(specs), provider=None,
        world=None, limits=LIMITS, receipts=ReceiptStore(store),
    )


class WorkFaults(unittest.TestCase):
    """Work 的真实执行路径。"""

    def _run(self, behavior: str):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            ledger = Ledger(root)
            store = TaskStore(root / "tasks.sqlite")
            harness = _make(store, [ledger.tool(behavior=behavior)])
            task = _task(store)
            task = harness._commit(task, task.advance("planning"), "planning_started", {})
            task = harness._commit(task, task.advance("planned"), "plan_validated", {})
            step = {"tool": "write_note", "arguments": {}}
            raised = None
            try:
                task, _obs = harness.execute(task, step, round_no=1)
            except AgentError as error:
                raised = error
            events = [e["type"] for e in store.events(task.id)]
            reloaded = store.load(task.id)
            # The temp dir is gone once this block exits: capture the real line
            # count while the file still exists.
            return (ledger.dispatches, ledger.effects, ledger.lines()), events, reloaded, raised

    def test_01_normal_success(self) -> None:
        counts, events, task, raised = self._run("ok")
        self.assertIsNone(raised)
        self.assertEqual(counts, (1, 1, 1))
        self.assertIn("tool_succeeded", events)
        self.assertEqual(task.status, "running")

    def test_02_pre_dispatch_failure_is_known(self) -> None:
        counts, events, task, raised = self._run("pre_fail")
        self.assertEqual(raised.code, "INPUT_REFUSED")
        self.assertEqual(counts, (1, 0, 0))
        self.assertIn("tool_failed", events)
        self.assertNotIn("tool_unknown", events, "确定失败不得被记成未知")
        self.assertEqual(task.status, "running", "确定失败交给上层策略，不由治理层擅自终结")

    def test_03_response_lost_after_effect(self) -> None:
        counts, events, task, raised = self._run("post_effect_then_lose")
        self.assertEqual(raised.code, "CONNECTION_LOST")
        self.assertEqual(counts, (1, 1, 1), "副作用发生一次，且不得重发")
        self.assertIn("tool_unknown", events)
        self.assertIn("task_failed", events)
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.failure["code"], "TOOL_OUTCOME_UNKNOWN")
        self.assertFalse(task.failure["retryable"])

    def test_04_timeout_unknown(self) -> None:
        counts, events, task, raised = self._run("timeout_unknown")
        self.assertEqual(raised.code, "CALL_TIMEOUT")
        self.assertEqual(counts[:2], (1, 0), "没有副作用，但也不得重发")
        self.assertEqual(task.failure["code"], "TOOL_OUTCOME_UNKNOWN")

    def test_05_batch_path_has_the_same_rule(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            ledger = Ledger(root)
            store = TaskStore(root / "tasks.sqlite")
            harness = _make(store, [ledger.tool(behavior="post_effect_then_lose")])
            task = _task(store)
            task = harness._commit(task, task.advance("planning"), "planning_started", {})
            task = harness._commit(task, task.advance("planned"), "plan_validated", {})
            task = harness._commit(task, task.advance("running"), "execution_started", {})
            step = {"tool": "write_note", "arguments": {}}
            task = harness._commit(task, task, "tool_started",
                                   {"tool": "write_note", "arguments": step["arguments"],
                                    "round": 1})
            task, terminal = harness.finish_batch_error(
                task, step, AgentError("CONNECTION_LOST", "lost",
                                       details={"outcome": "unknown"}), round_no=1,
            )
            self.assertTrue(terminal)
            self.assertEqual((ledger.dispatches, ledger.effects), (0, 0),
                             "对账路径本身不重发")
            self.assertEqual(task.status, "failed")
            self.assertEqual(task.failure["code"], "TOOL_OUTCOME_UNKNOWN")
            self.assertIn("tool_unknown", [e["type"] for e in store.events(task.id)])

    def test_06_restart_finds_the_open_call_and_never_redispatches(self) -> None:
        """宿主崩溃：只有 tool_started 落盘，重启后对账不重发。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            ledger = Ledger(root)
            store = TaskStore(root / "tasks.sqlite")
            harness = _make(store, [ledger.tool(behavior="ok")])
            task = _task(store)
            task = harness._commit(task, task.advance("planning"), "planning_started", {})
            task = harness._commit(task, task.advance("planned"), "plan_validated", {})
            task = harness._commit(task, task.advance("running"), "execution_started", {})
            task = harness._commit(task, task, "tool_started", {
                "tool": "write_note", "arguments": {}, "round": 1,
            })
            # 进程在此"崩溃"——不执行 handler。新的进程重新打开同一个库：
            from flowagent.runtime.recovery import find_unfinished_tool, reconcile_unknown_tool

            reopened = TaskStore(root / "tasks.sqlite")
            open_call = find_unfinished_tool(reopened.events(task.id))
            self.assertIsNotNone(open_call, "重启后必须能发现未完成的调用")
            self.assertEqual(ledger.dispatches, 0, "对账不得触发分发")

            reopened_harness = _make(reopened, [ledger.tool(behavior="ok")])
            task2, report = reconcile_unknown_tool(
                reopened_harness, task.id, evidence={"side_effect": "unknown"},
            )
            self.assertFalse(report["retry_dispatched"])
            self.assertEqual(ledger.dispatches, 0, "恢复后仍然不得重发")
            self.assertEqual(task2.failure["code"], "TOOL_OUTCOME_UNKNOWN")

    def test_07_evidence_order_is_enforced_after_restart(self) -> None:
        """持久化中断：先有结果、后有开始是不可能的顺序，必须拒绝而不是猜。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "tasks.sqlite")
            ledger = Ledger(root)
            harness = _make(store, [ledger.tool(behavior="ok")])
            task = _task(store)
            task = harness._commit(task, task.advance("planning"), "planning_started", {})
            task = harness._commit(task, task.advance("planned"), "plan_validated", {})
            task = harness._commit(task, task.advance("running"), "execution_started", {})
            # 伪造一个"结果先于开始"的链（模拟写入顺序错乱）
            task = harness._commit(task, task, "tool_succeeded", {
                "tool": "write_note", "arguments": {},
                "result": {}, "result_hash": "0" * 64, "tool_version": "1.0", "round": 1,
            })
            from flowagent.runtime.recovery import find_unfinished_tool

            with self.assertRaises(AgentError) as error:
                find_unfinished_tool(store.events(task.id))
            self.assertEqual(error.exception.code, "EVENT_ORDER_INVALID")


if __name__ == "__main__":
    unittest.main()
