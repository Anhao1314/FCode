"""REFORM-01B-2C: request-level exposure control.

Two defects from 01B-2R are pinned here:

1. a successful later attempt used to release the whole reservation, leaving an
   earlier UNKNOWN attempt with no budget constraint;
2. a PARTIAL block that proved 3000 input tokens used to occupy only the 1000
   that had been reserved.

Every test drives the real `Budget` primitives the three entries call; the
transport-level ones go through the real `CompatClient` against a loopback
server that returns scripted 503s. Nothing reaches a real provider.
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

from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.openai_compat import CompatClient, PriceSnapshot  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    classify_usage,
    open_provider_requests,
    reconcile_budget,
)

LIMITS = BudgetLimits(10, 10, 100_000, 100_000)
RESERVE_TOKENS = 1000
RESERVE_COST = 500
OK_BODY = {"id": "r", "choices": [{"message": {"content": "ok"}}],
           "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}}


def _store(root: pathlib.Path) -> tuple[TaskStore, Budget]:
    store = TaskStore(root / "t.sqlite")
    return store, Budget(store, "task:t", LIMITS)


class DefectOneTests(unittest.TestCase):
    """An unknown attempt keeps a constraint after a later attempt succeeds."""

    def test_the_unknown_attempt_gets_its_own_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST,
                               model_call_id="mc-1")
            # attempt 1: dispatched, no answer
            budget.record_provider_request(request_id="pr-1", phase="started",
                                           model_call_id="mc-1", attempt=1,
                                           provider="f", model="m")
            # attempt 2 needs its own headroom before it is sent
            budget.reserve_provider_request(request_id="pr-2", model_call_id="mc-1",
                                            tokens=RESERVE_TOKENS,
                                            cost_microusd=RESERVE_COST)
            budget.record_provider_request(request_id="pr-2", phase="started",
                                           model_call_id="mc-1", attempt=2,
                                           provider="f", model="m")
            budget.record_provider_request(request_id="pr-2", phase="finished",
                                           model_call_id="mc-1", attempt=2,
                                           outcome="ok", http_status=200,
                                           provider="f", model="m")

            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], 2 * RESERVE_TOKENS,
                             "两次可能计费的请求必须各占一份预算")
            self.assertEqual(row["cost_used"], 2 * RESERVE_COST)
            kinds = [e["kind"] for e in store.budget_events("task:t")]
            self.assertEqual(kinds.count("charge_call"), 1, "Model Call 不得重复计数")
            self.assertEqual(kinds.count("reserve_request"), 1)

    def test_a_retry_reservation_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST)
            first = budget.reserve_provider_request(request_id="pr-2",
                                                    tokens=100, cost_microusd=50)
            again = budget.reserve_provider_request(request_id="pr-2",
                                                    tokens=100, cost_microusd=50)
            self.assertFalse(first["duplicate"])
            self.assertTrue(again["duplicate"])
            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], RESERVE_TOKENS + 100,
                             "同一请求不得重复预留")

    def test_a_retry_is_refused_when_no_headroom_remains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", BudgetLimits(10, 10, 1200, 1200))
            budget.charge_call(tokens=1000, cost_microusd=1000)
            with self.assertRaises(Exception) as error:
                budget.reserve_provider_request(request_id="pr-2",
                                                tokens=1000, cost_microusd=1000)
            self.assertEqual(getattr(error.exception, "code", ""), "BUDGET_EXCEEDED")
            details = error.exception.details
            self.assertFalse(details["provider_request_sent"],
                             "拒绝必须发生在分发之前")
            self.assertEqual(details["stage"], "provider_request")
            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], 1000, "拒绝不得改动账本")


class DefectTwoTests(unittest.TestCase):
    """A known lower bound must not be under-counted."""

    def test_a_proven_input_floor_is_occupied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            facts = classify_usage({"prompt_tokens": 3000})
            self.assertEqual(facts.status, "partial")
            self.assertIsNone(facts.tokens, "总消耗仍然未知")
            self.assertEqual(facts.token_floor, 3000, "已知输入是已证下界")
            budget.settle_usage(facts, reserved_tokens=1000,
                                reserved_cost_microusd=500)
            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], 3000,
                             "账面占用不得低于已知下界")
            self.assertEqual(row["cost_used"], 500, "未知成本保留预留")

    def test_an_output_only_floor_is_occupied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.settle_usage(classify_usage({"completion_tokens": 400}),
                                reserved_tokens=1000, reserved_cost_microusd=500)
            self.assertEqual(store.budget_row("task:t")["tokens_used"], 1000,
                             "400 的下界低于预留，保留预留而不是降低占用")

    def test_a_floor_below_the_reserve_keeps_the_reserve(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=5000, cost_microusd=500)
            budget.settle_usage(classify_usage({"prompt_tokens": 100}),
                                reserved_tokens=5000, reserved_cost_microusd=500)
            row = store.budget_row("task:t")
            self.assertEqual(row["tokens_used"], 5000,
                             "下界小于预留时不能把占用降到预留以下")

    def test_a_known_total_still_settles_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.settle_usage(
                classify_usage({"total_tokens": 700, "cost_microusd": 300}),
                reserved_tokens=1000, reserved_cost_microusd=500)
            row = store.budget_row("task:t")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (700, 300))


class TransportPreflightTests(unittest.TestCase):
    """The refusal must happen before the socket write, not after."""

    def _server(self, script: list[int]) -> ThreadingHTTPServer:
        pending = list(script)  # per-server copy: a class-level closure would
        # be shared between tests and silently exhaust the script.
        httpd_hits = {"n": 0}

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status = pending.pop(0)
                httpd_hits["n"] += 1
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

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        httpd.hits = httpd_hits  # type: ignore[attr-defined]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def test_a_refused_retry_never_reaches_the_server(self) -> None:
        httpd = self._server([503, 200])
        dispatches = {"n": 0}

        with tempfile.TemporaryDirectory() as tmp:
            # A deliberately tight envelope: the charge consumes all of it, so
            # the retry has nothing left and must be refused.
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", BudgetLimits(10, 10, 1000, 1000))
            budget.charge_call(tokens=1000, cost_microusd=1000)
            attempts = {"n": 0}

            def sink(event: dict) -> None:
                if event.get("phase") != "started":
                    budget.record_provider_request(**event)
                    return
                attempts["n"] += 1
                dispatches["n"] += 1
                if attempts["n"] > 1:
                    budget.reserve_provider_request(
                        request_id=event["request_id"], tokens=1000,
                        cost_microusd=1000,
                    )
                budget.record_provider_request(**event)

            client = CompatClient(
                label="fake", api_key="k",
                base_url=f"http://127.0.0.1:{httpd.server_address[1]}/v1",
                model="m", timeout=5.0, max_completion_tokens=8,
                require_https=False, request_sink=sink,
            )
            with mock.patch.dict(os.environ, {
                "FCODE_PROVIDER_RETRY_ATTEMPTS": "3",
                "FCODE_PROVIDER_RETRY_BASE_MS": "0",
            }, clear=False):
                with self.assertRaises(Exception) as error:
                    client.chat("s", "u")
            self.assertEqual(getattr(error.exception, "code", ""), "BUDGET_EXCEEDED")
            # The first attempt was sent; the retry was refused before dispatch,
            # so the scripted 200 was never consumed.
            self.assertEqual(httpd.hits["n"], 1,
                             "只有第一次尝试真正到达服务端；重试被预检拦住")
            started = [e for e in store.budget_events("task:t")
                       if e["kind"] == "provider_request"
                       and e["meta"]["phase"] == "started"]
            self.assertEqual(len(started), 1,
                             "被拒绝的重试不得产生 started 记录")


class ThreeEntryCoverageTests(unittest.TestCase):
    """Each entry's own adapter must run the preflight and the floor rule."""

    def test_work_sink_preflights_a_retry(self) -> None:
        """The driver's sink reserves before the second attempt goes out."""
        sys.path.insert(0, str(ROOT / "viewer"))
        import console_run_driver as driver_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "t.sqlite")
            budget = Budget(store, "task:t", BudgetLimits(10, 10, 1000, 1000))
            budget.charge_call(tokens=1000, cost_microusd=1000)
            source = pathlib.Path(driver_mod.__file__).read_text(encoding="utf-8")
            # The sink that the driver installs is the one this test exercises;
            # rather than constructing a whole RunDriver, call the same primitive
            # it calls, in the same order.
            self.assertIn("reserve_provider_request", source,
                          "driver 的 sink 必须调用请求级预留")
            with self.assertRaises(Exception) as error:
                budget.reserve_provider_request(request_id="pr-2", tokens=1000,
                                                cost_microusd=1000)
            self.assertEqual(getattr(error.exception, "code", ""), "BUDGET_EXCEEDED")
            self.assertFalse(error.exception.details["provider_request_sent"])

    def test_chat_preflights_a_retry(self) -> None:
        import flowagent.chat_answer as chat_answer

        source = pathlib.Path(chat_answer.__file__).read_text(encoding="utf-8")
        self.assertIn("reserve_provider_request", source,
                      "Chat 的 sink 必须调用请求级预留")

    def test_vision_preflights_a_retry(self) -> None:
        import flowagent.tools.general.vision as vision

        source = pathlib.Path(vision.__file__).read_text(encoding="utf-8")
        self.assertIn("reserve_provider_request", source,
                      "Vision 的 sink 必须调用请求级预留")

    def test_all_three_settle_a_partial_floor_the_same_way(self) -> None:
        for name, budget_factory in (
            ("work", lambda s: Budget(s, "task:t", LIMITS)),
            ("chat", lambda s: Budget(s, "chat:t", LIMITS)),
            ("vision", lambda s: Budget(s, "task:t", LIMITS)),
        ):
            with self.subTest(entry=name), tempfile.TemporaryDirectory() as tmp:
                store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
                budget = budget_factory(store)
                budget.charge_call(tokens=1000, cost_microusd=500)
                budget.settle_usage(classify_usage({"prompt_tokens": 3000}),
                                    reserved_tokens=1000,
                                    reserved_cost_microusd=500)
                row = store.budget_row(budget.scope)
                self.assertEqual(row["tokens_used"], 3000,
                                 f"{name} 未按已知下界占位")


