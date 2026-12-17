"""REFORM-01B-1: Work, Chat and Vision all feed the same resource ledger.

The Work path is covered in ``test_budget_ledger`` and the transport boundary in
``test_provider_requests``. This file proves the other two product entries and
the Chat tool-read dimension, then reconciles each scope against its counters.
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

from flowagent.chat import ChatService  # noqa: E402
from flowagent.providers.openai_compat import CompatSettings, PriceSnapshot  # noqa: E402
from flowagent.providers.vision import VisionSettings, tiny_png  # noqa: E402
from flowagent.runtime.budget import Budget, BudgetLimits, reconcile_budget  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.tools.general.vision import VisionRuntime  # noqa: E402


def _chat(tmp: pathlib.Path, *, with_workspace: bool = False) -> ChatService:
    workspace = None
    if with_workspace:
        workspace = tmp / "ws"
        workspace.mkdir(exist_ok=True)
        (workspace / "README.md").write_text("# demo\n", encoding="utf-8")
    return ChatService(tmp / "chat.sqlite", None, workspace_root=workspace)


class ChatLedgerTests(unittest.TestCase):
    def test_each_turn_records_a_charge_and_a_settlement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _chat(pathlib.Path(tmp))
            self.addCleanup(service.close)
            first = list(service.send(thread_id=None, text="你好", model="mock"))
            done = next(event for event in first if event["type"] == "done")
            thread_id = done["thread_id"]
            scope = f"chat:{thread_id}"

            events = service.store.budget_events(scope)
            kinds = [event["kind"] for event in events]
            self.assertEqual(kinds, ["charge_call", "settle_call"])
            self.assertTrue(events[0]["model_call_id"])
            self.assertEqual(events[0]["model_call_id"], events[1]["model_call_id"])
            report = reconcile_budget(service.store, scope)
            self.assertTrue(report["match"], report)
            service.store.verify_budget_ledger(scope)

            second = list(service.send(thread_id=thread_id, text="再来", model="mock"))
            next(event for event in second if event["type"] == "done")
            charges = [e for e in service.store.budget_events(scope)
                       if e["kind"] == "charge_call"]
            self.assertEqual(len(charges), 2)
            self.assertNotEqual(charges[0]["model_call_id"], charges[1]["model_call_id"],
                                "应用层新一次模型调用必须是新的 model_call_id")
            self.assertTrue(reconcile_budget(service.store, scope)["match"])

    def test_a_tool_execution_records_a_read_with_its_call_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = _chat(pathlib.Path(tmp), with_workspace=True)
            self.addCleanup(service.close)
            script = [{"name": "read_file", "arguments": {"path": "README.md"}}]
            with mock.patch.dict(os.environ, {"FCODE_CHAT_MOCK_TOOLS": json.dumps(script)}):
                events = list(service.send(thread_id=None, text="读一下", model="mock",
                                           approval="off"))
            done = next(event for event in events if event["type"] == "done")
            scope = f"chat:{done['thread_id']}"
            reads = [event for event in service.store.budget_events(scope)
                     if event["kind"] == "charge_read"]
            self.assertEqual(len(reads), 1)
            self.assertTrue(reads[0]["tool_call_id"].startswith("tc-"))
            self.assertEqual(reads[0]["deltas"]["reads"], 1)
            self.assertTrue(reconcile_budget(service.store, scope)["match"])
            service.store.verify_budget_ledger(scope)


class ChatTransportLedgerTests(unittest.TestCase):
    """Chat's own HTTP transport (not the mock) also lands in the ledger."""

    def test_chat_provider_attempt_is_recorded_under_the_chat_scope(self) -> None:
        class _Sse(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for payload in (
                    {"choices": [{"delta": {"content": "ok"}}], "id": "r1"},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                     "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}},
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
        port = httpd.server_address[1]
        env = {
            "KIMI_API_KEY": "test-key",
            "KIMI_BASE_URL": f"http://127.0.0.1:{port}/v1",
            "KIMI_MODEL": "test-model",
            "KIMI_INPUT_PRICE_MICROUSD_PER_MTOK": "1000",
            "KIMI_OUTPUT_PRICE_MICROUSD_PER_MTOK": "2000",
            "KIMI_MIN_CALL_INTERVAL_SECONDS": "0",
            "KIMI_PRICE_AS_OF": "2026-10-25",
            "CHAT_MAX_COMPLETION_TOKENS": "64",
        }
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, env, clear=False):
            service = _chat(pathlib.Path(tmp))
            self.addCleanup(service.close)
            events = list(service.send(thread_id=None, text="你好", model="kimi"))
            done = next(event for event in events if event["type"] == "done")
            scope = f"chat:{done['thread_id']}"
            ledger = service.store.budget_events(scope)
            requests = [e for e in ledger if e["kind"] == "provider_request"]
            self.assertEqual([e["meta"]["phase"] for e in requests],
                             ["started", "finished"])
            self.assertEqual(requests[0]["provider_request_id"],
                             requests[1]["provider_request_id"])
            charge = next(e for e in ledger if e["kind"] == "charge_call")
            self.assertEqual(requests[0]["model_call_id"], charge["model_call_id"])
            self.assertTrue(reconcile_budget(service.store, scope)["match"])
            service.store.verify_budget_ledger(scope)


class _VisionClient:
    def inspect(self, image, media_type, *, questions, kind="free", choices=None, detail=None):
        return {
            "summary": "红色纯色图",
            "answers": [{"index": 1, "question": questions[0], "answer": "yes",
                         "confidence": 90, "matched": True}],
            "kind": kind,
            "choices": choices or [],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10,
                      "total_tokens": 110, "cost_microusd": 12},
            "request_id": "r1",
            "request_sha256": "a" * 64,
            "image_sha256": "b" * 64,
            "confidence_reported": True,
        }


