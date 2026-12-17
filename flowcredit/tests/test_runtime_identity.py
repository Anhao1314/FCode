"""R3: actual loaded runtime identity, root separation and fail-closed mismatch."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))
sys.path.insert(0, str(ROOT / "tests"))

import runtime_identity  # noqa: E402
from server_harness import ConsoleServer, request  # noqa: E402


class RuntimeIdentityUnitTests(unittest.TestCase):
    def test_identity_distinguishes_roots_and_detects_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp).resolve()
            src = base / "runtime"
            pkg = src / "flowagent"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
            (pkg / "chat.py").write_text("x = 1\n", encoding="utf-8")
            frontend = base / "viewer"
            frontend.mkdir()
            (frontend / "index.html").write_text("<html></html>", encoding="utf-8")
            records_ok = [
                {"name": "flowagent", "file": str(pkg / "__init__.py")},
                {"name": "flowagent.chat", "file": str(pkg / "chat.py")},
            ]
            identity = runtime_identity.build_identity(
                workspace_root=base / "workspace",
                runtime_root=src,
                frontend_root=frontend,
                runs_dir=base / "state" / "runs",
                config_dir=base / "state" / "config",
                loaded_modules=records_ok,
            )
            self.assertEqual(identity["status"], "ok")
            self.assertEqual(identity["runtimeRoot"]["resolved"], str(src.resolve()))
            self.assertEqual(identity["runtimeRoot"]["packageFile"], str((pkg / "__init__.py").resolve()))
            self.assertEqual(identity["runtimeRoot"]["version"], "9.9.9")
            self.assertEqual(identity["frontendRoot"]["path"], str(frontend.resolve()))
            self.assertEqual(identity["stateRoot"]["state"], str((base / "state").resolve()))
            self.assertTrue(identity["build"]["id"])
            (frontend / "gov_cases.py").write_text("revision = 2", encoding="utf-8")
            changed = runtime_identity.build_identity(
                workspace_root=base / "workspace", runtime_root=src, frontend_root=frontend,
                runs_dir=base / "state" / "runs", config_dir=base / "state" / "config",
                loaded_modules=records_ok,
            )
            self.assertNotEqual(changed["build"]["id"], identity["build"]["id"])
            self.assertNotEqual(changed["serverRoot"]["digest"], identity["serverRoot"]["digest"])
            self.assertEqual(changed["frontendRoot"], identity["frontendRoot"])

            wrong = base / "old-runtime" / "flowagent"
            wrong.mkdir(parents=True)
            wrong_file = wrong / "chat.py"
            wrong_file.write_text("x = 2\n", encoding="utf-8")
            records_bad = records_ok + [
                {"name": "flowagent.chat_answer", "file": str(wrong_file)},
            ]
            mismatch = runtime_identity.build_identity(
                workspace_root=base / "workspace",
                runtime_root=src,
                frontend_root=frontend,
                runs_dir=base / "state" / "runs",
                config_dir=base / "state" / "config",
                loaded_modules=records_bad,
            )
            self.assertEqual(mismatch["status"], "mismatch")
            self.assertEqual(mismatch["mismatches"][0]["name"], "flowagent.chat_answer")
            self.assertIn("outside expected", runtime_identity.mismatch_summary(mismatch))

    def test_runtime_refuses_preloaded_wrong_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            other = pathlib.Path(tmp) / "old" / "src" / "flowagent"
            other.mkdir(parents=True)
            (other / "__init__.py").write_text("__version__='old'\n", encoding="utf-8")
            script = "\n".join([
                "import json, pathlib, sys",
                f"sys.path.insert(0, {str(ROOT / 'src')!r})",
                f"sys.path.insert(0, {str(ROOT / 'viewer')!r})",
                "import flowagent",
                "import console_runtime",
                "try:",
                f"    console_runtime.Runtime(pathlib.Path({str(ROOT)!r}), runtime_root=pathlib.Path({str(pathlib.Path(tmp) / 'old')!r}))",
                "    print(json.dumps({'raised': False}))",
                "except Exception as error:",
                "    print(json.dumps({'raised': True, 'message': str(error)}))",
            ])
            done = subprocess.run(
                [sys.executable, "-B", "-c", script],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            payload = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertTrue(payload["raised"])
            self.assertIn("RUNTIME_IDENTITY_MISMATCH", payload["message"])


class ServerIdentityTests(unittest.TestCase):
    def test_health_reports_actual_loaded_runtime_and_workspace_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            server = ConsoleServer(
                runs_dir=base / "state" / "runs",
                config_dir=base / "state" / "config",
                extra_args=["--runtime-root", str(ROOT / "src")],
                timeout=30,
            )
            try:
                server.start()
                status, raw = request(server.url("/api/health"))
                self.assertEqual(status, 200, raw)
                health = json.loads(raw)
                self.assertTrue(health["ok"])
                self.assertTrue(health["live"])
                identity = health["identity"]
                self.assertEqual(identity["status"], "ok")
                self.assertEqual(identity["workspaceRoot"], str(ROOT.resolve()))
                self.assertEqual(identity["runtimeRoot"]["resolved"], str((ROOT / "src").resolve()))
                self.assertEqual(
                    pathlib.Path(identity["runtimeRoot"]["packageFile"]).resolve(),
                    (ROOT / "src" / "flowagent" / "__init__.py").resolve(),
                )
                self.assertEqual(identity["frontendRoot"]["path"], str((ROOT / "viewer").resolve()))
                self.assertEqual(identity["stateRoot"]["runs"], str((base / "state" / "runs").resolve()))
                self.assertEqual(identity["mismatches"], [])
                self.assertTrue(identity["runtimeRoot"]["digest"])
                self.assertTrue(identity["frontendRoot"]["digest"])
                key_files = {item["name"]: item["file"] for item in identity["runtimeRoot"]["keyModules"]}
                self.assertEqual(
                    pathlib.Path(key_files["flowagent"]).resolve(),
                    (ROOT / "src" / "flowagent" / "__init__.py").resolve(),
                )
                # The live run module loaded by the process is the candidate's.
                self.assertEqual(
                    pathlib.Path(key_files["flowagent.runtime.loop"]).resolve().parent,
                    (ROOT / "src" / "flowagent" / "runtime").resolve(),
                )
            finally:
                server.stop()

    def test_server_reports_unavailable_on_mismatch_instead_of_mixing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            other = base / "old" / "src" / "flowagent"
            other.mkdir(parents=True)
            (other / "__init__.py").write_text("__version__='old'\n", encoding="utf-8")
            script = "\n".join([
                "import json, pathlib, sys",
                f"sys.path.insert(0, {str(ROOT / 'src')!r})",
                f"sys.path.insert(0, {str(ROOT / 'viewer')!r})",
                "import flowagent",
                "import server",
                f"httpd = server.create_server(repo=pathlib.Path({str(ROOT)!r}), "
                f"runtime_root=pathlib.Path({str(base / 'old')!r}), port=0, host='127.0.0.1')",
                "mgr = server.Handler.manager",
                "print(json.dumps({'live': mgr.runtime is not None, "
                "'error': mgr.runtime_error, 'status': mgr.identity.get('status'), "
                "'mismatch_count': len(mgr.identity.get('mismatches') or [])}))",
                "httpd.server_close()",
            ])
            done = subprocess.run(
                [sys.executable, "-B", "-c", script],
                capture_output=True, text=True, timeout=30,
                env={**__import__("os").environ},
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            payload = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertFalse(payload["live"])
            self.assertEqual(payload["status"], "mismatch")
            self.assertGreaterEqual(payload["mismatch_count"], 1)
            self.assertIn("RUNTIME_IDENTITY_MISMATCH", payload["error"])


if __name__ == "__main__":
    unittest.main()