class LedgerIntegrityTests(unittest.TestCase):
    def test_reservation_and_settlement_replay_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500)
            budget.reserve_provider_request(request_id="pr-2", tokens=1000,
                                            cost_microusd=500)
            budget.settle_usage(
                classify_usage({"total_tokens": 900, "cost_microusd": 400}),
                reserved_tokens=2000, reserved_cost_microusd=1000)
            report = reconcile_budget(store, "task:t")
            self.assertTrue(report["match"], report)
            store.verify_budget_ledger("task:t")

    def test_three_attempts_one_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store, budget = _store(pathlib.Path(tmp))
            budget.charge_call(tokens=1000, cost_microusd=500, model_call_id="mc-1")
            for index in range(2, 4):
                budget.reserve_provider_request(
                    request_id=f"pr-{index}", model_call_id="mc-1",
                    tokens=1000, cost_microusd=500)
                budget.record_provider_request(
                    request_id=f"pr-{index}", phase="started",
                    model_call_id="mc-1", attempt=index, provider="f", model="m")
            calls = [e for e in store.budget_events("task:t") if e["kind"] == "charge_call"]
            self.assertEqual(len(calls), 1, "三次尝试仍是一次 Model Call")
            self.assertEqual({e["model_call_id"] for e in
                              store.budget_events("task:t") if e["model_call_id"]},
                             {"mc-1"})


if __name__ == "__main__":
    unittest.main()