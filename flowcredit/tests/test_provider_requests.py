"""REFORM-01B-1: provider request metering at the real transport boundary.

A local loopback HTTP server plays the provider (no external network, no real
model). The tests count transport attempts — 429/5xx retries, zero-byte
retries — and prove the separation the report claims:

    one logical model call  ->  model_calls = 1
    three transport attempts ->  provider_requests = 3
"""

from __future__ import annotations

import json
import os
import pathlib
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.local import LocalProvider  # noqa: E402
from flowagent.providers.openai_compat import (  # noqa: E402
    CompatClient,
    OpenAICompatProvider,
    PriceSnapshot,
)
from flowagent.runtime.budget import Budget, BudgetLimits, reconcile_budget  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

PRICE = PriceSnapshot(1000, 2000, "2026-12-06")
LIMITS = BudgetLimits(10, 10, 100_000, 100_000)
OK_BODY = {
    "id": "req-ok",
    "choices": [{"message": {"content": "ok"}}],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}


class _Scripted(BaseHTTPRequestHandler):
    """One scripted response per POST; specs live on the server object."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        spec = self.server.script.pop(0)
        if spec[0] == "close":
            self.close_connection = True
            try:
                self.connection.shutdown(2)
            except OSError:
                pass
            self.connection.close()
            return
        status, body = spec
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        if status == 429:
            self.send_header("Retry-After", "0")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # noqa: ANN002 - quiet
        pass


class _Server:
    def __init__(self, script: list[tuple]) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Scripted)
        self.httpd.script = list(script)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def _client(server: _Server, *, stream: bool = False, sink=None) -> CompatClient:
    return CompatClient(
        label="fake", api_key="test-key", base_url=server.base, model="fake-model",
        timeout=5.0, max_completion_tokens=32, require_https=False,
        stream=stream, request_sink=sink,
    )


class TransportAttemptTests(unittest.TestCase):
    def setUp(self) -> None:
        # Retries must not sleep in tests; the policy code is still exercised.
        self._env = mock.patch.dict(os.environ, {
            "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
            "FCODE_PROVIDER_RETRY_BASE_MS": "0",
        }, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)

    def _server(self, script: list[tuple]) -> _Server:
        server = _Server(script)
        self.addCleanup(server.stop)
        return server

    def test_one_call_one_request(self) -> None:
        server = self._server([(200, OK_BODY)])
        events: list[dict] = []
        content, usage, _ = _client(server, sink=events.append).chat("system", "user")
        self.assertEqual(content, "ok")
        self.assertEqual(usage["provider_requests"], 1)
        self.assertEqual([e["phase"] for e in events], ["started", "finished"])
        finished = events[-1]
        self.assertEqual(finished["outcome"], "ok")
        self.assertEqual(finished["http_status"], 200)
        # No prompt, header or body content entered the evidence events.
        serialized = json.dumps(events)
        self.assertNotIn("system", serialized)
        self.assertNotIn("user", serialized)
        self.assertNotIn("test-key", serialized)

    def test_429_then_success_counts_two_requests(self) -> None:
        server = self._server([(429, {"error": "rate"}), (200, OK_BODY)])
        events: list[dict] = []
        _message, usage, _ = _client(server, sink=events.append).chat("s", "u")
        self.assertEqual(usage["provider_requests"], 2)
        self.assertEqual(usage["status_retries"], 1)
        self.assertEqual([e["outcome"] for e in events if e["phase"] == "finished"],
                         ["http_error", "ok"])

    def test_two_gateway_errors_then_success_counts_three_requests(self) -> None:
        server = self._server([
            (503, {"error": "busy"}), (502, {"error": "bad gateway"}), (200, OK_BODY),
        ])
        events: list[dict] = []
        _message, usage, _ = _client(server, sink=events.append).chat("s", "u")
        self.assertEqual(usage["provider_requests"], 3)
        self.assertEqual(usage["status_retries"], 2)
        started = [e for e in events if e["phase"] == "started"]
        finished = [e for e in events if e["phase"] == "finished"]
        self.assertEqual(len(started), 3)
        self.assertEqual(len({e["request_id"] for e in started}), 3)
        self.assertEqual([e["outcome"] for e in finished],
                         ["http_error", "http_error", "ok"])

    def test_zero_byte_disconnect_is_retried_and_recorded_unknown(self) -> None:
        server = self._server([("close",), (200, OK_BODY)])
        events: list[dict] = []
        _message, usage, _ = _client(server, sink=events.append).chat("s", "u")
        self.assertEqual(usage["provider_requests"], 2)
        self.assertEqual(usage["transport_retries"], 1)
        finished = [e for e in events if e["phase"] == "finished"]
        self.assertEqual(finished[0]["outcome"], "unknown",
                         "请求已发出但无响应：不得记成失败或免费")

    def test_request_that_never_reaches_transport_writes_nothing(self) -> None:
        events: list[dict] = []
        with self.assertRaises(ValueError):
            CompatClient(
                label="fake", api_key="k", base_url="http://127.0.0.1:1/v1",
                model="m", timeout=1.0, max_completion_tokens=8,
                require_https=True, request_sink=events.append,
            )
        self.assertEqual(events, [])

    def test_streaming_attempt_is_metered_too(self) -> None:
        class _Sse(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                int(self.headers.get("Content-Length") or 0) and self.rfile.read(
                    int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for payload in (
                    {"choices": [{"delta": {"content": "o"}}]},
                    {"choices": [{"delta": {"content": "k"}}], "id": "r1",
                     "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ):
                    self.wfile.write(("data: " + json.dumps(payload) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

            def log_message(self, *args) -> None:  # noqa: ANN002
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Sse)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        events: list[dict] = []
        client = _client(
            type("S", (), {"base": f"http://127.0.0.1:{httpd.server_address[1]}/v1"})(),
            stream=True, sink=events.append,
        )
        content, usage, _ = client.chat("s", "u")
        self.assertEqual(content, "ok")
        self.assertEqual(usage["provider_requests"], 1)
        self.assertEqual([e["phase"] for e in events], ["started", "finished"])


    def test_a_ledger_write_failure_is_not_swallowed(self) -> None:
        """Evidence that cannot be written must fail the call, not vanish."""
        server = self._server([(200, OK_BODY)])

        def broken_sink(event: dict) -> None:
            raise RuntimeError("ledger unavailable")

        with self.assertRaises(RuntimeError):
            _client(server, sink=broken_sink).chat("s", "u")


    def test_local_provider_single_attempt_is_metered(self) -> None:
        server = self._server([(200, OK_BODY)])
        events: list[dict] = []
        provider = LocalProvider(base_url=server.base, model="local-model")
        provider.request_sink = events.append
        payload = provider._chat("system", "user")
        self.assertEqual(payload["choices"][0]["message"]["content"], "ok")
        self.assertEqual([e["phase"] for e in events], ["started", "finished"])
        self.assertEqual(events[1]["outcome"], "ok")
        self.assertNotIn("test-key", json.dumps(events))


class RetryUsageEconomicsTests(unittest.TestCase):
    """What the ledger can and cannot say about retried requests.

    The transport reports usage only for the attempt that answered; earlier
    attempts are evidence of a request, not of a charge. This test pins that
    distinction so no later reader treats "3 requests, 1 usage" as "3 charges".
    """

    def test_only_the_answering_attempt_carries_usage(self) -> None:
        server = _Server([(503, {"error": "busy"}), (200, OK_BODY)])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            budget = Budget(store, "task:task-r", LIMITS)

            def sink(event: dict) -> None:
                budget.record_provider_request(model_call_id="mc-1", **event)

            client = _client(server, sink=sink)
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False):
                _content, usage, _ = client.chat("s", "u")

            attempts = [e for e in store.budget_events("task:task-r")
                        if e["kind"] == "provider_request"
                        and e["meta"]["phase"] == "started"]
            finished = [e for e in store.budget_events("task:task-r")
                        if e["kind"] == "provider_request"
                        and e["meta"]["phase"] == "finished"]
            self.assertEqual(len(attempts), 2, "503 + 200 = 两次真实尝试")
            self.assertEqual([e["meta"].get("outcome") for e in finished],
                             ["http_error", "ok"])
            # Only the final response carried usage; the ledger must not invent
            # usage for the failed attempt.
            self.assertEqual(usage["total_tokens"], 5)
            self.assertEqual(sum(1 for e in finished
                                 if e["meta"].get("outcome") == "ok"), 1)

    def test_a_retried_call_keeps_one_model_call_id(self) -> None:
        server = _Server([(503, {"error": "busy"}), (200, OK_BODY)])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            budget = Budget(store, "task:task-r2", LIMITS)
            client = _client(server, sink=lambda e: budget.record_provider_request(
                model_call_id="mc-shared", **e))
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False):
                client.chat("s", "u")
            requests = [e for e in store.budget_events("task:task-r2")
                        if e["kind"] == "provider_request"]
            self.assertEqual({e["model_call_id"] for e in requests}, {"mc-shared"},
                             "同一次逻辑调用的重试共享 model_call_id")
            self.assertEqual(len({e["provider_request_id"] for e in requests}), 2,
                             "每次尝试各有自己的 provider_request_id")


class OneLogicalCallThreeRequestsTests(unittest.TestCase):
    """The flagship experiment: harness charges one call, transport makes three."""

    def test_harness_charges_once_transport_attempts_three_times(self) -> None:
        server = _Server([(503, {"error": "busy"}), (503, {"error": "busy"}), (200, OK_BODY)])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
            budget = Budget(store, "task:task-u", LIMITS)
            provider = OpenAICompatProvider(
                api_key="test-key", price=PRICE, model="fake-model",
                base_url=server.base, timeout=5.0, max_completion_tokens=32,
                require_https=False, receipt_detail="compact",
            )

            def sink(event: dict) -> None:
                budget.record_provider_request(
                    model_call_id=getattr(provider, "model_call_id", ""), **event,
                )

            provider.client.request_sink = sink
            harness = Harness(
                store=store, registry=ToolRegistry([]), provider=provider,
                world=None, limits=LIMITS, receipts=ReceiptStore(store),
            )
            task = harness.create(
                task_id="task-u", objective="meter", principal="test",
                binding={}, allowed_tools=[], grant={},
            )
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False), mock.patch(
                "flowagent.providers.openai_compat.render_prompt",
                return_value=("system", "user"),
            ), mock.patch(
                "flowagent.providers.openai_compat.parse_proposal_text",
                return_value={"version": "flowagent.plan/v1",
                              "steps": [{"id": "t1", "tool": "ls_workspace",
                                         "arguments": {}}]},
            ):
                task, proposal = harness.propose(task, {"round": 1, "state": {}})

            self.assertIsNotNone(proposal)
            events = store.budget_events("task:task-u")
            charges = [e for e in events if e["kind"] == "charge_call"]
            settles = [e for e in events if e["kind"] == "settle_call"]
            attempts = [e for e in events if e["kind"] == "provider_request"
                        and e["meta"]["phase"] == "started"]
            self.assertEqual(len(charges), 1, "一次逻辑调用只扣一次")
            self.assertEqual(len(settles), 1)
            self.assertEqual(len(attempts), 3, "三次传输尝试各自入账")
            self.assertEqual({e["model_call_id"] for e in charges},
                             {e["model_call_id"] for e in attempts},
                             "三次尝试共享同一个 model_call_id")
            self.assertTrue(reconcile_budget(store, "task:task-u")["match"])
            store.verify_budget_ledger("task:task-u")


if __name__ == "__main__":
    unittest.main()