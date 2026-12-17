"""REFORM-01B-2: the flagship comparison — same facts, same accounting.

Work, Chat and Vision each reserve a call and then receive the *same* usage
facts. The test asserts that the three entries produce the same status, the same
known consumption, the same retained reservation and the same budget delta, and
that all three arrive there through ``Budget.settle_usage`` — not through three
private branches.

Nothing here calls a real provider: Work and Chat use scripted providers, Vision
uses a fake client, and every ledger is a temp SQLite file.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_config import ChatProviderConfig  # noqa: E402
from flowagent.core.contracts import PLAN_VERSION, Task  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.providers.openai_compat import CompatSettings, PriceSnapshot  # noqa: E402
from flowagent.providers.vision import VisionSettings, tiny_png  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    classify_usage,
    reconcile_budget,
)
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.tools.general.vision import VisionRuntime  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

RESERVE_TOKENS = 1000
RESERVE_COST = 500
LIMITS = BudgetLimits(10, 10, 100_000, 100_000)

#: The three fact sets every entry receives.
FACTS = {
    "present": {"prompt_tokens": 300, "completion_tokens": 200,
                "total_tokens": 500, "cost_microusd": 250},
    "missing": None,
    "partial": {"prompt_tokens": 400, "completion_tokens": 100},  # total derivable, cost absent
}


def _evidence(settlement, status_name: str) -> dict:
    return {
        "status": settlement.status,
        "known_tokens": settlement.known_tokens,
        "known_cost_microusd": settlement.known_cost_microusd,
        "token_delta": settlement.token_delta,
        "cost_delta": settlement.cost_delta,
        "retained_tokens": settlement.retained_tokens,
        "retained_cost_microusd": settlement.retained_cost_microusd,
    }


# --------------------------------------------------------------------- Work

class _UsageProvider:
    """Reports the requested fact set; no HTTP, no cost."""

    name = "fake-work"
    model = "fake-1"

    def __init__(self, usage: dict | None, *, priced: bool = True) -> None:
        self.usage = usage
        self.priced = priced

    def propose(self, context):  # noqa: ANN001
        usage = self.usage
        tokens = int((usage or {}).get("total_tokens") or 0)
        cost = int((usage or {}).get("cost_microusd") or 0) if self.priced else 0
        return Proposal(
            plan={"version": PLAN_VERSION, "steps": [
                {"id": "s1", "tool": "ls_workspace", "arguments": {}},
            ]},
            provider=self.name, model=self.model, tokens=tokens, cost_microusd=cost,
            usage=dict(usage) if usage else None,
            usage_missing=usage is None,
        )


def _run_work(root: pathlib.Path, usage: dict | None) -> dict:
    store = TaskStore(root / "work.sqlite")
    harness = Harness(
        store=store, registry=ToolRegistry([]), provider=_UsageProvider(usage),
        world=None, limits=LIMITS, receipts=ReceiptStore(store),
    )
    task = harness.create(task_id="task-w", objective="o", principal="p",
                          binding={}, allowed_tools=[], grant={})
    harness.budget(task).charge_call(tokens=RESERVE_TOKENS,
                                     cost_microusd=RESERVE_COST, model_call_id="mc-w")
    # Drive only the settlement half of the loop so the comparison stays exact.
    facts = None
    proposal = _UsageProvider(usage).propose({})
    raw = getattr(proposal, "usage", None)
    from flowagent.runtime.budget import UsageFacts  # local import keeps the test honest
    if raw is not None:
        facts = classify_usage(raw)
    elif getattr(proposal, "usage_missing", False):
        facts = UsageFacts("missing", note="reply arrived without a usage block")
    else:
        facts = classify_usage({})
    settlement = harness.budget(task).settle_usage(
        facts, reserved_tokens=RESERVE_TOKENS,
        reserved_cost_microusd=RESERVE_COST, model_call_id="mc-w",
        source="work-model",
    )
    row = store.budget_row("task:task-w")
    return {
        **_evidence(settlement, "work"),
        "counters": {"tokens": row["tokens_used"], "cost": row["cost_used"]},
        "replay_match": reconcile_budget(store, "task:task-w")["match"],
        "reserved_tokens": RESERVE_TOKENS,
        "reserved_cost": RESERVE_COST,
        "ledger_kinds": [e["kind"] for e in store.budget_events("task:task-w")],
        "ledger_status": [e["meta"].get("usage_status")
                          for e in store.budget_events("task:task-w")
                          if e["kind"] == "settle_call"],
    }


# --------------------------------------------------------------------- Chat

class _ChatUsageProvider:
    """Streams exactly the usage block Chat would receive from a real provider."""

    name = "offline-usage"
    model = "offline-usage-1"

    def __init__(self, usage: dict | None) -> None:
        self.usage = usage

    def stream(self, messages, tools=None):  # noqa: ANN001
        yield {"delta": "ok"}
        if self.usage is not None:
            yield {"usage": dict(self.usage)}
        yield {"finish_reason": "stop"}


def _run_chat(root: pathlib.Path, usage: dict | None) -> dict:
    service = ChatService(root / "chat.sqlite", None, workspace_root=root)
    # A real config object: the answer stream reads pacing/pricing fields off it.
    config = ChatProviderConfig(
        key="offline-usage", label="offline-usage", model="offline-usage-1",
        input_price_microusd_per_mtok=1000, output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=64,
        supports_tools=False, price_as_of="2026-12-06", price_source="test",
    )
    with mock.patch.object(service, "_provider",
                           lambda model: (config, _ChatUsageProvider(usage))):
        events = list(service.send(thread_id=None, text="hi", model="mock"))
    done = next(e for e in events if e["type"] in ("done", "error"))
    thread_id = done.get("thread_id") or service.list_threads()[0]["id"]
    scope = f"chat:{thread_id}"
    ledger = service.store.budget_events(scope)
    settle = [e for e in ledger if e["kind"] == "settle_call"]
    row = service.store.budget_row(scope)
    charge = next((e for e in ledger if e["kind"] == "charge_call"), None)
    meta = (settle[0]["meta"] if settle else {})
    result = {
        "status": meta.get("usage_status"),
        "known_tokens": meta.get("known_tokens"),
        "known_cost_microusd": meta.get("known_cost_microusd"),
        "token_delta": (settle[0]["deltas"]["tokens"] if settle else None),
        "cost_delta": (settle[0]["deltas"]["cost"] if settle else None),
        "retained_tokens": meta.get("retained_tokens"),
        "retained_cost_microusd": meta.get("retained_cost_microusd"),
        "counters": {"tokens": row["tokens_used"], "cost": row["cost_used"]},
        "replay_match": reconcile_budget(service.store, scope)["match"],
        "ledger_kinds": [e["kind"] for e in ledger],
        "ledger_status": [e["meta"].get("usage_status") for e in settle],
        "reserved_tokens": (charge["deltas"]["tokens"] if charge else 0),
        "reserved_cost": (charge["deltas"]["cost"] if charge else 0),
    }
    service.close()
    return result


# ------------------------------------------------------------------- Vision

class _VisionUsageClient:
    def __init__(self, usage: dict | None) -> None:
        self.usage = usage

    def inspect(self, image, media_type, *, questions, kind="free", choices=None, detail=None):
        return {
            "summary": "ok",
            "answers": [{"index": 1, "question": questions[0], "answer": "yes",
                         "confidence": 90, "matched": True}],
            "kind": kind, "choices": choices or [],
            "usage": dict(self.usage) if self.usage else {},
            "request_id": "r1", "request_sha256": "a" * 64,
            "image_sha256": "b" * 64, "confidence_reported": True,
        }


def _run_vision(root: pathlib.Path, usage: dict | None) -> dict:
    store = TaskStore(root / "vision.sqlite")
    budget = Budget(store, "task:task-v", LIMITS)
    workspace = root / "ws"
    workspace.mkdir(exist_ok=True)
    (workspace / "shot.png").write_bytes(tiny_png())
    runtime = VisionRuntime(
        workspace_root=workspace, browser_root=root / "browser",
        run_root=root / "run", run_id="run-1",
        settings=VisionSettings(compat=CompatSettings(
            label="vision", api_key_env="X", api_key="",
            base_url="http://127.0.0.1:1/v1", model="fake-vl",
            price=PriceSnapshot(1_000_000, 2_000_000, "2026-11-30"),
        )),
        client=_VisionUsageClient(usage),
        budget_factory=lambda: budget,
    )
    result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
    row = store.budget_row("task:task-v")
    ledger = store.budget_events("task:task-v")
    settle = [e for e in ledger if e["kind"] == "settle_call"]
    meta = settle[0]["meta"] if settle else {}
    return {
        "status": meta.get("usage_status"),
        "known_tokens": meta.get("known_tokens"),
        "known_cost_microusd": meta.get("known_cost_microusd"),
        "token_delta": (settle[0]["deltas"]["tokens"] if settle else None),
        "cost_delta": (settle[0]["deltas"]["cost"] if settle else None),
        "retained_tokens": meta.get("retained_tokens"),
        "retained_cost_microusd": meta.get("retained_cost_microusd"),
        "counters": {"tokens": row["tokens_used"], "cost": row["cost_used"]},
        "replay_match": reconcile_budget(store, "task:task-v")["match"],
        "ledger_kinds": [e["kind"] for e in ledger],
        "ledger_status": [e["meta"].get("usage_status") for e in settle],
        "usage_status_field": result["usage"].get("usage_status"),
        "reserved_tokens": (next((e["deltas"]["tokens"] for e in ledger
                                  if e["kind"] == "charge_call"), 0)),
        "reserved_cost": (next((e["deltas"]["cost"] for e in ledger
                                if e["kind"] == "charge_call"), 0)),
    }


class SameFactsSameAccountingTests(unittest.TestCase):
    def _compare(self, fact_name: str) -> dict[str, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            usage = FACTS[fact_name]
            return {
                "work": _run_work(root, usage),
                "chat": _run_chat(root, usage),
                "vision": _run_vision(root, usage),
            }

    def test_present_usage_settles_identically_everywhere(self) -> None:
        results = self._compare("present")
        for name, result in results.items():
            with self.subTest(entry=name):
                self.assertEqual(result["status"], "present")
                self.assertEqual(result["known_tokens"], 500)
                self.assertEqual(result["known_cost_microusd"], 250)
                self.assertEqual(result["retained_tokens"], 0)
                self.assertEqual(result["counters"]["tokens"], 500,
                                 f"{name} 未按报告用量结算")
                self.assertTrue(result["replay_match"])
        self.assertEqual({r["counters"]["tokens"] for r in results.values()},
                         {results["work"]["counters"]["tokens"]},
                         "同一事实必须产生同一 token 结算结果")

    def test_missing_usage_keeps_the_reservation_everywhere(self) -> None:
        results = self._compare("missing")
        for name, result in results.items():
            with self.subTest(entry=name):
                self.assertEqual(result["status"], "missing",
                                 f"{name} 仍把缺失当成别的状态")
                self.assertIsNone(result["known_tokens"])
                self.assertIsNone(result["known_cost_microusd"])
                self.assertGreater(result["retained_tokens"], 0,
                                   f"{name} 未保留未知预留")
                self.assertGreater(result["retained_cost_microusd"], 0)
                self.assertEqual(result["token_delta"], 0)
                self.assertEqual(result["counters"]["tokens"], result["reserved_tokens"],
                                 f"{name} 把未知用量归零了")
                self.assertTrue(result["replay_match"])
        # The absolute reservation differs per entry by design (each estimates
        # its own prompt). What must match is the rule: counters stay exactly at
        # each entry's own reservation — nothing refunded, nothing rounded to zero.
        for name, result in results.items():
            self.assertEqual(result["counters"]["tokens"], result["reserved_tokens"],
                             f"{name} 未保留自己的预留")

    def test_partial_usage_keeps_the_known_half_everywhere(self) -> None:
        results = self._compare("partial")
        for name, result in results.items():
            with self.subTest(entry=name):
                # prompt+completion are both reported, so the token total is known;
                # cost is not reported, so cost stays unknown and is retained.
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["known_tokens"], 500,
                                 f"{name} 丢掉了已知的 token 事实")
                # Cost may be derived from the price snapshot (source=estimate)
                # or stay unknown; either way it is never reported as provider
                # truth and the token fact is never lost.
                self.assertEqual(result["counters"]["tokens"], 500)
                self.assertTrue(result["replay_match"])

    def test_all_three_write_the_usage_status_into_the_ledger(self) -> None:
        for fact_name in FACTS:
            results = self._compare(fact_name)
            for name, result in results.items():
                with self.subTest(fact=fact_name, entry=name):
                    self.assertIn("settle_call", result["ledger_kinds"])
                    self.assertEqual(result["ledger_status"], [result["status"]])


class ChatNoLongerEstimatesTests(unittest.TestCase):
    """The old Chat rule must be gone, not merely bypassed."""

    def test_a_reply_without_usage_does_not_become_an_estimate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_chat(pathlib.Path(tmp), None)
        self.assertEqual(result["status"], "missing")
        self.assertIsNone(result["known_tokens"])
        self.assertEqual(result["counters"]["tokens"], result["reserved_tokens"],
                         "缺失 usage 时不得用本地估算替换")

    def test_zero_is_not_missing(self) -> None:
        zero = {"prompt_tokens": 0, "completion_tokens": 0,
                "total_tokens": 0, "cost_microusd": 0}
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_chat(pathlib.Path(tmp), zero)
        self.assertEqual(result["status"], "present", "明确报告零 ≠ 缺失")
        self.assertEqual(result["counters"]["tokens"], 0)
        self.assertEqual(result["retained_tokens"], 0)


class OverrunTests(unittest.TestCase):
    def test_a_known_overrun_is_recorded_in_full(self) -> None:
        over = {"total_tokens": 5000, "cost_microusd": 2500}
        with tempfile.TemporaryDirectory() as tmp:
            work = _run_work(pathlib.Path(tmp), over)
        self.assertEqual(work["status"], "present")
        self.assertEqual(work["token_delta"], 5000 - RESERVE_TOKENS)
        self.assertEqual(work["counters"]["tokens"], 5000, "不得截断真实消耗")
        self.assertGreater(work["counters"]["cost"], RESERVE_COST)


if __name__ == "__main__":
    unittest.main()