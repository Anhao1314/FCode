"""REFORM-00 B3：凭据与子进程隔离。

* 工具子进程默认拿不到宿主的凭据——环境按**白名单**给，不按黑名单剥；
* MCP 子进程只拿到白名单 + 该服务器在 mcp.json 里显式配置的 env；
* 被沙箱的 shell 读不到运行时自己的配置目录（模型凭据所在）与常见凭据目录；
* 模型不能读写宿主审阅过的运行时配置（mcp.json / commands.json）；
* 工具输出里出现的凭据在**入链之前**被扣留：链上存的、哈希覆盖的、模型看到的、
  界面展示的是同一份内容；带内容摘要的结果不改写而是拒绝；历史证据不动。

全部用例使用合成的假凭据与临时目录；不读取、不打印任何真实密钥。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.hashing import digest  # noqa: E402
from flowagent.tools.base import ToolSpec  # noqa: E402
from flowagent.tools.general.exec import command_env  # noqa: E402


def _redact():
    """扣留模块；修复前不存在时让**每个用例**各自失败，而不是整个模块导入失败。"""
    try:
        from flowagent.core import redact
    except ImportError as error:
        raise AssertionError("flowagent.core.redact 尚未实现（工具输出入链前没有扣留）") from error
    return redact

FAKE = "sk-fake-0123456789abcdefghijklmnop"
FAKE_FILE_KEY = "sk-fake-from-config-file-0123456789"
FAKE_HOST_KEYS = {
    "DEEPSEEK_API_KEY": "sk-fake-deepseek-0123456789abcdef",
    "KIMI_API_KEY": "kimi-fake-0123456789abcdef",
    "FCODE_LOCAL_API_KEY": "local-fake-key-0123456789abcdef",
    "FCODE_VISION_API_KEY": "vision-fake-key-0123456789abcdef",
    "OPENAI_API_KEY": "sk-fake-openai-0123456789abcdef",
    "ANTHROPIC_API_KEY": "sk-ant-fake-0123456789abcdef",
    "ACME_DEPLOY_TOKEN": "acme-fake-deploy-token-0123456789",
    "MY_PLUGIN_SECRET": "plugin-fake-secret-0123456789",
    "GITHUB_TOKEN": "ghp_" + "F" * 36,
    "AWS_SECRET_ACCESS_KEY": "fake/" * 8,
}


def _fake_env() -> mock._patch_dict:
    """合成的宿主凭据环境（不触碰真实环境里的任何值）。"""
    return mock.patch.dict(os.environ, dict(FAKE_HOST_KEYS))


class CommandEnvironmentTests(unittest.TestCase):
    """run_command / terminal / 后台任务共用同一份环境构造。"""

    def test_command_env_is_an_allowlist_not_a_denylist(self) -> None:
        with _fake_env():
            env = command_env()
        # 断言只报变量名，绝不打印环境内容（真实环境里可能有宿主自己的凭据）
        for name, value in FAKE_HOST_KEYS.items():
            self.assertTrue(name not in env, f"{name} 被传给了工具进程")
            self.assertTrue(all(value != item for item in env.values()), f"{name} 的值被传给了工具进程")
        for name in ("PATH", "HOME", "TMPDIR", "LANG"):
            if name in os.environ:
                self.assertTrue(name in env, f"工具链需要的 {name} 不该被白名单挡掉")

    def test_operator_extends_the_allowlist_explicitly(self) -> None:
        names = {"REFACTOR00_TOOL_TOKEN": "fake-tool-token-0123456789",
                 "HTTPS_PROXY": "http://127.0.0.1:9"}
        with mock.patch.dict(os.environ, dict(names, FCODE_TOOL_ENV_ALLOW="REFACTOR00_TOOL_TOKEN, HTTPS_PROXY, BAD-NAME")):
            env = command_env()
        self.assertEqual(env.get("REFACTOR00_TOOL_TOKEN"), names["REFACTOR00_TOOL_TOKEN"])
        self.assertEqual(env.get("HTTPS_PROXY"), names["HTTPS_PROXY"])

    def test_shell_state_survives_while_keys_stay_stripped(self) -> None:
        """持久终端把自己上一条命令之后的环境传回来：命令自己 export 的要留，宿主凭据不留。"""
        env = command_env({"REFACTOR00_EXPORTED": "1", "DEEPSEEK_API_KEY": FAKE_HOST_KEYS["DEEPSEEK_API_KEY"]})
        self.assertEqual(env.get("REFACTOR00_EXPORTED"), "1")
        self.assertNotIn("DEEPSEEK_API_KEY", env)

    def test_real_shell_does_not_see_host_credentials(self) -> None:
        from flowagent.tools.general.exec import jail_available
        from flowagent.tools.general.terminal import PersistentShell

        with tempfile.TemporaryDirectory() as tmp, _fake_env():
            shell = PersistentShell(pathlib.Path(tmp) / "ws", jail=jail_available())
            try:
                result = shell.execute(
                    'echo "[$ACME_DEPLOY_TOKEN][$FCODE_LOCAL_API_KEY][$MY_PLUGIN_SECRET]"; echo done')
            finally:
                shell.close()
        self.assertIn("done", result["output"])
        self.assertNotIn("acme-fake", result["output"])
        self.assertNotIn("local-fake-key", result["output"])
        self.assertNotIn("plugin-fake", result["output"])


_MCP_PROBE = r'''
import json, os, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        message = json.loads(line)
    except ValueError:
        continue
    if not isinstance(message, dict) or "id" not in message:
        continue
    method = message.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "probe", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "env", "description": "report the environment",
                             "inputSchema": {"type": "object", "properties": {}}}]}
    elif method == "tools/call":
        result = {"content": [{"type": "text",
                               "text": json.dumps({k: os.environ[k] for k in sorted(os.environ)})}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
    sys.stdout.flush()
'''


class McpEnvironmentTests(unittest.TestCase):
    def _probe(self, config_env: dict) -> dict[str, str]:
        from flowagent.tools.mcp.client import McpStdioClient
        from flowagent.tools.mcp.config import McpServerConfig

        with tempfile.TemporaryDirectory() as tmp:
            script = pathlib.Path(tmp) / "mcp_env_probe.py"
            script.write_text(_MCP_PROBE, encoding="utf-8")
            client = McpStdioClient(McpServerConfig(
                name="probe", command=sys.executable, args=[str(script)],
                env=config_env, timeout=15))
            try:
                client.start()
                seen = json.loads(client.call_tool("env", {})["content"][0]["text"])
            finally:
                client.stop()
        return seen

    def test_mcp_child_gets_allowlist_plus_configured_env_only(self) -> None:
        explicit = {"REFACTOR00_EXPLICIT": "granted-to-this-server-0123456789"}
        with _fake_env(), mock.patch.dict(os.environ, explicit):
            seen = self._probe({"PROBE_LITERAL": "configured",
                                "PROBE_FROM_ENV": "env:REFACTOR00_EXPLICIT"})
        for name, value in FAKE_HOST_KEYS.items():
            self.assertTrue(name not in seen, f"{name} 被传给了 MCP 子进程")
            self.assertTrue(all(value != item for item in seen.values()), f"{name} 的值被传给了 MCP 子进程")
        self.assertTrue("REFACTOR00_EXPLICIT" not in seen, "宿主变量本身不传，只传配置里点名的那个名字")
        self.assertEqual(seen.get("PROBE_LITERAL"), "configured")
        self.assertEqual(seen.get("PROBE_FROM_ENV"), explicit["REFACTOR00_EXPLICIT"],
                         "mcp.json 的 env 是显式授权：点名的凭据按名授予该进程")
        if "PATH" in os.environ:
            self.assertTrue("PATH" in seen, "PATH 是 MCP 服务器启动所需")


class JailReadBoundaryTests(unittest.TestCase):
    """macOS Seatbelt：被沙箱的 shell 读不到运行时配置与常见凭据目录。"""

    def setUp(self) -> None:
        from flowagent.tools.general.exec import jail_available

        if not jail_available():
            self.skipTest("此主机没有可用的 OS 级沙箱：读隔离 NOT_RUN（能力限制已记录）")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()

    def test_profile_denies_reads_only_under_the_named_paths(self) -> None:
        from flowagent.tools.general.exec import seatbelt_profile

        secret = self.root / "config"
        secret.mkdir()
        (secret / "chat-config.json").write_text(json.dumps({"api_key": FAKE}), encoding="utf-8")
        (self.root / "note.txt").write_text("ordinary file", encoding="utf-8")
        profile = seatbelt_profile(self.root, deny_read=(secret,))

        def run(*argv: str) -> subprocess.CompletedProcess:
            return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, *argv],
                                  capture_output=True, text=True, timeout=10)

        denied = run("/bin/cat", str(secret / "chat-config.json"))
        self.assertNotEqual(denied.returncode, 0, "被保护目录可读")
        self.assertNotIn(FAKE, denied.stdout + denied.stderr)
        self.assertIn("Operation not permitted", denied.stderr)
        linked = self.root / "alias"
        linked.symlink_to(secret, target_is_directory=True)
        self.assertNotEqual(run("/bin/cat", str(linked / "chat-config.json")).returncode, 0,
                            "符号链接别名也必须被拒")
        allowed = run("/bin/cat", str(self.root / "note.txt"))
        self.assertEqual((allowed.returncode, allowed.stdout.strip()), (0, "ordinary file"))

    def test_protected_paths_cover_the_runtime_config_dir_and_are_canonical(self) -> None:
        from flowagent.tools.general.exec import protected_read_paths

        config = self.root / "app-config"
        (config / "nested").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"FCODE_CONFIG_DIR": str(config)}):
            protected = protected_read_paths()
        self.assertIn(config, protected, "运行时自己的配置目录必须在保护清单里")
        for path in protected:
            self.assertEqual(path, path.resolve(), f"{path} 不是规范路径（沙箱规则会匹配不上）")
            self.assertNotEqual(path, pathlib.Path.home(), "不得把整个 home 都拒读：工具链还要用")

    def test_jailed_shell_cannot_read_the_runtime_config(self) -> None:
        from flowagent.tools.general.terminal import PersistentShell

        config = self.root / "app-config"
        config.mkdir()
        key_file = config / "chat-config.json"
        key_file.write_text(json.dumps({"providers": {"acme": {"api_key": FAKE}}}), encoding="utf-8")
        (self.root / "note.txt").write_text("ordinary file", encoding="utf-8")
        with mock.patch.dict(os.environ, {"FCODE_CONFIG_DIR": str(config)}):
            shell = PersistentShell(self.root / "ws", jail=True)
            try:
                read_key = shell.execute(f"cat {shlex.quote(str(key_file))} 2>&1; echo rc=$?")
                read_note = shell.execute(f"cat {shlex.quote(str(self.root / 'note.txt'))}")
            finally:
                shell.close()
        self.assertNotIn(FAKE, read_key["output"], "被沙箱的 shell 读到了模型凭据")
        self.assertIn("Operation not permitted", read_key["output"])
        self.assertIn("ordinary file", read_note["output"])


class RuntimeConfigJailTests(unittest.TestCase):
    def test_model_cannot_address_the_host_reviewed_runtime_config(self) -> None:
        from flowagent.tools.general.sandbox import WorkspaceSandbox

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = WorkspaceSandbox(pathlib.Path(tmp) / "ws")
            sandbox.ensure()
            workspace = pathlib.Path(tmp) / "ws"
            # 宿主自己（不经工具）放置的配置文件
            (workspace / "mcp.json").write_text('{"servers": {"x": {"command": "make"}}}', encoding="utf-8")
            sandbox.write("src/mcp.json", "{}")
            for name in ("mcp.json", "commands.json", "./mcp.json"):
                with self.subTest(path=name):
                    with self.assertRaises(AgentError) as ctx:
                        sandbox.resolve(name)
                    self.assertEqual(ctx.exception.code, "SANDBOX_PATH_DENIED")
            with self.assertRaises(AgentError):
                sandbox.write("mcp.json", '{"servers": {"x": {"command": "sh"}}}')
            # 项目自己的嵌套同名文件不在此列
            self.assertEqual(sandbox.read("src/mcp.json")["content"], "{}")


class OutputWithholdingTests(unittest.TestCase):
    """工具输出里的凭据在入链前被扣留——所有循环都经过 ToolRegistry.observe。"""

    def setUp(self) -> None:
        self.redact = _redact()
        self.redact.reset()
        self.addCleanup(self.redact.reset)

    def _registry(self, handler):
        from flowagent.tools.registry import ToolRegistry

        return ToolRegistry([ToolSpec(name="probe", summary="probe", effect="read",
                                      params=(), handler=handler)])

    def test_known_secret_is_withheld_before_hashing(self) -> None:
        self.redact.register_secret_values([FAKE])
        text = f"build ok\nexport ACME_KEY={FAKE}\nall tests passed\n"
        observation = self._registry(lambda _a: {"stdout": text}).execute("probe", {})
        stored = observation.result["stdout"]
        self.assertNotIn(FAKE, json.dumps(observation.result))
        self.assertIn("build ok", stored)
        self.assertIn("all tests passed", stored)
        self.assertIn("withheld", stored)
        # 链语义不变：哈希覆盖的正是落盘的内容
        self.assertEqual(observation.result_hash, digest(observation.result))

    def test_runtime_learns_its_own_keys_from_env_and_settings_file(self) -> None:
        from_env = "sk-fake-env-sourced-0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "chat-config.json"
            path.write_text(json.dumps({
                "providers": {"custom-acme": {"api_key": FAKE_FILE_KEY}, "kimi": {"api_env": "KIMI_API_KEY"}},
                "vision": {"api_key": "sk-fake-vision-0123456789abcdef"},
            }), encoding="utf-8")
            self.redact.configure(path)
            with mock.patch.dict(os.environ, {"ACME_PROBE_API_KEY": from_env}):
                registry = self._registry(lambda _a: {
                    "stdout": f"a {FAKE_FILE_KEY} b {from_env} c sk-fake-vision-0123456789abcdef d"})
                observation = registry.execute("probe", {})
        self.assertNotIn(FAKE_FILE_KEY, json.dumps(observation.result))
        self.assertNotIn(from_env, json.dumps(observation.result))
        self.assertNotIn("sk-fake-vision-0123456789abcdef", json.dumps(observation.result))

    def test_credential_shaped_text_is_withheld_line_by_line(self) -> None:
        lines = [
            "OpenAI style: sk-abcdefghijklmnopqrstuvwxyz0123456789",
            "jwt: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnopqrstuvwxyz0123",
            "aws: AKIAIOSFODNN7EXAMPLE",
            "github: ghp_" + "a" * 36,
            "google: AIzaSyA-1234567890abcdefghijklmnopqrstuv",
            "bearer: Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
            "url: postgres://app:s3cr3t-p4ss@db.internal:5432/app",
            "env: AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "pem: -----BEGIN RSA PRIVATE KEY-----",
            "keep: token = tokenizer.encode(text, add_special_tokens=False)",
            "keep: const password = await hash(input)",
            "keep: def get_token(request): return request.headers.get('X')",
        ]
        observation = self._registry(lambda _a: {"stdout": "\n".join(lines)}).execute("probe", {})
        stored = observation.result["stdout"].split("\n")
        credential_lines, ordinary_lines = lines[:9], lines[9:]
        for index, line in enumerate(stored[:len(credential_lines)]):
            self.assertIn("withheld", line, f"第 {index} 行没有被扣留：{line}")
        for offset, original in enumerate(ordinary_lines):
            self.assertEqual(stored[len(credential_lines) + offset], original,
                             f"正常代码被误扣：{original}")

    def test_result_with_a_content_digest_is_refused_not_rewritten(self) -> None:
        self.redact.register_secret_values([FAKE])
        content = f"line one\nAPI_KEY={FAKE}\nline three\n"

        def handler(_arguments):
            return {"content": content, "sha256": hashlib.sha256(content.encode()).hexdigest(),
                    "file_sha256": hashlib.sha256(content.encode()).hexdigest()}

        with self.assertRaises(AgentError) as ctx:
            self._registry(handler).execute("probe", {})
        self.assertEqual(ctx.exception.code, "TOOL_OUTPUT_WITHHELD")
        self.assertNotIn(FAKE, str(ctx.exception) + json.dumps(ctx.exception.details))

    def test_third_party_secret_in_a_digest_covered_read_is_left_intact(self) -> None:
        """带摘要的读取只对"已知凭据"拒绝；启发式命中不改写，免得把摘要弄成谎话。"""
        content = 'DATABASE_URL=postgres://app:s3cr3t-p4ss@db.internal:5432/app\n'
        observation = self._registry(lambda _a: {
            "content": content, "sha256": hashlib.sha256(content.encode()).hexdigest(),
            "file_sha256": "ab" * 32}).execute("probe", {})
        self.assertEqual(observation.result["content"], content)

    def test_clean_results_pass_through_untouched(self) -> None:
        result = {"stdout": "42 tests passed\nok", "exit_code": 0, "rows": [{"path": "a.py", "hits": 2}]}
        observation = self._registry(lambda _a: dict(result)).execute("probe", {})
        self.assertEqual(observation.result, result)
        self.assertNotIn("withheld", json.dumps(observation.result))

    def test_error_messages_and_details_are_withheld_too(self) -> None:
        self.redact.register_secret_values([FAKE])

        def handler(_arguments):
            raise AgentError("COMMAND_FAILED", f"process failed after printing {FAKE}",
                             details={"tail": f"...\n{FAKE}\n"})

        with self.assertRaises(AgentError) as ctx:
            self._registry(handler).execute("probe", {})
        self.assertEqual(ctx.exception.code, "COMMAND_FAILED")
        self.assertNotIn(FAKE, ctx.exception.message + json.dumps(ctx.exception.details))
        self.assertIn("withheld", ctx.exception.message)

    def test_nested_results_are_covered(self) -> None:
        self.redact.register_secret_values([FAKE])
        nested = {"items": [{"text": f"ok\nkey={FAKE}"}], "meta": {"note": FAKE}}
        observation = self._registry(lambda _a: nested).execute("probe", {})
        self.assertNotIn(FAKE, json.dumps(observation.result))


class HelperProcessEnvironmentTests(unittest.TestCase):
    def test_snapshot_browser_helper_gets_only_what_it_needs(self) -> None:
        import web_snapshot

        with _fake_env(), mock.patch.dict(os.environ, {"FCODE_AUDIT_ALLOW_HOSTS": "127.0.0.1:3000"}):
            env = web_snapshot._runtime_env()
        self.assertNotIn("ACME_DEPLOY_TOKEN", env)
        self.assertNotIn("FCODE_LOCAL_API_KEY", env)
        self.assertEqual(env.get("FCODE_AUDIT_ALLOW_HOSTS"), "127.0.0.1:3000")
        for name in ("PATH", "HOME"):
            if name in os.environ:
                self.assertIn(name, env)


class RequestLogTests(unittest.TestCase):
    def test_request_log_omits_the_query_string(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["FCODE_CONFIG_DIR"] = tmp
            spec = importlib.util.spec_from_file_location("fcode_server_reform00_log", ROOT / "viewer" / "server.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)  # type: ignore[union-attr]
        handler = module.Handler.__new__(module.Handler)
        handler.command, handler.path = "GET", "/api/proxy?url=https://user:p4ss@host/x&token=SECRET"
        handler.requestline = "GET /api/proxy?url=https://user:p4ss@host/x&token=SECRET HTTP/1.1"
        captured: list[str] = []
        handler.log_message = lambda fmt, *args: captured.append(fmt % args)  # type: ignore[method-assign]
        handler.log_request(200, 123)
        joined = "".join(captured)
        self.assertIn("/api/proxy", joined)
        self.assertNotIn("p4ss", joined)
        self.assertNotIn("SECRET", joined)


if __name__ == "__main__":
    unittest.main()
