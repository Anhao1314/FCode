"""REFORM-00 B4：Shell 审批的安全底线——Chat 与 Work 同一条规则。

「允许并不再询问」只能覆盖操作员当时看到的那个执行意图：

* ``terminal`` 每次调用都要自己的决定（命令文本就是意图，无法证明"相同"）；
* ``run_command`` 的键覆盖**全部**参数（含超时）并绑定目标工作区；
* 写文件按路径、浏览器动作按动作+目标；
* 两侧从同一个函数取键，不再各写一份。

子代理：派生出去的 shell 权限必须在 spawn 审批卡上明示，且不得超过父运行自己的权限。
全部离线：对话用脚本化的 mock 模型，终端命令只是 ``echo``。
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

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_tools import remember_key  # noqa: E402

WS = "/repos/acme"


def _shared():
    try:
        from flowagent.runtime.permissions import approval_match_key
    except ImportError as error:
        raise AssertionError("runtime.permissions.approval_match_key 尚未实现：两侧各写一份规则") from error
    return approval_match_key


class SharedRuleTests(unittest.TestCase):
    def test_shell_and_high_risk_tools_are_never_remembered(self) -> None:
        for tool in ("terminal", "spawn_subagents", "request_budget_extension",
                     "computer_request", "apply_child_changes", "mcp__docs__search"):
            with self.subTest(tool=tool):
                self.assertEqual(remember_key(tool, {"command": "anything"}, workspace=WS), "",
                                 f"{tool} 不能被「不再询问」覆盖")

    def test_run_command_key_covers_every_argument_and_the_workspace(self) -> None:
        base = {"command": "python3", "args": ["x.py"]}
        key = remember_key("run_command", base, workspace=WS)
        self.assertTrue(key)
        self.assertEqual(key, remember_key("run_command", {"command": "python3", "args": ("x.py",)},
                                           workspace=WS), "等价形状（list/tuple）是同一个意图")
        for changed in ({"command": "python3", "args": ["x.py"], "timeout_seconds": 30},
                        {"command": "python3", "args": ["x.py"], "timeout_seconds": 60},
                        {"command": "python3", "args": ["other.py"]},
                        {"command": "python3.12", "args": ["x.py"]}):
            self.assertNotEqual(key, remember_key("run_command", changed, workspace=WS),
                                f"参数变了却沿用旧授权：{changed}")
        self.assertNotEqual(key, remember_key("run_command", base, workspace="/repos/other"),
                            "换工作区必须重新审批")

    def test_other_tools_are_remembered_by_their_target(self) -> None:
        self.assertNotEqual(remember_key("write_file", {"path": "a.py", "content": "1"}, workspace=WS),
                            remember_key("write_file", {"path": "b.py", "content": "1"}, workspace=WS))
        self.assertEqual(remember_key("write_file", {"path": "a.py", "content": "1"}, workspace=WS),
                         remember_key("write_file", {"path": "a.py", "content": "2"}, workspace=WS),
                         "写文件按路径记（与运行侧同口径）")
        self.assertNotEqual(remember_key("browser_act", {"action": "click", "selector": "#a"}, workspace=WS),
                            remember_key("browser_act", {"action": "click", "selector": "#b"}, workspace=WS))
        self.assertNotEqual(remember_key("browser_act", {"action": "click", "selector": "#a"}, workspace=WS),
                            remember_key("browser_act", {"action": "type", "selector": "#a"}, workspace=WS))
        self.assertNotEqual(remember_key("write_file", {"path": "a.py"}, workspace=WS),
                            remember_key("write_file", {"path": "a.py"}, workspace="/repos/other"))

    def test_chat_and_run_derive_the_key_from_one_rule(self) -> None:
        import console_runtime

        approval_match_key = _shared()
        control = console_runtime.RunControl.__new__(console_runtime.RunControl)
        control.workspace = WS
        cases = {
            "write_file": {"path": "a.py", "content": "x"},
            "edit_file": {"path": "a.py", "old_text": "x", "new_text": "y"},
            "fetch_url": {"url": "https://example.com/a"},
            "browser_act": {"action": "click", "selector": "#go", "url": "https://example.com"},
            "job_control": {"job_id": "j1", "action": "status"},
            "run_command": {"command": "ls", "args": ["-la"]},
            "terminal": {"command": "echo hi"},
        }
        for tool, arguments in cases.items():
            with self.subTest(tool=tool):
                chat = remember_key(tool, arguments, workspace=WS)
                self.assertEqual(chat, approval_match_key(tool, arguments, workspace=WS))
                self.assertEqual(chat, control._remember_key(tool, arguments),
                                 "对话侧与运行侧对同一调用算出不同的键")


def _wait_pending(service, deadline=5.0):
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        with service._approvals_cv:
            for approval_id, record in service._approvals.items():
                if record["decision"] is None:
                    return approval_id, record["thread_id"]
        time.sleep(0.05)
    raise AssertionError("no pending approval appeared")


def _run_turn(service, calls, decide):
    """跑一轮对话；每个待批调用交给 ``decide(n)`` 裁决。返回 (事件, 审批次数)。"""
    calls = [{"name": call["name"], "arguments": call["arguments"]} for call in calls]
    collected: list[dict] = []
    approvals: list[str] = []
    worker = threading.Thread(target=lambda: collected.extend(
        service.send(thread_id=None, text="跑一下", model="mock", approval="consequential")))
    with mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_TOOLS": json.dumps(calls)}):
        worker.start()
        while worker.is_alive():
            try:
                approval_id, thread_id = _wait_pending(service, deadline=0.5)
            except AssertionError:
                continue
            approvals.append(approval_id)
            service.decide_tool(thread_id, approval_id, **decide(len(approvals)))
        worker.join(10)
    return collected, approvals


class ChatShellApprovalTests(unittest.TestCase):
    """真实对话循环（脚本化 mock 模型 + 真实工具注册表 + 真实 shell，命令只是 echo）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = pathlib.Path(self._tmp.name)
        (root / "ws").mkdir()
        (root / "ws" / "README.md").write_text("# Demo\nhello agent\n", encoding="utf-8")
        (root / "ws" / "scripts").mkdir()
        (root / "ws" / "scripts" / "x.py").write_text("print('x')\n", encoding="utf-8")
        self.service = ChatService(root / "chat.sqlite", None, workspace_root=root / "ws")
        self.addCleanup(self.service.cancel_thread_approvals, "")
        self.thread_ids: list[str] = []

    def _results(self, events, status_ok=True):
        results = [event for event in events if event.get("type") == "tool_result"]
        done = next(event for event in events if event.get("type") == "done")
        self.thread_ids.append(done["thread_id"])
        self.addCleanup(self.service.cancel_thread_approvals, done["thread_id"])
        return results

    # Fixed echo commands in a temporary workspace. Opt in only for this
    # test so hosts without Seatbelt can exercise the real execution path.
    @mock.patch.dict(os.environ, {"FCODE_ALLOW_UNJAILED_SHELL": "1"})
    def test_terminal_remember_does_not_cover_the_next_command(self) -> None:
        """同一回合里两条不同的 shell 命令：对第一条的「不再询问」不覆盖第二条。"""
        events, approvals = _run_turn(
            self.service,
            [{"name": "terminal", "arguments": {"command": "echo first"}},
             {"name": "terminal", "arguments": {"command": "echo second"}}],
            lambda n: {"allow": True, "remember": True} if n == 1 else {"allow": False},
        )
        results = self._results(events)
        self.assertEqual(len(approvals), 2, "第二条 terminal 命令没有再次请求审批")
        self.assertEqual([result["status"] for result in results], ["ok", "error"])
        self.assertEqual(results[1]["error"]["code"], "OPERATOR_DENIED")
        self.assertIn("first", json.dumps(results[0]["result"]))
        chain = [event["type"] for event in self.service.store.events(self.thread_ids[-1])]
        self.assertEqual(chain.count("chat_tool_approval"), 2)

    # Fixed echo commands in a temporary workspace. Opt in only for this
    # test so hosts without Seatbelt can exercise the real execution path.
    @mock.patch.dict(os.environ, {"FCODE_ALLOW_UNJAILED_SHELL": "1"})
    def test_denied_shell_command_is_not_executed_and_not_remembered(self) -> None:
        events, approvals = _run_turn(
            self.service,
            [{"name": "terminal", "arguments": {"command": "echo denied-once"}},
             {"name": "terminal", "arguments": {"command": "echo allowed-later"}}],
            lambda n: {"allow": False} if n == 1 else {"allow": True},
        )
        results = self._results(events)
        self.assertEqual(len(approvals), 2)
        self.assertEqual([result["status"] for result in results], ["error", "ok"])
        self.assertNotIn("denied-once", json.dumps(results[0].get("result") or {}))

    def test_run_command_argument_change_asks_again(self) -> None:
        script = {"command": "python3", "args": ["scripts/x.py"]}  # 运行代码：非只读，走审批
        events, approvals = _run_turn(
            self.service,
            [{"name": "run_command", "arguments": dict(script, timeout_seconds=30)},
             {"name": "run_command", "arguments": dict(script, timeout_seconds=60)}],
            lambda n: {"allow": True, "remember": True} if n == 1 else {"allow": False},
        )
        results = self._results(events)
        self.assertEqual(len(approvals), 2, "超时参数变了却沿用旧授权")
        self.assertEqual(results[1]["error"]["code"], "OPERATOR_DENIED")

    def test_same_command_twice_is_covered_by_remember(self) -> None:
        """正对照：完全相同的意图才被「不再询问」覆盖（否则规则形同虚设）。"""
        call = {"name": "run_command", "arguments": {"command": "python3", "args": ["scripts/x.py"]}}
        events, approvals = _run_turn(self.service, [call, call], lambda n: {"allow": True, "remember": True})
        results = self._results(events)
        self.assertEqual(len(approvals), 1)
        self.assertEqual([result["status"] for result in results], ["ok", "ok"])


