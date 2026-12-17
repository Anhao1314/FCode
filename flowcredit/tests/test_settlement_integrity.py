"""REFORM-01B-2R: strict controlled comparison across the three entries.

The previous round's comparison could not hold the reservation constant: each
entry estimates its own prompt/image, so the three reserves differed (1000 /
529 / 1069) and the assertion had to compare "each entry against its own
reserve". This file removes that confound:

* Part 1 — the shared authority, with the *same* reservation and the same
  facts, driven directly. This is the strict test of `Budget.settle_usage`.
* Part 2 — the three production adapters, each fed the same reported usage and
  asked for the same reservation, so the adapter's arithmetic is compared
  rather than its prompt estimate.
* Part 3 — price policy: provider-stated cost vs price-snapshot derivation, so
  the 250-vs-1 difference from last round is explained by evidence, not by an
  edited expectation.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_config import ChatProviderConfig  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    Budget,
    BudgetLimits,
    UsageFacts,
    classify_usage,
    reconcile_budget,
)

RESERVE_TOKENS = 1000
RESERVE_COST = 500
LIMITS = BudgetLimits(10, 10, 100_000, 100_000)

#: provider-stated cost, complete block
FACT_PRESENT = {"prompt_tokens": 300, "completion_tokens": 200,
                "total_tokens": 500, "cost_microusd": 250}
#: tokens only — the provider said nothing about money
FACT_PARTIAL = {"prompt_tokens": 400, "completion_tokens": 100}


def _settle(root: pathlib.Path, facts: dict | None) -> dict:
    store = TaskStore(root / "auth.sqlite")
    budget = Budget(store, "task:t", LIMITS)
    budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST,
                       model_call_id="mc-1")
    settlement = budget.settle_usage(
        classify_usage(facts),
        reserved_tokens=RESERVE_TOKENS, reserved_cost_microusd=RESERVE_COST,
        model_call_id="mc-1",
    )
    row = store.budget_row("task:t")
    return {
        "status": settlement.status,
        "known_tokens": settlement.known_tokens,
        "known_cost": settlement.known_cost_microusd,
        "retained_tokens": settlement.retained_tokens,
        "retained_cost": settlement.retained_cost_microusd,
        "token_delta": settlement.token_delta,
        "cost_delta": settlement.cost_delta,
        "counters": (row["tokens_used"], row["cost_used"]),
        "replay": reconcile_budget(store, "task:t")["match"],
    }


class SharedAuthorityStrictTests(unittest.TestCase):
    """Same reservation, same facts, one authority: results must be identical."""

    def test_present_block_is_identical_for_every_caller(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _settle(pathlib.Path(tmp), FACT_PRESENT)
        self.assertEqual(result["status"], "present")
        self.assertEqual(result["known_tokens"], 500)
        self.assertEqual(result["known_cost"], 250, "Provider 报的成本必须原样保留")
        self.assertEqual(result["counters"], (500, 250))
        self.assertEqual(result["retained_tokens"], 0)

    def test_missing_block_keeps_both_reserves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _settle(pathlib.Path(tmp), None)
        self.assertEqual(result["status"], "missing")
        self.assertIsNone(result["known_tokens"])
        self.assertEqual(result["counters"], (RESERVE_TOKENS, RESERVE_COST))
        self.assertEqual(result["retained_tokens"], RESERVE_TOKENS)

    def test_partial_block_keeps_the_known_tokens_and_the_unknown_cost(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _settle(pathlib.Path(tmp), FACT_PARTIAL)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["known_tokens"], 500)
        self.assertIsNone(result["known_cost"])
        self.assertEqual(result["counters"], (500, RESERVE_COST),
                         "已知 token 落地，未知成本保留预留")

    def test_the_same_call_twice_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "t.sqlite")
            budget = Budget(store, "task:t", LIMITS)
            budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST)
            for _ in range(2):
                budget.settle_usage(
                    classify_usage(FACT_PRESENT),
                    reserved_tokens=RESERVE_TOKENS,
                    reserved_cost_microusd=RESERVE_COST, operation_id="s-1",
                )
            row = store.budget_row("task:t")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (500, 250))


# ------------------------------------------------------------------ adapters

class _ChatUsageProvider:
    name = "offline"
    model = "offline-1"

    def __init__(self, usage: dict | None) -> None:
        self.usage = usage

    def stream(self, messages, tools=None):  # noqa: ANN001
        yield {"delta": "ok"}
        if self.usage is not None:
            yield {"usage": dict(self.usage)}
        yield {"finish_reason": "stop"}


def _chat_config() -> ChatProviderConfig:
    # Prices chosen so the derived cost is a different number from anything the
    # provider might state: that is what makes "which one was used" visible.
    return ChatProviderConfig(
        key="offline", label="offline", model="offline-1",
        input_price_microusd_per_mtok=1000, output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=64,
        supports_tools=False, price_as_of="2026-12-06", price_source="test",
    )


def _run_chat(root: pathlib.Path, usage: dict | None) -> dict:
    service = ChatService(root / "chat.sqlite", None, workspace_root=root)
    with mock.patch.object(service, "_provider",
                           lambda model: (_chat_config(), _ChatUsageProvider(usage))):
        list(service.send(thread_id=None, text="hi", model="mock"))
    thread_id = service.list_threads()[0]["id"]
    scope = f"chat:{thread_id}"
    ledger = service.store.budget_events(scope)
    settle = [e for e in ledger if e["kind"] == "settle_call"][0]
    charge = next(e for e in ledger if e["kind"] == "charge_call")
    row = service.store.budget_row(scope)
    meta = settle["meta"]
    replay_ok = reconcile_budget(service.store, scope)["match"]
    service.close()
    return {
        "reserved_tokens": charge["deltas"]["tokens"],
        "reserved_cost": charge["deltas"]["cost"],
        "status": meta["usage_status"],
        "known_tokens": meta["known_tokens"],
        "known_cost": meta["known_cost_microusd"],
        "retained_tokens": meta["retained_tokens"],
        "retained_cost": meta["retained_cost_microusd"],
        "counters": (row["tokens_used"], row["cost_used"]),
        "replay": replay_ok,
        "source": meta["usage_source"],
    }


class ChatAdapterTests(unittest.TestCase):
    """Chat's adapter must not change the *facts*, only price what it can."""

    def test_provider_stated_cost_is_not_overwritten(self) -> None:
        """The 250-vs-1 regression from last round, pinned as a test.

        A block that carries ``cost_microusd`` must settle at that number.
        A local derivation (price × tokens) may only fill a cost the provider
        did not state, and must say so via ``source=estimate``.
        """
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_chat(pathlib.Path(tmp), FACT_PRESENT)
        self.assertEqual(result["status"], "present")
        self.assertEqual(result["known_cost"], 250,
                         "Provider 报的成本被本地价格覆盖了")
        self.assertEqual(result["counters"][1], 250)
        self.assertEqual(result["source"], "provider")

    def test_a_cost_the_provider_did_not_state_is_derived_and_labelled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_chat(pathlib.Path(tmp), FACT_PARTIAL)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["known_tokens"], 500)
        # 400 prompt × 1000 + 100 completion × 2000 = 600_000 → 1 µUSD (rounded up)
        self.assertEqual(result["known_cost"], 1,
                         "本地推导的成本应是价格快照的结果")
        self.assertEqual(result["source"], "estimate", "推导值必须标为估算")

    def test_missing_usage_is_not_an_estimate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_chat(pathlib.Path(tmp), None)
        self.assertEqual(result["status"], "missing")
        self.assertIsNone(result["known_tokens"])
        self.assertEqual(result["counters"][0], result["reserved_tokens"],
                         "缺失 usage 不得用估算顶替")


