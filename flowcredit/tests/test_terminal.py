"""持久终端：状态持久化（不是进程持久化）、真截止时间、输出归属、后台任务、治理语义。

2026-12 重写。旧实现用一个常驻 bash + 阻塞 readline()：``sleep 6`` 配 2 秒超时
实际 6.01 秒后以 exit 0 返回、不报超时；一条命令留下的后台输出会被下一条命令
读到。这些场景在这里钉成回归用例（见 Test 1 / Test 7 / Test 8）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.general.terminal import JOB_OUTPUT_CHARS, PersistentShell  # noqa: E402
from flowagent.tools.general.tools import GENERAL_TOOLS, build_general_tools  # noqa: E402

HAVE_PGREP = subprocess.run(["which", "pgrep"], capture_output=True).returncode == 0


class PersistentShellTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.workspace = self.base / "ws"
        # 显式不进沙箱：这一组测的是执行核心，任何平台都要能跑。
        self.shell = PersistentShell(self.workspace, jail=False)

    def tearDown(self) -> None:
        self.shell.close()
        self._tmp.cleanup()

    # ------------------------------------------------------------ 基线回归

    def test_silent_command_is_stopped_at_its_deadline(self) -> None:
        """旧实现：timeout=2 的 sleep 6 → 6.01s 后 exit 0，不报超时。"""
        started = time.monotonic()
        with self.assertRaises(AgentError) as ctx:
            self.shell.execute("sleep 6", timeout=1.5)
        elapsed = time.monotonic() - started
        self.assertEqual(ctx.exception.code, "TERMINAL_TIMEOUT")
        self.assertEqual(ctx.exception.details.get("outcome"), "unknown")
        self.assertLess(elapsed, 4.5, "静默命令必须在截止时间附近被终止")
        # 会话仍然可用。
        self.assertEqual(self.shell.execute("echo alive")["output"], "alive\n")

    def test_leftover_output_is_not_attributed_to_the_next_command(self) -> None:
        """旧实现：第二条命令读到 'LATE_FROM_FIRST\\nsecond'。"""
        self.shell.execute("(sleep 0.6; echo LATE_FROM_FIRST) & echo started")
        result = self.shell.execute("sleep 1.2; echo second")
        self.assertEqual(result["output"], "second\n")

    @unittest.skipUnless(HAVE_PGREP, "pgrep is required to assert nothing survived")
    def test_timeout_stops_the_whole_process_group(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.shell.execute("sleep 4.321", timeout=1)
        self.assertEqual(ctx.exception.code, "TERMINAL_TIMEOUT")
        listing = subprocess.run(["pgrep", "-f", "sleep 4.321"], capture_output=True, text=True)
        self.assertEqual(listing.stdout.strip(), "", "超时的命令必须被杀掉")

    def test_a_timed_out_command_leaves_no_state_behind(self) -> None:
        with self.assertRaises(AgentError):
            self.shell.execute("cd sub 2>/dev/null; export LEAK=1; sleep 3", timeout=1)
        self.assertEqual(self.shell.execute("echo [${LEAK:-unset}]")["output"], "[unset]\n")

    # ------------------------------------------------------------ 状态持久

    def test_basic_execution(self) -> None:
        result = self.shell.execute("echo hello")
        self.assertEqual(result["exit_code"], 0)
        # 输出是进程的原始字节（与 run_command 同一口径），行尾换行保留。
        self.assertEqual(result["output"], "hello\n")
        self.assertFalse(result["truncated"])
        self.assertEqual(result["call_count"], 1)
        self.assertGreaterEqual(result["duration_ms"], 0)
        self.assertFalse(result["jailed"])
        self.assertIsNone(result["job_id"])

    def test_state_persists_cd(self) -> None:
        self.shell.execute("mkdir -p sub")
        self.shell.execute("cd sub")
        self.assertTrue(self.shell.execute("pwd")["output"].strip().endswith("/ws/sub"))
        # 相对 cd 基于上一次的目录。
        self.shell.execute("cd ..")
        self.assertTrue(self.shell.execute("pwd")["output"].strip().endswith("/ws"))

    def test_state_persists_exported_variables_only(self) -> None:
        self.shell.execute("MY_VAR=hello_world; export MY_VAR")
        self.shell.execute("LOCAL_ONLY=1")
        self.assertEqual(self.shell.execute("echo $MY_VAR")["output"], "hello_world\n")
        self.assertEqual(self.shell.execute("echo [${LOCAL_ONLY:-unset}]")["output"], "[unset]\n")

    def test_unset_persists_too(self) -> None:
        self.shell.execute("export GONE=1")
        self.shell.execute("unset GONE")
        self.assertEqual(self.shell.execute("echo [${GONE:-unset}]")["output"], "[unset]\n")

    def test_deleted_directory_falls_back_to_the_workspace_root(self) -> None:
        self.shell.execute("mkdir -p sub && cd sub")
        self.shell.execute("rm -rf ../sub")
        self.assertTrue(self.shell.execute("pwd")["output"].strip().endswith("/ws"))

    def test_pipes_and_redirection_work(self) -> None:
        result = self.shell.execute("printf 'b\\na\\nc\\n' | sort | tr '\\n' ','")
        self.assertEqual(result["output"], "a,b,c,")
        self.assertTrue((self.workspace / "sort.txt").exists() is False)
        self.shell.execute("printf 'x\\n' > inside.txt")
        self.assertEqual((self.workspace / "inside.txt").read_text(encoding="utf-8"), "x\n")

    def test_stdin_is_eof_not_the_next_command(self) -> None:
        self.assertEqual(self.shell.execute("cat")["exit_code"], 0)
        self.assertEqual(self.shell.execute("echo still works")["output"], "still works\n")

    def test_exit_ends_the_command_not_the_session(self) -> None:
        self.assertEqual(self.shell.execute("exit 0")["exit_code"], 0)
        self.assertEqual(self.shell.execute("exit 3")["exit_code"], 3)
        self.assertEqual(self.shell.execute("echo still works")["output"], "still works\n")

    def test_exit_codes(self) -> None:
        self.assertEqual(self.shell.execute("false")["exit_code"], 1)
        self.assertEqual(self.shell.execute("if then")["exit_code"], 2, "bash 语法错误")
        self.assertEqual(self.shell.execute("kill -TERM $$")["exit_code"], 143, "128 + 信号")

    def test_host_credentials_never_reach_a_command(self) -> None:
        """真实 shell 进程里的环境：模型凭据与任何未点名的宿主变量都不出现。

        REFORM-00 起环境按白名单给（旧断言钉的是任意变量 KEEP_ME 透传）；
        宿主用 FCODE_TOOL_ENV_ALLOW 点名之后，该变量才传进去。
        """
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret", "KEEP_ME": "yes",
                                          "NOBODY_HEARD_OF_TOKEN": "zzz"}):
            env = self.shell.execute("env")["output"]
            self.assertNotIn("sk-secret", env)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertNotIn("NOBODY_HEARD_OF_TOKEN", env, "白名单之外的宿主变量不传给命令")
            self.assertNotIn("KEEP_ME=", env, "未点名的普通变量同样不传")
            self.assertIn("GIT_AUTHOR_NAME=fcode-runtime", env)
            from flowagent.tools.general.exec import command_env
            with mock.patch.dict(os.environ, {"FCODE_TOOL_ENV_ALLOW": "KEEP_ME"}):
                self.assertEqual(command_env()["KEEP_ME"], "yes")

    # ------------------------------------------------------------ 入参与截断

    def test_empty_command_refused(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.shell.execute("  ")
        self.assertEqual(ctx.exception.code, "TERMINAL_CMD_EMPTY")

    def test_command_length_cap(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.shell.execute("x" * 20_001)
        self.assertEqual(ctx.exception.code, "TERMINAL_CMD_TOO_LONG")

    def test_timeout_bounds(self) -> None:
        for bad in (0, -1, 901):
            with self.subTest(timeout=bad), self.assertRaises(AgentError) as ctx:
                self.shell.execute("echo hi", timeout=bad)
            self.assertEqual(ctx.exception.code, "TERMINAL_TIMEOUT_INVALID")

    def test_output_keeps_head_and_tail(self) -> None:
        result = self.shell.execute("for i in $(seq 1 20000); do echo \"line $i\"; done")
        self.assertTrue(result["truncated"])
        self.assertTrue(result["output"].startswith("line 1\n"), "开头保留")
        self.assertTrue(result["output"].endswith("line 20000\n"), "结尾保留")
        self.assertIn("bytes omitted", result["output"])
        self.assertLessEqual(len(result["output"].encode("utf-8")), 64 * 1024 + 512)

    def test_short_output_is_returned_whole(self) -> None:
        result = self.shell.execute("echo -e 'a\\nb\\nc'")
        self.assertEqual(result["output"], "a\nb\nc\n")
        self.assertFalse(result["truncated"])

    def test_closed_session_refuses(self) -> None:
        self.shell.close()
        with self.assertRaises(AgentError) as ctx:
            self.shell.execute("echo hi")
        self.assertEqual(ctx.exception.code, "TERMINAL_CLOSED")
        self.assertFalse(self.shell.alive)

    # ------------------------------------------------------------ 后台任务

    def test_background_job_runs_waits_and_reports(self) -> None:
        started = self.shell.run_background("for i in 1 2 3; do echo tick $i; sleep 0.2; done")
        self.assertTrue(started["job_id"])
        state = self.shell.job_status(started["job_id"])
        self.assertEqual(state["status"], "running")
        self.assertFalse(state["finished"])
        state = self.shell.job_status(started["job_id"], wait_seconds=10)
        self.assertEqual(state["status"], "succeeded")
        self.assertTrue(state["finished"])
        self.assertEqual(state["exit_code"], 0)
        self.assertEqual(state["output"].splitlines(), ["tick 1", "tick 2", "tick 3"])

    def test_background_logs_live_beside_the_workspace(self) -> None:
        started = self.shell.run_background("echo from-job")
        self.shell.job_status(started["job_id"], wait_seconds=10)
        log = Path(started["log_path"])
        self.assertEqual(log.name, f"{started['job_id']}.log")
        self.assertFalse(log.is_relative_to(self.workspace), "日志不能落在工作区里（会进补丁）")
        self.assertEqual(log.read_text(encoding="utf-8").strip(), "from-job")

    def test_background_job_failure_and_kill(self) -> None:
        failing = self.shell.run_background("echo boom; exit 7")
        state = self.shell.job_status(failing["job_id"], wait_seconds=10)
        self.assertEqual((state["status"], state["exit_code"]), ("failed", 7))

        sleeping = self.shell.run_background("sleep 30")
        state = self.shell.job_kill(sleeping["job_id"])
        self.assertEqual(state["status"], "killed")
        self.assertTrue(state["finished"])

    def test_background_job_is_stopped_at_its_age_limit(self) -> None:
        job = self.shell.run_background("sleep 20", max_seconds=1)
        state = self.shell.job_status(job["job_id"], wait_seconds=6)
        self.assertEqual(state["status"], "timed_out")

    def test_background_job_cap(self) -> None:
        for _ in range(4):
            self.shell.run_background("sleep 30")
        with self.assertRaises(AgentError) as ctx:
            self.shell.run_background("sleep 30")
        self.assertEqual(ctx.exception.code, "JOB_LIMIT")

    def test_unknown_job(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.shell.job_status("job-nope")
        self.assertEqual(ctx.exception.code, "JOB_UNKNOWN")

    def test_close_stops_every_job_and_is_idempotent(self) -> None:
        job = self.shell.run_background("sleep 30")
        self.shell.close()
        self.shell.close()
        state = self.shell.job_status(job["job_id"])
        self.assertEqual(state["status"], "killed")

    def test_job_output_tail_is_bounded(self) -> None:
        job = self.shell.run_background("for i in $(seq 1 3000); do echo \"row $i padded with some text\"; done")
        state = self.shell.job_status(job["job_id"], wait_seconds=20)
        self.assertEqual(state["status"], "succeeded")
        self.assertTrue(state["truncated"])
        self.assertLessEqual(len(state["output"]), JOB_OUTPUT_CHARS)
        self.assertTrue(state["output"].rstrip().endswith("row 3000 padded with some text"), "日志保尾")

    def test_background_inherits_the_session_state(self) -> None:
        self.shell.execute("export FROM_SESSION=yes")
        job = self.shell.run_background("echo job-saw-$FROM_SESSION")
        state = self.shell.job_status(job["job_id"], wait_seconds=10)
        self.assertEqual(state["output"].strip(), "job-saw-yes")


class TerminalRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = WorkspaceSandbox(Path(self._tmp.name) / "ws")
        self.specs = {spec.name: spec for spec in build_general_tools(self.sandbox, fetcher=None)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_terminal_registered_as_write_effect(self) -> None:
        self.assertIn("terminal", self.specs)
        self.assertEqual(self.specs["terminal"].effect, "write")

    def test_job_control_sits_right_after_terminal(self) -> None:
        self.assertEqual(GENERAL_TOOLS.index("job_control"), GENERAL_TOOLS.index("terminal") + 1)
        self.assertEqual(self.specs["job_control"].effect, "write")

    def test_terminal_in_chat_write_tools(self) -> None:
        from flowagent.chat_tools import WRITE_TOOLS, APPROVAL_TOOLS
        self.assertIn("terminal", WRITE_TOOLS)
        self.assertIn("job_control", WRITE_TOOLS)
        self.assertIn("terminal", APPROVAL_TOOLS)

    def test_terminal_in_pinned_general_tools(self) -> None:
        self.assertIn("terminal", GENERAL_TOOLS)
        self.assertIn("job_control", GENERAL_TOOLS)

    def test_terminal_in_general_research_whitelist(self) -> None:
        from flowagent.demo.fixtures import SCENARIOS
        scenario = SCENARIOS["general-research"]
        for name in ("terminal", "job_control"):
            self.assertIn(name, scenario.allowed_tools)
            self.assertIn(name, scenario.grant["allowed_tools"])

    def test_terminal_contract_versions(self) -> None:
        self.assertEqual(self.specs["terminal"].version, "2.0")
        self.assertEqual(self.specs["run_command"].version, "1.1")
        names = {param.name for param in self.specs["terminal"].params}
        self.assertEqual(names, {"command", "timeout_seconds", "run_in_background"})
        deadline = next(param for param in self.specs["terminal"].params if param.name == "timeout_seconds")
        self.assertEqual((deadline.minimum, deadline.maximum), (1, 900))

    # Fixed echo commands in a temporary workspace. Opt in only for this
    # test so hosts without Seatbelt can exercise the real execution path.
    @mock.patch.dict(os.environ, {"FCODE_ALLOW_UNJAILED_SHELL": "1"})
    def test_background_job_through_the_tool(self) -> None:
        from flowagent.tools.registry import ToolRegistry

        registry = ToolRegistry([self.specs["terminal"], self.specs["job_control"]])
        started = registry.execute(
            "terminal", {"command": "echo hi-from-job", "run_in_background": True},
        ).result
        self.assertTrue(started["job_id"])
        self.assertIsNone(started["exit_code"])
        state = registry.execute(
            "job_control", {"job_id": started["job_id"], "action": "wait", "wait_seconds": 10},
        ).result
        self.assertEqual(state["status"], "succeeded")
        self.assertEqual(state["output"].strip(), "hi-from-job")
        again = registry.execute("job_control", {"job_id": started["job_id"]}).result
        self.assertEqual(again["status"], "succeeded")

    def test_job_control_before_any_terminal_call(self) -> None:
        with self.assertRaises(AgentError) as ctx:
            self.specs["job_control"].handler({"job_id": "job-1"})
        self.assertEqual(ctx.exception.code, "JOB_UNKNOWN")

    @mock.patch.dict(os.environ, {"FCODE_ALLOW_UNJAILED_SHELL": "0"})
    def test_shell_is_confined_where_the_host_can_confine_it(self) -> None:
        import flowagent.tools.general.tools as tools_module
        from flowagent.tools.general.exec import jail_available

        with mock.patch.object(tools_module, "jail_available", return_value=False):
            specs = {spec.name: spec for spec in build_general_tools(self.sandbox, fetcher=None)}
        # 没有隔离能力：起进程之前就明确拒绝，而不是悄悄给一个敞开的 shell。
        with self.assertRaises(AgentError) as ctx:
            specs["terminal"].handler({"command": "echo hi"})
        self.assertEqual(ctx.exception.code, "TERMINAL_JAIL_UNAVAILABLE")
        self.assertIn("FCODE_ALLOW_UNJAILED_SHELL", ctx.exception.message)

        # 主机显式放开 → 可用。
        with mock.patch.dict(os.environ, {"FCODE_ALLOW_UNJAILED_SHELL": "1"}):
            self.assertEqual(specs["terminal"].handler({"command": "echo open"})["output"], "open\n")

        # 默认（跟随主机）。
        run = self.specs["terminal"].handler
        if jail_available():
            self.assertTrue(run({"command": "echo default"})["jailed"])
        else:
            with self.assertRaises(AgentError) as denied:
                run({"command": "echo default"})
            self.assertEqual(denied.exception.code, "TERMINAL_JAIL_UNAVAILABLE")

    def test_teardowns_receive_the_shell_close(self) -> None:
        teardowns: list = []
        specs = {spec.name: spec for spec in build_general_tools(
            self.sandbox, fetcher=None, teardowns=teardowns, terminal_jail=False,
        )}
        self.assertEqual(teardowns, [], "没有起过 terminal 之前不登记")
        specs["terminal"].handler({"command": "echo x"})
        self.assertEqual(len(teardowns), 1)
        teardowns[0]()
        with self.assertRaises(AgentError) as ctx:
            specs["terminal"].handler({"command": "echo x"})
        self.assertEqual(ctx.exception.code, "TERMINAL_CLOSED")


if __name__ == "__main__":
    unittest.main()
