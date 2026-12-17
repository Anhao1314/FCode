"""The host command policy must accept the commands real projects already use.

The original whitelist covered Python scripts and pytest/unittest. A project
that verifies with `npm test`, `cargo test`, `go test ./...`, `make test` or
`uv run pytest` could be imported but never independently verified, which made
"real project Work" narrower than it claimed. These tests pin the expanded
defaults while keeping the argv-only, no-shell contract intact.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.tools.general.commands import CommandPolicy, CommandRunner  # noqa: E402
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402


COMMON_CHECKS = (
    ("npm", ["test"]),
    ("pnpm", ["test"]),
    ("yarn", ["test"]),
    ("npx", ["vitest", "run"]),
    ("bun", ["test"]),
    ("deno", ["test"]),
    ("uv", ["run", "pytest", "-q"]),
    ("poetry", ["run", "pytest", "-q"]),
    ("pip", ["--version"]),
    ("ruff", ["check", "."]),
    ("mypy", ["src"]),
    ("tox", ["-q"]),
    ("cargo", ["test"]),
    ("go", ["test", "./..."]),
    ("make", ["test"]),
    ("cmake", ["--build", "build"]),
    ("ctest", ["--output-on-failure"]),
    ("ninja", ["-C", "build"]),
    ("mvn", ["-q", "test"]),
    ("gradle", ["test"]),
    ("dotnet", ["test"]),
    ("bundle", ["exec", "rake", "test"]),
    ("composer", ["test"]),
    ("swift", ["test"]),
)


class ExpandedCommandPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sandbox = WorkspaceSandbox(pathlib.Path(self._tmp.name) / "workspace")

    def test_common_project_test_commands_are_whitelisted(self) -> None:
        policy = CommandPolicy()
        for program, args in COMMON_CHECKS:
            with self.subTest(program=program):
                rule, argv = policy.resolve(program, args, self.sandbox)
                self.assertFalse(rule.readonly, f"{program} can write and must stay consequential")
                self.assertEqual(argv, [program, *args])

    def test_the_default_is_still_argv_only(self) -> None:
        policy = CommandPolicy()
        with self.assertRaises(AgentError) as ctx:
            policy.resolve("npm", ["test; rm -rf ."], self.sandbox)
        self.assertEqual(ctx.exception.code, "COMMAND_SHELL_SYNTAX")

    def test_a_shell_is_still_not_a_verification_command(self) -> None:
        policy = CommandPolicy()
        with self.assertRaises(AgentError) as ctx:
            policy.resolve("sh", ["-c", "exit 0"], self.sandbox)
        self.assertEqual(ctx.exception.code, "COMMAND_NOT_WHITELISTED")

    def test_an_npm_verification_survives_assembly(self) -> None:
        """The assembly check uses the same policy the dispatcher will use."""
        spec = {
            "verification": {
                "name": "npm test",
                "command": "npm",
                "args": ["test"],
                "expectExitCode": 0,
                "timeoutSeconds": 120,
            },
        }
        world = GENERAL_DOMAIN.create_world(
            spec=spec,
            sandbox=self.sandbox,
        )
        tools = GENERAL_DOMAIN.build_tools(world)
        self.assertTrue(any(tool.name == "run_command" for tool in tools))


class PythonModuleTests(unittest.TestCase):
    """``python -m`` runs allowlisted modules; everything else stays refused.

    Before this, *every* ``-m`` was refused, so the declared verification
    command of most Python projects (``python3 -m unittest discover``) could
    not be declared at all.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sandbox = WorkspaceSandbox(pathlib.Path(self._tmp.name) / "workspace")
        self.policy = CommandPolicy()

    def _ok(self, program: str, args: list[str]) -> list[str]:
        _, argv = self.policy.resolve(program, args, self.sandbox)
        return argv

    def test_allowlisted_modules_run(self) -> None:
        cases = (
            ["-m", "unittest", "discover", "-s", "tests", "-v"],
            ["-m", "unittest", "-v"],
            ["-u", "-m", "pytest", "."],
            ["-m", "pytest", "./tests", "-q"],
            ["-m", "compileall", "-q", "."],
            ["-m", "json.tool"],
        )
        for args in cases:
            with self.subTest(args=args):
                self.assertEqual(self._ok("python3", args), ["python3", *args])

    def test_modules_outside_the_allowlist_are_refused(self) -> None:
        for args in (["-m", "http.server"], ["-m", "os"], ["-m", "pip"]):
            with self.subTest(args=args), self.assertRaises(AgentError) as ctx:
                self.policy.resolve("python3", args, self.sandbox)
            # 沿用原拒绝码：循环层的可修复判定与既有提示都不变。
            self.assertEqual(ctx.exception.code, "COMMAND_INLINE_REFUSED")
            self.assertIn("pythonModules", ctx.exception.message)

    def test_inline_code_stays_refused(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.policy.resolve("python3", ["-c", "print(1)"], self.sandbox)
        self.assertEqual(ctx.exception.code, "COMMAND_INLINE_REFUSED")

    def test_module_path_arguments_are_still_jailed(self) -> None:
        for arg in ("..", "/etc", "../secret"):
            with self.subTest(arg=arg), self.assertRaises(AgentError) as ctx:
                self.policy.resolve("python3", ["-m", "pytest", arg], self.sandbox)
            self.assertEqual(ctx.exception.code, "SANDBOX_PATH_DENIED")

    def test_a_module_name_is_required(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.policy.resolve("python3", ["-m"], self.sandbox)
        self.assertEqual(ctx.exception.code, "COMMAND_DENIED")

    def test_host_can_extend_modules_but_not_shrink_them(self) -> None:
        import json

        path = pathlib.Path(self._tmp.name) / "commands.json"
        path.write_text(json.dumps({"pythonModules": ["pytest_cov"]}), encoding="utf-8")
        from flowagent.tools.general.commands import load_command_config

        policy = load_command_config(path)
        self.assertIn("pytest_cov", policy.modules)
        for builtin in ("unittest", "pytest", "compileall"):
            self.assertIn(builtin, policy.modules, "内置模块不可被配置移除")

        path.write_text(json.dumps({"pythonModules": ["../evil"]}), encoding="utf-8")
        with self.assertRaises(AgentError) as ctx:
            load_command_config(path)
        self.assertEqual(ctx.exception.code, "COMMAND_CONFIG_INVALID")


class GitWorkflowTests(unittest.TestCase):
    """Local git workflow is allowed; publishing is not."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sandbox = WorkspaceSandbox(pathlib.Path(self._tmp.name) / "workspace")
        self.policy = CommandPolicy()

    def _verdict(self, args: list[str]) -> str:
        try:
            self.policy.resolve("git", args, self.sandbox)
        except AgentError as error:
            return "refused:" + error.code
        return "readonly" if self.policy.classify("git", args, self.sandbox) is False else "consequential"

    def test_local_workflow_is_allowed(self) -> None:
        expected = {
            ("status",): "readonly",
            ("branch",): "readonly",
            ("branch", "-a"): "readonly",
            ("branch", "feature/x"): "consequential",
            ("switch", "main"): "consequential",
            ("switch", "-c", "fix/thing"): "consequential",
            ("switch", "HEAD~1"): "consequential",
            ("checkout", "-b", "wip"): "consequential",
            ("checkout", "src/a.py"): "consequential",
            ("restore", "src/a.py"): "consequential",
            ("restore", "--source", "HEAD~1", "a.py"): "consequential",
            ("stash", "list"): "readonly",
            ("stash", "show"): "readonly",
            ("stash", "push", "-m", "wip"): "consequential",
            ("stash", "pop"): "consequential",
            ("stash", "apply", "stash@{0}"): "consequential",
            ("show", "--stat"): "readonly",
        }
        for args, want in expected.items():
            with self.subTest(args=args):
                self.assertEqual(self._verdict(list(args)), want)

    def test_history_rewrites_and_destructive_forms_are_refused(self) -> None:
        refused = {
            ("reset", "--hard"): "COMMAND_GIT_SUBCOMMAND_REFUSED",
            ("rebase", "-i"): "COMMAND_GIT_SUBCOMMAND_REFUSED",
            ("branch", "-D", "x"): "COMMAND_GIT_FLAG_REFUSED",
            ("checkout", "-f", "main"): "COMMAND_GIT_FLAG_REFUSED",
            ("switch", "--discard-changes", "main"): "COMMAND_GIT_FLAG_REFUSED",
            ("stash", "drop"): "COMMAND_GIT_FLAG_REFUSED",
            ("stash", "clear"): "COMMAND_GIT_FLAG_REFUSED",
            ("commit", "--amend", "-m", "x"): "COMMAND_GIT_FLAG_REFUSED",
            ("-C", "/tmp", "status"): "COMMAND_GIT_FLAG_REFUSED",
        }
        for args, code in refused.items():
            with self.subTest(args=args):
                self.assertEqual(self._verdict(list(args)), "refused:" + code)

    def test_network_git_has_its_own_refusal(self) -> None:
        for args in (("push", "origin", "main"), ("fetch",), ("pull",), ("clone", "x"), ("remote", "-v")):
            with self.subTest(args=args):
                self.assertEqual(self._verdict(list(args)), "refused:COMMAND_GIT_NETWORK_REFUSED")

    def test_branch_names_are_validated_not_jailed(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.policy.resolve("git", ["checkout", "-b", "bad..name"], self.sandbox)
        self.assertEqual(ctx.exception.code, "COMMAND_GIT_REF_REFUSED")
        with self.assertRaises(AgentError) as ctx:
            self.policy.resolve("git", ["branch", "-bad"], self.sandbox)
        self.assertIn(ctx.exception.code, ("COMMAND_GIT_FLAG_REFUSED", "COMMAND_GIT_REF_REFUSED"))

    def test_path_arguments_stay_jailed(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.policy.resolve("git", ["restore", "../x"], self.sandbox)
        self.assertEqual(ctx.exception.code, "SANDBOX_PATH_DENIED")


class DeadlineAndOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sandbox = WorkspaceSandbox(pathlib.Path(self._tmp.name) / "workspace")
        self.runner = CommandRunner(self.sandbox)

    def test_the_deadline_pair_is_shared_with_verification(self) -> None:
        from flowagent.core.verification import VERIFICATION_MAX_TIMEOUT_SECONDS
        from flowagent.tools.general.exec import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS

        self.assertEqual(DEFAULT_TIMEOUT_SECONDS, 120)
        self.assertEqual(MAX_TIMEOUT_SECONDS, 900)
        self.assertEqual(VERIFICATION_MAX_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS, "core 与策略不能漂移")

    def test_timeout_parameter_bounds(self) -> None:
        self.sandbox.write("noop.py", "pass\n")
        for bad in (0, 901):
            with self.subTest(bad=bad), self.assertRaises(AgentError) as ctx:
                self.runner.run("python3", ["noop.py"], timeout_seconds=bad)
            self.assertEqual(ctx.exception.code, "COMMAND_TIMEOUT_INVALID")

    def test_a_long_deadline_is_accepted(self) -> None:
        self.sandbox.write("noop.py", "pass\n")
        result = self.runner.run("python3", ["noop.py"], timeout_seconds=900)
        self.assertEqual(result["exit_code"], 0)

    def test_output_keeps_the_failure_summary_at_the_end(self) -> None:
        self.sandbox.write(
            "suite.py",
            "for i in range(20000):\n    print('case', i, 'ok')\n"
            "print('FAILED test_x - AssertionError: expected 2 got 3')\n"
            "print('2 failed, 19998 passed in 41s')\n",
        )
        result = self.runner.run("python3", ["suite.py"], timeout_seconds=60)
        self.assertTrue(result["truncated"])
        self.assertIn("bytes omitted", result["output"])
        self.assertIn("FAILED test_x", result["output"], "失败摘要必须在保留区内")
        self.assertIn("2 failed, 19998 passed", result["output"])

    def test_verification_timeout_ceiling_matches_the_policy(self) -> None:
        from flowagent.core.verification import build_obligation

        ok = build_obligation({"command": "pytest", "args": ["-q"], "timeoutSeconds": 900})
        self.assertEqual(ok.arguments["timeout_seconds"], 900)
        with self.assertRaises(AgentError) as ctx:
            build_obligation({"command": "pytest", "args": ["-q"], "timeoutSeconds": 901})
        self.assertEqual(ctx.exception.code, "VERIFICATION_DECLARATION_INVALID")


if __name__ == "__main__":
    unittest.main()