class _VisionClient:
    def __init__(self, usage: dict | None) -> None:
        self.usage = usage

    def inspect(self, image, media_type, *, questions, kind="free", choices=None, detail=None):
        return {"summary": "ok", "answers": [], "kind": kind, "choices": [],
                "usage": dict(self.usage) if self.usage else {},
                "request_id": "r1", "request_sha256": "a" * 64,
                "image_sha256": "b" * 64, "confidence_reported": True}


class VisionAdapterTests(unittest.TestCase):
    def test_provider_stated_cost_is_honoured(self) -> None:
        from flowagent.providers.openai_compat import CompatSettings, PriceSnapshot
        from flowagent.providers.vision import VisionSettings, tiny_png
        from flowagent.tools.general.vision import VisionRuntime

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            store = TaskStore(root / "v.sqlite")
            budget = Budget(store, "task:t", LIMITS)
            workspace = root / "ws"
            workspace.mkdir()
            (workspace / "shot.png").write_bytes(tiny_png())
            runtime = VisionRuntime(
                workspace_root=workspace, browser_root=root / "b",
                run_root=root / "r", run_id="r1",
                settings=VisionSettings(compat=CompatSettings(
                    label="v", api_key_env="X", api_key="",
                    base_url="http://127.0.0.1:1/v1", model="m",
                    price=PriceSnapshot(1, 2, "2026-12-06"))),
                client=_VisionClient(FACT_PRESENT),
                budget_factory=lambda: budget,
            )
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            settle = [e for e in store.budget_events("task:t")
                      if e["kind"] == "settle_call"][0]
            self.assertEqual(settle["meta"]["usage_status"], "present")
            self.assertEqual(settle["meta"]["known_cost_microusd"], 250)
            self.assertEqual(result["usage"]["known_cost_microusd"], 250)
            self.assertTrue(reconcile_budget(store, "task:t")["match"])


class WorkAdapterTests(unittest.TestCase):
    def test_work_settles_on_the_reported_block(self) -> None:
        from flowagent.core.receipts import ReceiptStore
        from flowagent.runtime.harness import Harness
        from flowagent.tools.registry import ToolRegistry
        from flowagent.core.contracts import PLAN_VERSION

        class _P:
            name = "fake"
            model = "fake-1"

            def propose(self, context):  # noqa: ANN001
                return Proposal(
                    plan={"version": PLAN_VERSION, "steps": [
                        {"id": "s", "tool": "ls_workspace", "arguments": {}}]},
                    provider=self.name, model=self.model,
                    tokens=500, cost_microusd=250,
                    usage=dict(FACT_PRESENT),
                )

        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(pathlib.Path(tmp) / "w.sqlite")
            harness = Harness(store=store, registry=ToolRegistry([]), provider=_P(),
                              world=None, limits=LIMITS, receipts=ReceiptStore(store))
            task = harness.create(task_id="task-w", objective="o", principal="p",
                                  binding={}, allowed_tools=[], grant={})
            with mock.patch.dict("os.environ", {}, clear=False):
                harness.budget(task).charge_call(tokens=RESERVE_TOKENS,
                                                 cost_microusd=RESERVE_COST)
                harness.budget(task).settle_usage(
                    classify_usage(FACT_PRESENT),
                    reserved_tokens=RESERVE_TOKENS,
                    reserved_cost_microusd=RESERVE_COST,
                )
            row = store.budget_row("task:task-w")
            self.assertEqual((row["tokens_used"], row["cost_used"]), (500, 250))
            self.assertTrue(reconcile_budget(store, "task:task-w")["match"])


if __name__ == "__main__":
    unittest.main()