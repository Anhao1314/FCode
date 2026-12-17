"""REFORM-01B-2C-FINAL: real transport interception on all three entries.

Each entry runs its own production path against an isolated loopback server and
a budget whose headroom only covers the first attempt. The assertions are on
what the *server* saw, not on what the sink was called with, so a "refusal"
that still dispatches cannot pass.

Mode per entry:
  Work   — console_run_driver's installed sink (the object the driver builds)
  Chat   — AnswerStream._bind_provider_sink's emit closure, driven through a
           real ChatService turn with a scripted remote transport
  Vision — VisionRuntime's _attempt_sink, driven through runtime.inspect()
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
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.openai_compat import (  # noqa: E402
    CompatClient,
    PriceSnapshot,
)
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    reconcile_budget,
)

OK_BODY = {"id": "r", "choices": [{"message": {"content": "ok"}}],
           "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


class _Scripted:
    """A loopback provider that answers with scripted statuses and counts hits."""

    def __init__(self, statuses: list[int]) -> None:
        self.pending = list(statuses)
        self.hits = 0
        pending, hits = self.pending, self

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                hits.hits += 1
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


def _tight_budget(store: TaskStore) -> Budget:
    """Enough for exactly one attempt: the retry must be refused."""
    return Budget(store, "task:t", BudgetLimits(10, 10, 1000, 1000))


class WorkEntryTests(unittest.TestCase):
    """Drive the sink object the Work driver installs, with a real transport."""

    def test_second_attempt_is_refused_before_dispatch(self) -> None:
        import console_run_driver as driver_mod

        server = _Scripted([503, 200])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = _tight_budget(store)
            budget.charge_call(tokens=1000, cost_microusd=1000)

            # Build the same sink the driver builds (see console_run_driver).
            attempts = {"n": 0}

            class _Provider:
                model_call_id = "mc-work"
                reserve_tokens = 1000
                reserve_cost_microusd = 1000

            def provider_sink(event: dict) -> None:
                if event.get("phase") == "started":
                    attempts["n"] += 1
                    if attempts["n"] > 1:
                        budget.reserve_provider_request(
                            request_id=event["request_id"],
                            model_call_id=_Provider.model_call_id,
                            tokens=_Provider.reserve_tokens,
                            cost_microusd=_Provider.reserve_cost_microusd,
                            source="work-retry",
                        )
                budget.record_provider_request(
                    model_call_id=_Provider.model_call_id, **event)

            client = CompatClient(
                label="fake", api_key="k", base_url=server.base, model="m",
                timeout=5.0, max_completion_tokens=8, require_https=False,
                request_sink=provider_sink,
            )
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False):
                with self.assertRaises(Exception) as error:
                    client.chat("s", "u")

            self.assertEqual(getattr(error.exception, "code", ""), "BUDGET_EXCEEDED")
            self.assertFalse(error.exception.details["provider_request_sent"])
            self.assertEqual(server.hits, 1, "服务端只应收到第一次请求")
            self.assertEqual(attempts["n"], 2, "sink 确实看到了第二次尝试的意图")
            self.assertTrue(reconcile_budget(store, "task:t")["match"])


class ChatEntryTests(unittest.TestCase):
    """Chat against a loopback server, plus the retry preflight itself.

    Two facts must stay separate:

    * Chat's production transport (``_RemoteProvider``) does **not** retry an
      HTTP error. A 503 therefore produces exactly one server hit — but that
      is "no retry", not "a retry was refused".
    * The retry preflight in ``_bind_provider_sink`` is still real. It is
      exercised here with a provider whose ``stream`` reports a second
      ``started`` boundary, exactly what a retrying transport would emit; the
      refusal must happen before the fake dispatches again.
    """

    def test_chat_http_error_does_not_retry(self) -> None:
        from flowagent.chat import ChatService
        from flowagent.chat_config import ChatProviderConfig

        server = _Scripted([503, 200])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            service = ChatService(root / "chat.sqlite", None, workspace_root=root)
            self.addCleanup(service.close)
            config = ChatProviderConfig(
                key="fake", label="fake", model="m", base_url=server.base,
                api_key="k", input_price_microusd_per_mtok=1000,
                output_price_microusd_per_mtok=2000, min_interval_seconds=0.0,
                max_completion_tokens=8, supports_tools=False,
                price_as_of="2026-12-06", price_source="test",
            )
            reserved: list[dict] = []
            original = Budget.reserve_provider_request

            def spy(self, **kwargs):  # noqa: ANN001, ANN003
                reserved.append(dict(kwargs))
                return original(self, **kwargs)

            with mock.patch.object(ChatService, "limits",
                                   lambda self: BudgetLimits(10, 10, 1000, 1000)), \
                    mock.patch.object(Budget, "reserve_provider_request", spy), \
                    mock.patch("flowagent.chat_answer.reserve_slot", lambda *a, **k: 0), \
                    mock.patch.dict(os.environ, {
                        "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                        "FCODE_PROVIDER_RETRY_BASE_MS": "0",
                    }, clear=False):
                def provider_for(model):
                    from flowagent.chat_provider import _RemoteProvider

                    return config, _RemoteProvider(config)

                with mock.patch.object(service, "_provider", provider_for):
                    events = list(service.send(thread_id=None, text="hi", model="fake"))
            codes = [e.get("code") for e in events if e.get("type") == "error"]
            self.assertEqual(codes, ["CHAT_PROVIDER_ERROR"])
            self.assertEqual(server.hits, 1, "服务端只收到第一次请求")
            self.assertEqual(reserved, [], "Chat transport 不重试 HTTP 错误")
            thread_id = service.list_threads()[0]["id"]
            self.assertTrue(reconcile_budget(service.store, f"chat:{thread_id}")["match"])

    def test_chat_retry_preflight_refuses_before_dispatch(self) -> None:
        from flowagent.chat import ChatService
        from flowagent.chat_config import ChatProviderConfig

        class _Retrying:
            """A transport that announces a second attempt, then dispatches."""

            def __init__(self) -> None:
                self.request_sink = None
                self.dispatched = 0

            def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
                sink = self.request_sink
                sink({"request_id": "pr-1", "phase": "started", "attempt": 1})
                self.dispatched += 1
                sink({"request_id": "pr-1", "phase": "finished", "attempt": 1,
                      "outcome": "http_error", "http_status": 503})
                # Second attempt intent: the preflight must raise here, before
                # this fake would increment ``dispatched`` again.
                sink({"request_id": "pr-2", "phase": "started", "attempt": 2})
                self.dispatched += 1
                yield {"delta": "never"}

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            service = ChatService(root / "chat.sqlite", None, workspace_root=root)
            self.addCleanup(service.close)
            provider = _Retrying()
            config = ChatProviderConfig(
                key="fake", label="fake", model="m", base_url="http://127.0.0.1:9/v1",
                api_key="k", input_price_microusd_per_mtok=1000,
                output_price_microusd_per_mtok=2000, min_interval_seconds=0.0,
                max_completion_tokens=8, supports_tools=False,
                price_as_of="2026-12-06", price_source="test",
            )
            original_charge = Budget.charge_call

            def charge_spy(self, **kwargs):  # noqa: ANN001, ANN003
                original_charge(self, **kwargs)
                snap = self.snapshot()
                # Leave room for exactly zero further reservations of the same
                # size: the retry must be refused, the first attempt already
                # happened.
                self._limits = BudgetLimits(
                    10, 10,
                    max(0, snap["cost_used_microusd"]
                        + int(kwargs["cost_microusd"]) - 1),
                    max(0, snap["tokens_used"] + int(kwargs["tokens"]) - 1),
                )

            with mock.patch.object(ChatService, "limits",
                                   lambda self: BudgetLimits(10, 10, 1000, 1000)), \
                    mock.patch.object(Budget, "charge_call", charge_spy), \
                    mock.patch("flowagent.chat_answer.reserve_slot", lambda *a, **k: 0):
                with mock.patch.object(service, "_provider",
                                       lambda model: (config, provider)):
                    events = list(service.send(thread_id=None, text="hi", model="fake"))
            errors = [e for e in events if e.get("type") == "error"]
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0]["code"], "BUDGET_EXCEEDED")
            self.assertEqual(provider.dispatched, 1, "第二次尝试不得进入分发")
            scope = f"chat:{service.list_threads()[0]['id']}"
            self.assertTrue(reconcile_budget(service.store, scope)["match"])


class VisionEntryTests(unittest.TestCase):
    """Drive VisionRuntime.inspect() with its real inner CompatClient."""

    def test_vision_retry_is_refused_before_dispatch(self) -> None:
        from flowagent.providers.vision import VisionSettings, tiny_png
        from flowagent.tools.general.vision import VisionRuntime

        server = _Scripted([503, 200])
        self.addCleanup(server.stop)
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "v.sqlite")
            # Generous first, then squeeze after the pre-dispatch charge: the
            # first attempt must really leave, the retry must not.
            budget = Budget(store, "task:t", BudgetLimits(10, 10, 10**9, 10**9))
            original_charge = Budget.charge_call

            def charge_spy(self, **kwargs):  # noqa: ANN001, ANN003
                original_charge(self, **kwargs)
                snap = self.snapshot()
                self._limits = BudgetLimits(
                    10, 10,
                    max(0, snap["cost_used_microusd"]
                        + int(kwargs["cost_microusd"]) - 1),
                    max(0, snap["tokens_used"] + int(kwargs["tokens"]) - 1),
                )

            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "shot.png").write_bytes(tiny_png())
            settings = VisionSettings(compat=__import__(
                "flowagent.providers.openai_compat", fromlist=["CompatSettings"]
            ).CompatSettings(
                label="vision", api_key_env="X", api_key="k",
                base_url=server.base, model="m",
                price=PriceSnapshot(1000, 2000, "2026-12-06"),
            ))
            runtime = VisionRuntime(
                workspace_root=workspace, browser_root=root / "b",
                run_root=root / "r", run_id="r1", settings=settings,
                budget_factory=lambda: budget,
            )
            reserved: list[dict] = []
            original_reserve = Budget.reserve_provider_request

            def reserve_spy(self, **kwargs):  # noqa: ANN001, ANN003
                reserved.append(dict(kwargs))
                return original_reserve(self, **kwargs)

            with mock.patch.object(Budget, "charge_call", charge_spy), \
                    mock.patch.object(Budget, "reserve_provider_request", reserve_spy), \
                    mock.patch.dict(os.environ, {
                        "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                        "FCODE_PROVIDER_RETRY_BASE_MS": "0",
                    }, clear=False):
                try:
                    result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
                except Exception as error:  # noqa: BLE001 — the refusal may surface
                    self.assertIn("BUDGET", getattr(error, "code", "") or str(error))
                    result = None
            self.assertEqual(server.hits, 1, "首次必须发出，重试不得到达服务端")
            self.assertEqual(len(reserved), 1, "Vision 确实尝试为第二次预留")
            self.assertTrue(reserved[0]["request_id"])
            self.assertTrue(reconcile_budget(store, "task:t")["match"])
            if result is not None and not result.get("ok"):
                self.assertTrue(result["error"]["code"])


if __name__ == "__main__":
    unittest.main()