def _vision_settings() -> VisionSettings:
    return VisionSettings(
        compat=CompatSettings(
            label="vision", api_key_env="X", api_key="",
            base_url="http://127.0.0.1:1/v1", model="fake-vl",
            price=PriceSnapshot(1_000_000, 2_000_000, "2026-11-30"),
        ),
        max_image_bytes=10 * 1024 * 1024,
    )


class _InnerTransport:
    def __init__(self) -> None:
        self.request_sink = None


class _WrappedVisionClient:
    """Looks like the real VisionClient: it owns a transport with retries."""

    def __init__(self, attempts: int = 2) -> None:
        self.client = _InnerTransport()
        self.attempts = attempts

    def inspect(self, image, media_type, *, questions, kind="free", choices=None, detail=None):
        for attempt in range(1, self.attempts + 1):
            request_id = f"pr-inner-{attempt}"
            self.client.request_sink({
                "request_id": request_id, "phase": "started", "attempt": attempt,
                "provider": "vision", "model": "fake-vl",
            })
            self.client.request_sink({
                "request_id": request_id, "phase": "finished", "attempt": attempt,
                "provider": "vision", "model": "fake-vl", "outcome": "ok",
                "http_status": 200,
            })
        return {
            "summary": "ok",
            "answers": [{"index": 1, "question": questions[0], "answer": "yes",
                         "confidence": 90, "matched": True}],
            "kind": kind,
            "choices": choices or [],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                      "total_tokens": 12, "cost_microusd": 3},
            "request_id": "r1",
            "request_sha256": "a" * 64,
            "image_sha256": "b" * 64,
            "confidence_reported": True,
        }


class VisionLedgerTests(unittest.TestCase):
    def test_vision_meters_the_transport_retries_not_one_synthetic_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "task.sqlite")
            budget = Budget(store, "task:task-v2", BudgetLimits(10, 10, 1_000_000, 1_000_000))
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "shot.png").write_bytes(tiny_png())
            runtime = VisionRuntime(
                workspace_root=workspace, browser_root=root / "browser",
                run_root=root / "run", run_id="run-1", settings=_vision_settings(),
                client=_WrappedVisionClient(attempts=2), budget_factory=lambda: budget,
            )
            self.assertTrue(runtime.inspect({"path": "shot.png", "questions": ["q"]})["ok"])
            events = store.budget_events("task:task-v2")
            requests = [e for e in events if e["kind"] == "provider_request"]
            started = [e for e in requests if e["meta"]["phase"] == "started"]
            finished = [e for e in requests if e["meta"]["phase"] == "finished"]
            self.assertEqual(len(started), 2, "两次传输尝试必须各有一条记录")
            self.assertEqual(len(finished), 2)
            self.assertNotEqual(started[0]["provider_request_id"],
                                started[1]["provider_request_id"])
            charge = next(e for e in events if e["kind"] == "charge_call")
            self.assertEqual({e["model_call_id"] for e in requests},
                             {charge["model_call_id"]})
            self.assertTrue(reconcile_budget(store, "task:task-v2")["match"])

    def test_vision_call_and_provider_attempt_share_the_run_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "task.sqlite")
            budget = Budget(store, "task:task-v", BudgetLimits(10, 10, 1_000_000, 1_000_000))
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "shot.png").write_bytes(tiny_png())
            runtime = VisionRuntime(
                workspace_root=workspace,
                browser_root=root / "browser",
                run_root=root / "run",
                run_id="run-1",
                settings=_vision_settings(),
                client=_VisionClient(),
                budget_factory=lambda: budget,
            )
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            self.assertTrue(result["ok"])

            events = store.budget_events("task:task-v")
            kinds = [event["kind"] for event in events]
            self.assertIn("charge_call", kinds)
            self.assertIn("settle_call", kinds)
            requests = [event for event in events if event["kind"] == "provider_request"]
            self.assertEqual([e["meta"]["phase"] for e in requests], ["started", "finished"])
            self.assertEqual(requests[0]["provider_request_id"],
                             requests[1]["provider_request_id"])
            charge = next(event for event in events if event["kind"] == "charge_call")
            self.assertTrue(charge["model_call_id"].startswith("mc-"))
            self.assertEqual(charge["model_call_id"], requests[0]["model_call_id"])
            self.assertTrue(reconcile_budget(store, "task:task-v")["match"])
            store.verify_budget_ledger("task:task-v")


if __name__ == "__main__":
    unittest.main()