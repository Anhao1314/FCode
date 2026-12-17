"""REFORM-01A §5：共享治理机制的依赖边界。

``runtime/tool_outcome.py`` 是 Work 与 Chat 共同读取的那条规则。它只能依赖
核心契约；一旦它 import 了 Chat、Work 编排、viewer、具体 provider 或 UI，
"共同权威"就会退化成"又一个可以被某一侧改动的副本"。

这条测试是标准库实现的静态检查：读源码的 import 行，不运行任何东西。
"""

from __future__ import annotations

import ast
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
MODULE = ROOT / "src" / "flowagent" / "runtime" / "tool_outcome.py"

#: Anything that would make the shared rule depend on one entry's orchestration.
FORBIDDEN = (
    "flowagent.chat",
    "flowagent.chat_tools",
    "flowagent.chat_answer",
    "flowagent.chat_provider",
    "flowagent.conversation",
    "flowagent.runtime.harness",
    "flowagent.runtime.loop",
    "flowagent.runtime.graph_loop",
    "flowagent.runtime.capability",
    "flowagent.providers",
    "flowagent.domains",
    "flowagent.demo",
    "console_",
    "viewer",
)


def _imports(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # Relative imports: resolve against flowagent.runtime
            if node.level == 1:
                found.append(f"flowagent.runtime.{node.module or ''}".rstrip("."))
            elif node.level == 2:
                found.append(f"flowagent.{node.module or ''}".rstrip("."))
            elif node.module:
                found.append(node.module)
    return found


class SharedRuleBoundaryTests(unittest.TestCase):
    def test_the_shared_rule_has_no_upward_dependencies(self) -> None:
        imports = _imports(MODULE)
        offenders = [
            name for name in imports
            if any(name == bad or name.startswith(bad + ".") or bad in name
                   for bad in FORBIDDEN)
        ]
        self.assertEqual(offenders, [], f"共享规则不得依赖入口/UI/provider：{offenders}")

    def test_it_depends_only_on_core_contracts(self) -> None:
        imports = _imports(MODULE)
        allowed = {"__future__", "dataclasses", "typing", "flowagent.core.contracts"}
        external = [n for n in imports if n not in allowed
                    and not n.startswith("flowagent.core")]
        self.assertEqual(external, [], f"未预期的依赖：{external}")

    def test_both_entries_read_the_same_function(self) -> None:
        """Work 与 Chat 都从这一个模块取规则，而不是各留一份判断。"""
        harness = (ROOT / "src/flowagent/runtime/harness.py").read_text(encoding="utf-8")
        chat_tools = (ROOT / "src/flowagent/chat_tools.py").read_text(encoding="utf-8")
        for name, text in (("harness.py", harness), ("chat_tools.py", chat_tools)):
            self.assertIn("tool_outcome", text, f"{name} 没有引用共享规则")
            # no local re-implementation of the marker check
            self.assertNotIn('details.get("outcome") == "unknown"', text,
                             f"{name} 仍留有一份自己的判断")

    def test_the_work_error_paths_still_produce_the_same_terminal_code(self) -> None:
        """兼容：Work 的终态码与链事件名没有因为抽取而改变。"""
        harness = (ROOT / "src/flowagent/runtime/harness.py").read_text(encoding="utf-8")
        self.assertIn('"tool_unknown"', harness)
        self.assertIn('"task_failed"', harness)
        from flowagent.core.contracts import AgentError
        from flowagent.runtime.tool_outcome import classify

        unknown = classify("write_note", AgentError("CONNECTION_LOST", "x",
                                                    details={"outcome": "unknown"}))
        assert unknown is not None
        self.assertEqual(unknown.failure()["code"], "TOOL_OUTCOME_UNKNOWN")
        self.assertFalse(unknown.failure()["retryable"])


class ChatRecoveryBoundaryTests(unittest.TestCase):
    """恢复层复用同一套规则，不引入第二个扫描器或第二套状态。"""

    def test_chat_recovery_reuses_the_shared_open_call_finder(self) -> None:
        from flowagent import chat_recovery
        from flowagent.runtime import recovery

        self.assertIs(chat_recovery.find_open_calls, recovery.find_open_calls,
                      "Chat 不得自己再实现一份未完成调用扫描")

    def test_chat_recovery_has_no_upward_dependency(self) -> None:
        source = MODULE.parent.parent / "chat_recovery.py"
        imports = _imports(source)
        offenders = [name for name in imports
                     if any(bad in name for bad in ("viewer", "console_", "flowagent.providers",
                                                    "flowagent.tools.general"))]
        self.assertEqual(offenders, [])

    def test_chat_and_work_share_the_recovery_vocabulary(self) -> None:
        """两种入口用同一组事实名；否则对账记录无法互相解释。"""
        from flowagent import chat_recovery

        self.assertEqual(chat_recovery.SIDE_EFFECTS, ("observed", "not_observed", "unknown"))
        text = (ROOT / "src/flowagent/runtime/recovery.py").read_text(encoding="utf-8")
        for side_effect in chat_recovery.SIDE_EFFECTS:
            self.assertIn(side_effect, text, "Work 的恢复证据词表必须包含同一组事实")


if __name__ == "__main__":
    unittest.main()