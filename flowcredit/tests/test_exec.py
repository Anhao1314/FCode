"""共享执行底座：头尾保留、真截止时间、进程组回收、凭据剥离、越狱启动。

这一层被三条路径共用（run_command / terminal / 后台任务）。旧实现里每条路径
各有一份读取逻辑，持久 shell 那份是阻塞 readline——超时与输出归属的 bug 正是
从这里长出来的。把这些事实钉在这一层，三条路径就共享同一组不变量。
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
from flowagent.tools.general import exec as exec_module  # noqa: E402
from flowagent.tools.general.exec import (  # noqa: E402
    MAX_OUTPUT_BYTES,
    OUTPUT_HEAD_BYTES,
    OUTPUT_TAIL_BYTES,
    Drain,
    build_launch,
    command_env,
    decode,
    exit_code_of,
    kill_group,
    read_until,
    stop,
)

HAVE_PGREP = subprocess.run(["which", "pgrep"], capture_output=True).returncode == 0


class DrainTests(unittest.TestCase):
    def test_short_output_is_one_piece(self) -> None:
        drain = Drain(10, 10)
        drain.feed(b"hello")
        data, truncated = drain.data()
        self.assertEqual(data, b"hello")
        self.assertFalse(truncated)

    def test_windows_that_just_touch_do_not_drop_bytes(self) -> None:
        drain = Drain(4, 4)
        drain.feed(b"abcdefgh")
        data, truncated = drain.data()
        self.assertEqual(data, b"abcdefgh", "头尾恰好相接时不能丢中间")
        self.assertFalse(truncated)

    def test_overlap_is_reassembled_not_duplicated(self) -> None:
        drain = Drain(6, 6)
        drain.feed(b"abcdefgh")
        data, truncated = drain.data()
        self.assertEqual(data, b"abcdefgh")
        self.assertFalse(truncated)

    def test_middle_is_dropped_and_counted(self) -> None:
        drain = Drain(4, 4)
        drain.feed(b"1234567890")
        data, truncated = drain.data()
        self.assertTrue(truncated)
        self.assertTrue(data.startswith(b"1234"))
        self.assertTrue(data.endswith(b"7890"))
        self.assertIn(b"2 bytes omitted", data)

    def test_total_counts_everything_even_when_not_retained(self) -> None:
        drain = Drain(2, 2)
        for _ in range(5):
            drain.feed(b"abcdef")
        self.assertEqual(drain.total, 30)


class ReadUntilTests(unittest.TestCase):
    def test_returns_finished_on_eof(self) -> None:
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        os.write(write_fd, b"payload")
        os.close(write_fd)
        drain = Drain(64)
        self.assertEqual(read_until({read_fd: drain}, timeout=2, finished=lambda: drain.eof), "finished")
        self.assertEqual(drain.data()[0], b"payload")

    def test_deadline_is_real_for_a_silent_fd(self) -> None:
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        started = time.monotonic()
        outcome = read_until({read_fd: Drain(64)}, timeout=0.4, finished=lambda: False)
        self.assertEqual(outcome, "timeout")
        self.assertLess(time.monotonic() - started, 2.0, "静默 fd 不能越过截止时间")

    def test_quiet_window_stops_an_orphan_writer(self) -> None:
        """命令退出后遗留的进程还在写 stdout：读取必须在一段固定窗口后停止。"""
        process = subprocess.Popen(
            ["/bin/bash", "-c", "(sleep 5; echo late) & echo early"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        self.addCleanup(lambda: process.stdout and process.stdout.close())
        assert process.stdout is not None
        drain = Drain(64)
        started = time.monotonic()
        outcome = read_until(
            {process.stdout.fileno(): drain}, timeout=10,
            finished=lambda: process.poll() is not None, quiet=0.3, poll=0.05,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(outcome, "finished")
        self.assertLess(elapsed, 2.0, "quiet 窗口是总时长，不是空闲时长")
        self.assertIn(b"early", drain.data()[0])


class ProcessTests(unittest.TestCase):
    def test_exit_code_of_a_signal(self) -> None:
        process = subprocess.Popen(["/bin/bash", "-c", "kill -TERM $$"])
        process.wait()
        self.assertEqual(process.returncode, -15)
        self.assertEqual(exit_code_of(process.returncode), 143)
        self.assertEqual(exit_code_of(None), 1)
        self.assertEqual(exit_code_of(0), 0)

    @unittest.skipUnless(HAVE_PGREP, "pgrep is required")
    def test_stop_kills_the_whole_group(self) -> None:
        process = subprocess.Popen(
            ["/bin/bash", "-c", "sleep 9.876 & wait"],
            start_new_session=True,
        )
        time.sleep(0.2)
        code = stop(process)
        self.assertIsNotNone(code)
        listing = subprocess.run(["pgrep", "-f", "sleep 9.876"], capture_output=True, text=True)
        self.assertEqual(listing.stdout.strip(), "", "组里的子进程也必须死")

    @unittest.skipUnless(HAVE_PGREP, "pgrep is required")
    def test_interrupt_gives_the_command_a_chance_to_clean_up(self) -> None:
        script = "trap 'echo cleaned; exit 0' INT; sleep 9.876 & wait"
        process = subprocess.Popen(["/bin/bash", "-c", script], start_new_session=True,
                                   stdout=subprocess.PIPE, text=True)
        time.sleep(0.3)
        code = stop(process, interrupt=True, grace=3)
        out = process.stdout.read() if process.stdout else ""
        if process.stdout:
            process.stdout.close()
        self.assertIn("cleaned", out, "SIGINT 让命令打印收尾信息")
        self.assertEqual(code, 0)

    def test_kill_group_tolerates_a_dead_process(self) -> None:
        process = subprocess.Popen(["/bin/echo", "x"], stdout=subprocess.DEVNULL)
        process.wait()
        kill_group(process)  # 不抛异常


class EnvironmentTests(unittest.TestCase):
    def test_provider_credentials_are_stripped_and_git_identity_added(self) -> None:
        base = {
            "OPENAI_API_KEY": "sk-x",
            "DEEPSEEK_API_KEY": "d-x",
            "KIMI_TOKEN": "k-x",
            "ANTHROPIC_KEY": "a-x",
            "PATH": "/usr/bin",
            "KEEP": "1",
        }
        env = command_env(base)
        self.assertEqual(env, {
            "PATH": "/usr/bin",
            "KEEP": "1",
            "GIT_AUTHOR_NAME": "fcode-runtime",
            "GIT_AUTHOR_EMAIL": "runtime@fcode.local",
            "GIT_COMMITTER_NAME": "fcode-runtime",
            "GIT_COMMITTER_EMAIL": "runtime@fcode.local",
        })

    def test_an_explicit_base_is_not_merged_with_the_host(self) -> None:
        """持久 shell 用它保持 unset：上一轮删掉的变量不能被宿主环境复活。"""
        with mock.patch.dict(os.environ, {"HOST_ONLY": "1"}, clear=False):
            env = command_env({"PATH": "/usr/bin"})
        self.assertNotIn("HOST_ONLY", env)

    def test_default_base_is_an_allowlist_of_the_host(self) -> None:
        """REFORM-00：起点是宿主环境的**白名单**，不是"宿主环境减去已知密钥名"。

        旧断言钉的是任意宿主变量（HOST_ONLY）原样透传；现在透传的只有
        ENV_ALLOWLIST 与宿主显式点名的名字——没听说过的变量名同样不传。
        """
        # 取有辨识度的假值：短字符串（"1"）会和合法变量的值撞车
        names = {"HOST_ONLY": "host-only-value-0123456789", "OPENAI_API_KEY": "sk-fake-0123456789",
                 "NOBODY_HEARD_OF_THIS": "unheard-value-0123456789"}
        with mock.patch.dict(os.environ, names, clear=False):
            env = command_env()
            self.assertNotIn("HOST_ONLY", env)
            self.assertNotIn("NOBODY_HEARD_OF_THIS", env)
            self.assertNotIn("OPENAI_API_KEY", env)
            self.assertTrue(all(value not in env.values() for value in names.values()))
            if "PATH" in os.environ:
                self.assertEqual(env["PATH"], os.environ["PATH"], "工具链需要的变量照传")
            # 宿主显式点名之后才放行；形态不合法的名字不生效
            with mock.patch.dict(os.environ, {"FCODE_TOOL_ENV_ALLOW": "HOST_ONLY, BAD-NAME"}):
                allowed = command_env()
            self.assertEqual(allowed["HOST_ONLY"], "host-only-value-0123456789")


class BuildLaunchTests(unittest.TestCase):
    def test_unjailed_launch_is_a_plain_argv(self) -> None:
        launch = build_launch(["echo", "hi"], Path("/tmp"), jail=False)
        self.assertEqual(launch.argv, ("echo", "hi"))
        self.assertFalse(launch.jailed)
        self.assertIn("GIT_AUTHOR_NAME", launch.env)

    def test_jailed_launch_wraps_in_sandbox_exec(self) -> None:
        if not exec_module.jail_available():
            self.skipTest("this host cannot confine a process")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            launch = build_launch(["/bin/bash", "-c", "true"], root, jail=True)
            self.assertTrue(launch.jailed)
            self.assertEqual(launch.argv[0], "/usr/bin/sandbox-exec")
            self.assertIn("(deny default)", launch.argv[2])
            self.assertIn(str(root.resolve()), launch.argv[2])
            self.assertEqual(launch.env["HOME"], str(root.resolve() / ".shell-home"))
            self.assertEqual(launch.env["TMPDIR"], str(root.resolve() / ".shell-tmp"))
            self.assertTrue((root / ".shell-home").is_dir())

    def test_jail_on_a_host_that_cannot_confine_is_a_refusal(self) -> None:
        with mock.patch.object(exec_module, "jail_available", return_value=False):
            with self.assertRaises(AgentError) as ctx:
                build_launch(["true"], Path("/tmp"), jail=True)
        self.assertEqual(ctx.exception.code, "JAIL_UNAVAILABLE")

    def test_a_path_with_quotes_cannot_break_out_of_the_profile(self) -> None:
        if not exec_module.jail_available():
            self.skipTest("this host cannot confine a process")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ws"evil'
            launch = build_launch(["true"], root, jail=True)
            self.assertIn('\\"', launch.argv[2])

    def test_decode_is_lossless_for_utf8_and_tolerant_otherwise(self) -> None:
        self.assertEqual(decode("中文".encode("utf-8")), "中文")
        self.assertEqual(decode(b"\xff\xfe"), "\ufffd\ufffd")


class SizingTests(unittest.TestCase):
    def test_windows_add_up_to_the_cap(self) -> None:
        self.assertEqual(OUTPUT_HEAD_BYTES + OUTPUT_TAIL_BYTES, MAX_OUTPUT_BYTES)
        self.assertGreater(OUTPUT_TAIL_BYTES, 0, "失败摘要在结尾，尾部窗口不能为零")


if __name__ == "__main__":
    unittest.main()