"""Exercise the same launcher, two-level checkout and local state as a user."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from server_harness import ROOT, free_port, request


class LocalProductTest(unittest.TestCase):
    def test_launcher_keeps_audit_and_runs_in_the_selected_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / "state"
            port = free_port()
            url = f"http://127.0.0.1:{port}/api/"
            cmd = [sys.executable, "-B", str(ROOT / "scripts/start_fcode.py"),
                   "--state-dir", str(state), "--port", str(port)]
            env = {"HOME": tmp, "PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
            if "SYSTEMROOT" in os.environ:
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

            def api(endpoint, payload=None):
                kwargs = {} if payload is None else {"method": "POST", "body": json.dumps(payload).encode()}
                status, raw = request(url + endpoint, **kwargs)
                self.assertEqual(status, 200, raw)
                return json.loads(raw)

            with tempfile.TemporaryFile() as log:
                server = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
                try:
                    deadline = time.monotonic() + 30
                    while True:
                        if server.poll() is not None or time.monotonic() >= deadline:
                            log.seek(0)
                            self.fail(log.read()[-1500:])
                        try:
                            health = api("health")
                            break
                        except OSError:
                            time.sleep(.1)
                    self.assertTrue(health["live"])
                    identity = health["identity"]
                    self.assertEqual(identity["workspaceRoot"], str(ROOT.parent))
                    self.assertEqual(identity["runtimeRoot"]["resolved"], str(ROOT / "src"))
                    self.assertEqual(identity["stateRoot"]["runs"], str(state / "runs"))
                    self.assertEqual(api("gov/cases")["items"], [])
                    if os.name == "posix":
                        other = subprocess.run(cmd[:-1] + [str(free_port())], env=env,
                                               capture_output=True, timeout=10)
                        self.assertNotEqual(other.returncode, 0)
                        self.assertIn(b"already using", other.stderr)
                    target = (ROOT / "fixtures/demo-target").relative_to(ROOT.parent).as_posix()
                    job = api("audit/run", {"target": target})
                    deadline = time.monotonic() + 45
                    while time.monotonic() < deadline:
                        result = api("audit/jobs/" + job["job_id"])
                        if result["status"] != "running":
                            break
                        time.sleep(.1)
                    self.assertEqual(result["status"], "done", result)
                    self.assertEqual(identity["stateRoot"]["audit"], str(state / "audit"))
                    self.assertTrue((state / "audit/episodes.sqlite").is_file())
                    self.assertTrue((state / "audit" / result["audit_id"] / "audit-bundle.json").is_file())
                    self.assertEqual([b["audit_id"] for b in api("audit/bundles")["bundles"]],
                                     [result["audit_id"]])
                finally:
                    server.terminate()
                    server.wait(timeout=10)
