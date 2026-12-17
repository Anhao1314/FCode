"""R1-A: the driver's real transport sink and its retry lifecycle.

The defect was a NameError plus a run-global attempt counter. This file drives
the exact sink the driver installs against a real ``CompatClient`` and a
loopback endpoint, and checks that a second logical model call starts again at
attempt 1 (no extra reservation), while an HTTP retry does reserve exactly once.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from console_run_driver import RunDriver  # noqa: E402
from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.openai_compat import CompatClient  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

OK_BODY = {"id": "r", "choices": [{"message": {"content": "ok"}}],
           "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class _Scripted:
    def __init__(self, statuses: list[int]) -> None:
        self.pending = list(statuses)
        self.hits = 0
        pending, owner = self.pending, self

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                owner.hits += 1
                status = pending.pop(0) if pending else 200
                payload = json.dumps(OK_BODY if status == 200 else {"error": "busy"})
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                if status == 429:
                    self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(payload.encode())

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class ProviderSinkLifecycleTests(unittest.TestCase):
    def test_first_attempt_of_each_call_is_not_reserved_twice(self) -> None:
        server = _Scripted([503, 200, 200])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            self.addCleanup(store.close)
            driver = RunDriver.__new__(RunDriver)
            driver.store = store
            driver.run = SimpleNamespace(id="run-p")
            driver.limits = BudgetLimits(10, 10, 100_000, 100_000)
            driver.family_scope = ""
            provider = CompatClient(
                label="fake", api_key="k", base_url=server.base, model="m",
                timeout=5.0, max_completion_tokens=8, require_https=False,
            )
            provider.reserve_tokens = 777
            provider.reserve_cost_microusd = 333
            provider.request_sink = driver._make_provider_sink(provider)
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False):
                provider.chat("s", "u")   # 503 then 200
                provider.chat("s", "u")   # fresh call, 200 first attempt
            events = store.budget_events("task:task-run-p")
            reserves = [e for e in events if e["kind"] == "reserve_request"]
            requests = [e for e in events if e["kind"] == "provider_request"]
            self.assertEqual(server.hits, 3, "两次调用共 3 次真实请求")
            self.assertEqual(len(reserves), 1, "只有第一次调用的 HTTP 重试预留")
            self.assertEqual(reserves[0]["meta"], {"tokens": 777, "cost_microusd": 333})
            self.assertEqual(
                sorted((str((e.get("meta") or {}).get("phase"))) for e in requests),
                ["finished", "finished", "finished", "started", "started", "started"],
            )

    def test_sink_uses_live_limits_after_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            self.addCleanup(store.close)
            driver = RunDriver.__new__(RunDriver)
            driver.store = store
            driver.run = SimpleNamespace(id="run-p")
            driver.limits = BudgetLimits(5, 5, 1000, 1000)
            driver.family_scope = ""
            provider = SimpleNamespace(
                model_call_id="mc-1", reserve_tokens=2000,
                reserve_cost_microusd=2000,
            )
            sink = driver._make_provider_sink(provider)
            event = {"phase": "started", "request_id": "pr-1", "attempt": 2}
            with self.assertRaises(AgentError) as blocked:
                sink(event)
            self.assertEqual(blocked.exception.code, "BUDGET_EXCEEDED")
            driver.limits = BudgetLimits(10, 10, 100_000, 100_000)
            sink(event)
            reserves = [item for item in store.budget_events("task:task-run-p")
                        if item["kind"] == "reserve_request"]
            self.assertEqual(len(reserves), 1)
            self.assertEqual(reserves[0]["meta"]["tokens"], 2000)

    def test_context_aware_reserve_is_published_for_the_retry_sink(self) -> None:
        class _Provider:
            def __init__(self) -> None:
                self.reserve_tokens = 1
                self.reserve_cost_microusd = 1
                self.calls = 0

            def reserve(self, _context):  # noqa: ANN001, ANN201
                return 2222, 333

            def propose(self, _context):  # noqa: ANN001, ANN201
                self.calls += 1
                raise AgentError("MODEL_CALL_FAILED", "transient")

        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            self.addCleanup(store.close)
            provider = _Provider()
            harness = Harness(
                store=store, registry=ToolRegistry([]), provider=provider,
                world=None, limits=BudgetLimits(10, 10, 100_000, 100_000),
                receipts=ReceiptStore(store),
            )
            task = harness.create(
                task_id="task-p", objective="parent",
                principal="console-operator", binding={},
                allowed_tools=[], grant={},
            )
            harness.propose(task, {"round": 1, "state": {}})
            self.assertEqual(provider.calls, 2, "Harness 提案重试两次")
            self.assertEqual(provider.reserve_tokens, 2222)
            self.assertEqual(provider.reserve_cost_microusd, 333)


if __name__ == "__main__":
    unittest.main()
