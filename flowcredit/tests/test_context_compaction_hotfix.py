"""SURGERY-05R Hotfix: context compaction must not crash the agent.

The real failed run ``run-20261214-185521-f194`` wrote a 28,068-character
``script.py`` in round 1. Before the hotfix, the observation summary row carried
the entire ``arguments`` payload (29,655 chars), so at the default 24,000-char
observation budget every non-pinned observation folded into an index row,
``inline`` became empty, and ``build()`` dereferenced ``inline[-1]`` while
building ``pending_compaction``.

These regression tests pin the real observation, the all-folded boundary,
partial folds, pinned/no-pinned combinations, oversized write/edit arguments,
and recovery from the committed chain.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.hashing import canonical_json  # noqa: E402
from flowagent.core.observation import Observation, SourceTrust  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.memory.context import (  # noqa: E402
    OBSERVATION_ARGUMENT_STRING_HEAD,
    OBSERVATION_ARGUMENT_STRING_TAIL,
    PinPolicy,
    WorkingMemory,
    default_summarize,
    summarize_observation_arguments,
)
from flowagent.providers.mock import MockProvider  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.tools.general.summaries import (  # noqa: E402
    summarize_edit_file,
    summarize_write_file,
)
from flowagent.tools.general.recall import build_recall_tool  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "failed_run_185521_f194_round1.json"


def _failed_observation_data() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["observation"]


def _failed_observation() -> Observation:
    data = _failed_observation_data()
    return Observation(
        tool=data["tool"],
        arguments=data["arguments"],
        result=data["result"],
        result_hash=data["result_hash"],
        tool_version=data.get("tool_version") or "",
    )


def _memory(budget: int = 24_000, pin_policy: PinPolicy | None = None) -> WorkingMemory:
    return WorkingMemory(
        objective="render a pelican bike animation",
        tool_catalog=[],
        summarizers={
            "write_file": summarize_write_file,
            "edit_file": summarize_edit_file,
        },
        observation_budget=budget,
        pin_policy=pin_policy,
        prompt_profile="general",
    )


def _record_failed(memory: WorkingMemory, round_no: int = 1) -> Observation:
    data = _failed_observation_data()
    observation = _failed_observation()
    memory.record(
        round_no,
        observation,
        event_kind="tool_succeeded",
    )
    return observation


def _record_generic(memory: WorkingMemory, round_no: int, *, note_chars: int = 80) -> None:
    memory.record(
        round_no,
        Observation(
            tool="generic",
            arguments={"k": round_no},
            result={"note": "n" * note_chars, "round": round_no},
            result_hash=f"{round_no:064d}",
        ),
        event_kind="tool_succeeded",
    )


def _record_pinned(memory: WorkingMemory, round_no: int, marker: str) -> None:
    memory.record(
        round_no,
        Observation(
            tool="read_target_slice",
            arguments={"path": f"src/{marker}.py"},
            result={"path": f"src/{marker}.py", "evidence": marker * 12},
            result_hash=marker[:8] + f"{round_no:056d}",
        ),
        event_kind="tool_succeeded",
    )


class RealFailedObservationTests(unittest.TestCase):
    def test_default_budget_keeps_the_real_write_inline_with_bounded_arguments(self) -> None:
        data = _failed_observation_data()
        original_arguments = data["arguments"]
        original_arguments_json = canonical_json(original_arguments)
        memory = _memory()
        _record_failed(memory)

        context = memory.build(2, {})

        self.assertEqual(len(context["observations"]), 1)
        self.assertNotIn("observation_index", context)
        self.assertIsNone(memory.pending_compaction)
        row = context["observations"][0]
        self.assertEqual(row["tool"], "write_file")
        self.assertEqual(row["round"], 1)
        self.assertEqual(memory.records[0].result_hash, data["result_hash"])
        self.assertEqual(row["arguments"]["path"], "script.py")
        self.assertTrue(row["arguments_truncated"])
        projected_content = row["arguments"]["content"]
        self.assertTrue(projected_content["truncated"])
        self.assertEqual(projected_content["chars"], len(original_arguments["content"]))
        self.assertEqual(
            projected_content["head"],
            original_arguments["content"][:OBSERVATION_ARGUMENT_STRING_HEAD],
        )
        self.assertEqual(
            projected_content["tail"],
            original_arguments["content"][-OBSERVATION_ARGUMENT_STRING_TAIL:],
        )
        self.assertEqual(
            projected_content["sha256"],
            hashlib.sha256(original_arguments["content"].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(row["arguments_chars"], len(original_arguments_json))
        self.assertEqual(
            row["arguments_sha256"],
            hashlib.sha256(original_arguments_json.encode("utf-8")).hexdigest(),
        )
        self.assertLess(len(canonical_json(row)), 8_000)
        # The durable observation still holds the exact original arguments and
        # result; only the prompt projection is lossy.
        self.assertEqual(memory.records[0].arguments, original_arguments)
        self.assertEqual(memory.records[0].result, data["result"])
        self.assertEqual(memory.records[0].result_hash, data["result_hash"])

    def test_small_arguments_are_not_annotated_or_changed(self) -> None:
        arguments = {"path": "src/app.py", "n": 2}
        projected, metadata = summarize_observation_arguments(arguments)
        self.assertIs(projected, arguments)
        self.assertEqual(metadata, {})
        memory = _memory()
        memory.record(
            1,
            Observation(
                tool="write_file",
                arguments=arguments,
                result={"path": "src/app.py", "bytes": 12, "changed": True},
                result_hash="s" * 64,
            ),
            event_kind="tool_succeeded",
        )
        row = memory.build(2, {})["observations"][0]
        self.assertEqual(row["arguments"], arguments)
        self.assertNotIn("arguments_truncated", row)
        self.assertNotIn("arguments_sha256", row)

    def test_all_folded_without_pinned_does_not_crash(self) -> None:
        data = _failed_observation_data()
        memory = _memory(budget=500)
        _record_failed(memory)

        context = memory.build(2, {})

        self.assertEqual(context["observations"], [])
        self.assertIn("observation_index", context)
        self.assertEqual(len(context["observation_index"]), 1)
        index_row = context["observation_index"][0]
        self.assertEqual(set(index_row), {
            "round", "tool", "arguments_head", "result_hash",
        })
        self.assertEqual(index_row["round"], 1)
        self.assertEqual(index_row["tool"], "write_file")
        self.assertEqual(index_row["result_hash"], data["result_hash"][:12])
        self.assertIn("path=", index_row["arguments_head"])
        marker = memory.pending_compaction
        self.assertIsNotNone(marker)
        self.assertEqual(marker["from_round"], 1)
        self.assertEqual(marker["through_round"], 1)
        self.assertIsNone(marker["inlined_from_round"])
        self.assertEqual(marker["folded_count"], 1)
        self.assertEqual(marker["pinned_count"], 0)
        self.assertEqual(marker["levels"], {"full": 0, "summary": 0, "index": 1})
        self.assertEqual(memory.folded_through, 1)
        self.assertEqual(len(memory.records), 1)
        self.assertEqual(json.loads(canonical_json(context))["observations"], [])
        self.assertEqual(memory.heuristic_intents()[data["result_hash"][:12]], "folded")

        # Same boundary again: no duplicate compaction marker; index survives.
        memory.pending_compaction = None
        again = memory.build(3, {})
        self.assertEqual(len(again["observation_index"]), 1)
        self.assertIsNone(memory.pending_compaction)

    def test_partial_fold_without_pinned_keeps_newest_inline(self) -> None:
        # Measure the projected row sizes first so the test does not depend on
        # a hard-coded payload size.
        probe = _memory(budget=1_000_000)
        _record_failed(probe, 1)
        for round_no in (2, 3, 4):
            _record_generic(probe, round_no)
        probe_context = probe.build(5, {})
        rows = probe_context["observations"]
        noise_chars = sum(
            len(canonical_json(row)) for row in rows[1:]
        )
        memory = _memory(budget=noise_chars)
        _record_failed(memory, 1)
        for round_no in (2, 3, 4):
            _record_generic(memory, round_no)

        context = memory.build(5, {})

        inline = context["observations"]
        index = context["observation_index"]
        self.assertEqual([row["round"] for row in inline], [2, 3, 4])
        self.assertEqual([row["round"] for row in index], [1])
        self.assertFalse(set(row["round"] for row in inline)
                         & set(row["round"] for row in index))
        marker = memory.pending_compaction
        self.assertIsNotNone(marker)
        self.assertEqual(marker["from_round"], 1)
        self.assertEqual(marker["through_round"], 1)
        self.assertEqual(marker["inlined_from_round"], 2)
        self.assertEqual(marker["levels"], {"full": 0, "summary": 3, "index": 1})
        self.assertEqual(memory.folded_through, 1)

    def test_all_non_pinned_folded_while_pinned_stays_full(self) -> None:
        policy = PinPolicy(tool_names=frozenset({"read_target_slice"}))
        probe = _memory(budget=1_000_000, pin_policy=policy)
        _record_pinned(probe, 1, "PINNED")
        pinned_chars = len(canonical_json(probe.build(2, {})["observations"][0]))
        memory = _memory(budget=pinned_chars, pin_policy=policy)
        _record_pinned(memory, 1, "PINNED")
        _record_failed(memory, 2)
        _record_generic(memory, 3)

        context = memory.build(4, {})

        inline = context["observations"]
        self.assertEqual(len(inline), 1)
        self.assertEqual(inline[0]["tool"], "read_target_slice")
        self.assertIn("PINNED", canonical_json(inline[0]))
        index = context["observation_index"]
        self.assertEqual([row["round"] for row in index], [2, 3])
        marker = memory.pending_compaction
        self.assertIsNotNone(marker)
        self.assertEqual(marker["pinned_count"], 1)
        self.assertEqual(marker["levels"], {"full": 1, "summary": 0, "index": 2})
        self.assertIsNone(marker["inlined_from_round"])

    def test_partial_fold_with_pinned_keeps_pinned_and_newest_summary(self) -> None:
        policy = PinPolicy(tool_names=frozenset({"read_target_slice"}))
        probe = _memory(budget=1_000_000, pin_policy=policy)
        _record_pinned(probe, 1, "PINNED")
        _record_failed(probe, 2)
        _record_generic(probe, 3)
        rows = probe.build(4, {})["observations"]
        pinned_row = rows[0]
        newest_row = rows[-1]
        budget = len(canonical_json(pinned_row)) + len(canonical_json(newest_row))
        memory = _memory(budget=budget, pin_policy=policy)
        _record_pinned(memory, 1, "PINNED")
        _record_failed(memory, 2)
        _record_generic(memory, 3)

        context = memory.build(4, {})

        inline = context["observations"]
        self.assertEqual([row["round"] for row in inline], [1, 3])
        self.assertEqual(inline[0]["tool"], "read_target_slice")
        self.assertEqual(inline[1]["tool"], "generic")
        index = context["observation_index"]
        self.assertEqual([row["round"] for row in index], [2])
        marker = memory.pending_compaction
        self.assertIsNotNone(marker)
        self.assertEqual(marker["pinned_count"], 1)
        self.assertEqual(marker["levels"], {"full": 1, "summary": 1, "index": 1})
        self.assertEqual(marker["inlined_from_round"], 3)


class OversizedWriteEditArgumentsTests(unittest.TestCase):
    def test_oversized_edit_file_arguments_are_projected_and_hash_linked(self) -> None:
        old_text = "OLD-HEAD-" + ("a" * 60_000) + "-OLD-TAIL"
        new_text = "NEW-HEAD-" + ("b" * 60_000) + "-NEW-TAIL"
        arguments = {
            "path": "pelican_bike/sketch.py",
            "old_text": old_text,
            "new_text": new_text,
        }
        memory = _memory()
        memory.record(
            1,
            Observation(
                tool="edit_file",
                arguments=arguments,
                result={
                    "path": "pelican_bike/sketch.py",
                    "changed": True,
                    "lines_added": 1,
                    "lines_removed": 1,
                },
                result_hash="e" * 64,
            ),
            event_kind="tool_succeeded",
        )

        context = memory.build(2, {})
        row = context["observations"][0]
        self.assertTrue(row["arguments_truncated"])
        self.assertEqual(row["arguments"]["path"], "pelican_bike/sketch.py")
        projected_old = row["arguments"]["old_text"]
        projected_new = row["arguments"]["new_text"]
        self.assertEqual(projected_old["chars"], len(old_text))
        self.assertEqual(projected_new["chars"], len(new_text))
        self.assertTrue(projected_old["head"].startswith("OLD-HEAD-"))
        self.assertTrue(projected_old["tail"].endswith("-OLD-TAIL"))
        self.assertTrue(projected_new["head"].startswith("NEW-HEAD-"))
        self.assertTrue(projected_new["tail"].endswith("-NEW-TAIL"))
        self.assertEqual(
            projected_old["sha256"],
            hashlib.sha256(old_text.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            row["arguments_sha256"],
            hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest(),
        )
        self.assertEqual(
            row["arguments_chars"], len(canonical_json(arguments)),
        )
        self.assertLess(len(canonical_json(row)), 8_000)
        self.assertIsNone(memory.pending_compaction)
        self.assertEqual(memory.records[0].arguments, arguments)

    def test_large_nested_arguments_fall_back_to_bounded_preview(self) -> None:
        # A single argument value with many keys must still produce a bounded
        # projection with an intact original hash.
        arguments = {
            f"k{index}": "v" * 100 for index in range(80)
        }
        arguments["payload"] = {"nested": ["x" * 500 for _ in range(20)]}
        projected, metadata = summarize_observation_arguments(arguments)
        self.assertTrue(metadata["arguments_truncated"])
        self.assertLessEqual(
            len(canonical_json(projected)),
            4_000,
        )
        self.assertEqual(
            metadata["arguments_sha256"],
            hashlib.sha256(canonical_json(arguments).encode("utf-8")).hexdigest(),
        )


class RestoreContinuityTests(unittest.TestCase):
    def _loop(self, tmp: str) -> Loop:
        store = TaskStore(pathlib.Path(tmp) / "task.sqlite")
        harness = Harness(
            store=store,
            registry=ToolRegistry([]),
            provider=MockProvider(),
            world=None,
            limits=BudgetLimits(10, 10, 100_000, 100_000),
            receipts=ReceiptStore(store),
            verifier=lambda obs: {"verified": True, "verification": "test", "result": obs.result},
        )
        return Loop(
            harness,
            result_tools=(),
            memory_summarizers={"write_file": summarize_write_file},
            memory_prompt_profile="general",
        )

    def _task(self) -> SimpleNamespace:
        return SimpleNamespace(
            id="resume-compaction",
            objective="render a pelican bike animation",
            binding={"version": "fcode.intake/v1"},
        )

    def _events(self, *, compacted_through: int | None) -> list[dict]:
        data = _failed_observation_data()
        events = [{
            "type": "tool_succeeded",
            "payload": {
                "detail": {
                    "round": 1,
                    "tool": data["tool"],
                    "arguments": data["arguments"],
                    "result": data["result"],
                    "result_hash": data["result_hash"],
                    "trust": data["trust"],
                }
            },
        }]
        if compacted_through is not None:
            events.append({
                "type": "context_compacted",
                "payload": {
                    "detail": {
                        "from_round": 1,
                        "through_round": compacted_through,
                        "inlined_from_round": None,
                        "folded_count": 1,
                        "pinned_count": 0,
                        "levels": {"full": 0, "summary": 0, "index": 1},
                    }
                },
            })
        return events

    def test_restore_rebuilds_projected_inline_and_full_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = self._loop(tmp)
            memory = loop.restore(self._task(), events=self._events(compacted_through=None))
            self.assertEqual(len(memory.records), 1)
            data = _failed_observation_data()
            self.assertEqual(memory.records[0].arguments, data["arguments"])
            context = memory.build(2, {})
            row = context["observations"][0]
            self.assertTrue(row["arguments_truncated"])
            self.assertEqual(
                row["arguments_sha256"],
                hashlib.sha256(
                    canonical_json(data["arguments"]).encode("utf-8")
                ).hexdigest(),
            )
            self.assertEqual(memory.records[0].result_hash, data["result_hash"])

    def test_restore_and_index_recovery_do_not_duplicate_compaction_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = self._loop(tmp)
            memory = loop.restore(self._task(), events=self._events(compacted_through=1))
            self.assertEqual(memory.folded_through, 1)
            memory.observation_budget = 500
            context = memory.build(2, {})
            self.assertEqual(context["observations"], [])
            index = context["observation_index"]
            self.assertEqual(len(index), 1)
            self.assertEqual(index[0]["round"], 1)
            self.assertEqual(index[0]["result_hash"], index_row_hash())
            # The committed chain already recorded through_round=1; rebuilding
            # the same index after recovery must not emit a duplicate marker.
            self.assertIsNone(memory.pending_compaction)
            self.assertEqual(memory.folded_through, 1)

            # A deeper fold after recovery advances the cursor once.
            _record_generic(memory, 2)
            memory.observation_budget = 100
            extended = memory.build(3, {})
            self.assertEqual(len(extended["observation_index"]), 2)
            marker = memory.pending_compaction
            self.assertIsNotNone(marker)
            self.assertEqual(marker["from_round"], 1)
            self.assertEqual(marker["through_round"], 2)
            self.assertEqual(marker["folded_count"], 2)
            self.assertEqual(marker["levels"]["index"], 2)
            self.assertEqual(memory.folded_through, 2)

    def test_restore_without_compaction_event_still_emits_one_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = self._loop(tmp)
            memory = loop.restore(self._task(), events=self._events(compacted_through=None))
            memory.observation_budget = 500
            memory.build(2, {})
            marker = memory.pending_compaction
            self.assertIsNotNone(marker)
            self.assertEqual(marker["through_round"], 1)
            self.assertEqual(memory.folded_through, 1)

    def test_malformed_compaction_event_does_not_break_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            loop = self._loop(tmp)
            events = self._events(compacted_through=None)
            events.append({
                "type": "context_compacted",
                "payload": {"detail": {"through_round": "not-an-int"}},
            })
            memory = loop.restore(self._task(), events=events)
            self.assertEqual(memory.folded_through, 0)
            self.assertEqual(len(memory.records), 1)


class RecallAndLoopContinuityTests(unittest.TestCase):
    def test_recall_projects_oversized_arguments_and_forwards_evidence_hash(self) -> None:
        data = _failed_observation_data()
        arguments, metadata = summarize_observation_arguments(data["arguments"])
        records = [{
            "round": 1,
            "tool": "write_file",
            "arguments": arguments,
            **metadata,
            "summary": {"path": "script.py", "bytes": data["result"]["bytes"]},
            "result_hash": data["result_hash"],
        }]
        result = build_recall_tool(lambda: records).handler({"round": 1})
        hit = result["hits"][0]
        self.assertTrue(hit["arguments_truncated"])
        self.assertEqual(hit["arguments"]["path"], "script.py")
        self.assertEqual(hit["arguments_chars"], len(canonical_json(data["arguments"])))
        self.assertEqual(
            hit["arguments_sha256"],
            hashlib.sha256(canonical_json(data["arguments"]).encode("utf-8")).hexdigest(),
        )
        self.assertLess(len(canonical_json(hit)), 8_000)

    def test_real_failed_write_payload_survives_a_real_loop_round(self) -> None:
        from flowagent.demo.fixtures import get_scenario
        from flowagent.domains.general import GENERAL_DOMAIN
        from flowagent.providers.base import Proposal
        from flowagent.tools.general.sandbox import WorkspaceSandbox
        from flowagent.core.contracts import PLAN_VERSION

        data = _failed_observation_data()
        content = data["arguments"]["content"]

        def proposal(*steps: dict) -> Proposal:
            return Proposal(
                plan={"version": PLAN_VERSION, "steps": list(steps)},
                provider="scripted", model="scripted-v1", tokens=10, cost_microusd=1,
            )

        class ScriptedProvider:
            name = "scripted"
            model = "scripted-v1"

            def __init__(self) -> None:
                self.calls = 0
                self.contexts: list[dict] = []

            def propose(self, context: dict) -> Proposal:
                self.contexts.append(context)
                self.calls += 1
                if self.calls == 1:
                    return proposal({
                        "id": "write-script",
                        "tool": "write_file",
                        "arguments": {"path": "script.py", "content": content},
                    })
                return proposal({
                    "id": "write-report",
                    "tool": "write_file",
                    "arguments": {"path": "report.md", "content": "# 完成\n"},
                })

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            scenario = get_scenario("general-research")
            world = GENERAL_DOMAIN.create_world(
                spec={"mode": "open"},
                sandbox=WorkspaceSandbox(root / "workspace"),
            )
            world.sandbox.ensure()
            store = TaskStore(root / "task.sqlite")
            provider = ScriptedProvider()
            harness = Harness(
                store=store,
                registry=ToolRegistry(world.build_tools()),
                provider=provider,
                world=world,
                limits=scenario.limits,
                receipts=ReceiptStore(store),
                verifier=lambda observation: world.verify_observation(observation),
                plan_extension=False,
            )
            task = harness.create(
                task_id="task-hotfix-e2e",
                objective="创建渲染脚本并写完成报告",
                principal="test",
                binding={"scenario": scenario.key},
                allowed_tools=list(scenario.allowed_tools),
                grant=dict(scenario.grant),
            )
            final = Loop(
                harness,
                planner=GENERAL_DOMAIN.make_planner(world),
                max_rounds=6,
                result_tools=GENERAL_DOMAIN.result_tools,
            ).run(task.id)

            self.assertEqual(final.status, "succeeded", final.failure)
            self.assertEqual(provider.calls, 2)
            # Round 2 sees the round-1 write projection inline, not folded.
            second = provider.contexts[1]
            self.assertEqual(len(second["observations"]), 1)
            self.assertNotIn("observation_index", second)
            row = second["observations"][0]
            self.assertTrue(row["arguments_truncated"])
            self.assertEqual(row["arguments"]["path"], "script.py")
            self.assertEqual(
                row["arguments_sha256"],
                hashlib.sha256(
                    canonical_json(data["arguments"]).encode("utf-8")
                ).hexdigest(),
            )
            events = store.events(final.id)
            self.assertFalse(any(e["type"] == "context_compacted" for e in events))
            self.assertEqual(
                (world.sandbox.root / "script.py").read_bytes(),
                content.encode("utf-8"),
            )
            store.verify_chain(final.id)
            store.close()


def index_row_hash() -> str:
    return _failed_observation_data()["result_hash"][:12]


if __name__ == "__main__":
    unittest.main()