class SubagentAuthorityTests(unittest.TestCase):
    SHELL = {"terminal", "run_command", "job_control"}

    def test_no_spawnable_scenario_gives_children_shell_the_parent_lacks(self) -> None:
        from flowagent.demo.fixtures import SCENARIOS

        checked = 0
        for key, scenario in SCENARIOS.items():
            if "spawn_subagents" not in scenario.allowed_tools:
                continue
            checked += 1
            parent = set(scenario.allowed_tools)
            for child_key in ("general-subagent", "general-subagent-writer"):
                excess = set(SCENARIOS[child_key].allowed_tools) & self.SHELL - parent
                self.assertEqual(excess, set(), f"{key} 派生的 {child_key} 拥有父运行没有的 shell 工具：{excess}")
        self.assertGreater(checked, 0)

    def test_spawn_refuses_a_child_that_would_exceed_the_parent(self) -> None:
        import console_subagents

        excess = getattr(console_subagents, "child_shell_excess", None)
        if excess is None:
            self.fail("console_subagents.child_shell_excess 尚未实现：子代理权限不超过父运行只是夹具上的巧合")
        self.assertEqual(excess({"spawn_subagents", "write_file"},
                                {"write_file", "terminal", "run_command"}), {"terminal", "run_command"})
        self.assertEqual(excess({"spawn_subagents", "terminal", "run_command", "write_file"},
                                {"write_file", "terminal", "run_command", "job_control"}),
                         {"job_control"}, "父运行没有 job_control，子代理就不能有")
        self.assertEqual(excess({"spawn_subagents", "terminal", "run_command", "job_control", "write_file"},
                                {"write_file", "terminal", "run_command", "job_control"}), set())
        self.assertEqual(excess({"spawn_subagents"}, {"read_file", "write_file"}), set(), "不含 shell 的子代理不受影响")

    def test_spawn_approval_card_states_the_delegated_shell_authority(self) -> None:
        import console_run_driver

        from types import SimpleNamespace
        from flowagent.demo.fixtures import SCENARIOS

        driver = console_run_driver.RunDriver.__new__(console_run_driver.RunDriver)
        driver.sandbox = object()   # sandbox 为 None 时预览整体返回 None；spawn 分支不碰它
        driver.rt = SimpleNamespace(SCENARIOS=SCENARIOS)
        preview = driver._approval_preview(
            "spawn_subagents", {"objectives": ["调查 A", "调查 B"], "write_access": True})
        self.assertEqual(preview["children"], 2)
        self.assertEqual(preview["write_access"], True)
        self.assertEqual(preview["child_approval"], "off")
        self.assertIn("terminal", preview["child_shell"], "审批卡必须写明子代理将拥有 shell")
        readonly = driver._approval_preview("spawn_subagents", {"objectives": ["调查 A"], "write_access": False})
        self.assertEqual(readonly["child_shell"], [])


if __name__ == "__main__":
    unittest.main()
