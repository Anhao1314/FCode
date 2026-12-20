"""Outcome and efficiency replace the call ration (slice E1).

Five properties, each replayed offline with a scripted provider:

1. the call count is the operator's loop guard, not a worst-case cost estimate;
2. the default ledger rule still never spends past a ceiling — a top-level
   Work run is instead admitted by what it has spent (``test_one_call_slack``);
3. a pure repeat loop is stopped as NO_PROGRESS after the original and two
   identical repeats, and what it already wrote stays on disk;
4. the model is not shown how many calls it has left, while frozen finance
   contexts keep the full budget snapshot;
5. efficiency is projected from the event chain, so a replay recomputes it.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
for folder in ("src", "viewer", "tests"):
    sys.path.insert(0, str(ROOT / folder))

from flowagent.core.contracts import PLAN_VERSION  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.graph_loop import GraphLoop, _HAS_LANGGRAPH  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.runtime.progress import (  # noqa: E402
    Action,
    ProgressTracker,
    actions_by_round,
    actions_from_records,
    efficiency_report,
    idle_reason,
    run_efficiency,
)
from test_plan_extension import Stack, addition, step  # noqa: E402

#: What one DeepSeek call reserves before dispatch: ``providers/deepseek.py``
#: charges ``max_packet_tokens + max_tokens`` = 4,096 + 32,768.
DEEPSEEK_RESERVE_TOKENS = 4_096 + 32_768
#: The same call at list price, as the LIVE-01 ledger recorded it.
DEEPSEEK_RESERVE_COST_MICROUSD = 17_415
#: The general-research envelope. Before E1, ``6,000 + 32,768`` per call made
#: it worth three calls; a real call uses about a thousand output tokens.
LIMITS = BudgetLimits(max_calls=16, max_reads=64, max_cost_microusd=500_000,
                      max_tokens=120_000)
USABLE_TOKENS_PER_CALL = 9_000

FIX = step("edit_file", {
    "path": "stats.py",
    "old_text": "    return sum(values) // len(values)",
    "new_text": "    return sum(values) / len(values)",
})
REPORT = step("write_file", {"path": "SUMMARY.md", "content": "# Fix report\n"})


def read(path: str) -> dict:
    return step("read_file", {"path": path})


class ShapedProvider:
    """Scripted proposals that reserve and report like a real paid provider."""

    name = "scripted"
    model = "scripted-v1"
    reserve_tokens = DEEPSEEK_RESERVE_TOKENS
    reserve_cost_microusd = DEEPSEEK_RESERVE_COST_MICROUSD

    def __init__(self, rounds: list[tuple[dict, list[dict]]]) -> None:
        self.rounds = list(rounds)
        self.contexts: list[dict] = []

    def propose(self, context: dict) -> Proposal:
        self.contexts.append(context)
        action, additions = self.rounds.pop(0) if self.rounds else (
            step("report_blocked", {"reason": "script ran out"}, "stop"), [],
        )
        plan: dict = {"version": PLAN_VERSION, "steps": [action]}
        if additions:
            plan["additions"] = additions
        return Proposal(
            plan=plan, provider=self.name, model=self.model,
            tokens=USABLE_TOKENS_PER_CALL, cost_microusd=1_500,
            latency_ms=1, todo_id=action.get("id"),
        )


def _has_float(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(_has_float(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_float(item) for item in value)
    return False


def _started(round_no: int, tool: str, arguments: dict, call: str) -> dict:
    return {"type": "tool_started", "at": f"2026-12-10T16:00:0{round_no}.000Z",
            "payload": {"detail": {"round": round_no, "tool": tool,
                                   "arguments": arguments, "tool_call_id": call}}}


def _done(round_no: int, tool: str, arguments: dict, digest: str) -> dict:
    return {"type": "tool_succeeded", "at": f"2026-12-10T16:00:0{round_no}.500Z",
            "payload": {"detail": {"round": round_no, "tool": tool, "arguments": arguments,
                                   "result": {}, "result_hash": digest}}}


def _failed(round_no: int, tool: str, arguments: dict, code: str) -> dict:
    return {"type": "tool_failed", "at": f"2026-12-10T16:00:0{round_no}.500Z",
            "payload": {"detail": {"round": round_no, "tool": tool, "arguments": arguments,
                                   "code": code}}}


class IdleReasonTests(unittest.TestCase):
    def test_the_same_action_with_the_same_result_is_a_repeat(self) -> None:
        first = Action(1, "read_file_raw", {"path": "a.py"}, "h1")
        self.assertEqual(idle_reason([first], [Action(2, "read_file_raw", {"path": "a.py"}, "h1")]),
                         "repeated_actions")

    def test_new_content_new_arguments_or_a_new_action_are_progress(self) -> None:
        first = Action(1, "read_file_raw", {"path": "a.py"}, "h1")
        self.assertIsNone(idle_reason([first], [Action(2, "read_file_raw", {"path": "a.py"}, "h2")]))
        self.assertIsNone(idle_reason([first], [Action(2, "read_file_raw", {"path": "b.py"}, "h1")]))
        other = Action(1, "read_file_raw", {"path": "a.py"}, "h1")
        self.assertIsNone(idle_reason(
            [first], [Action(2, "read_file_raw", {"path": "a.py"}, "h1"),
                      Action(2, "run_command", {"command": "ls"}, "h9")]))
        self.assertIsNone(idle_reason([first], []))

    def test_a_cached_full_read_is_compared_by_file_digest(self) -> None:
        # The second full read omits its content, so its result hash differs;
        # the file digest proves nothing changed.
        first = Action(1, "read_file", {"path": "a.py"}, "h1", {"sha256": "f1"})
        again = Action(2, "read_file", {"path": "a.py"}, "h2", {"sha256": "f1"})
        self.assertEqual(idle_reason([first], [again]), "repeated_actions")
        changed = Action(2, "read_file", {"path": "a.py"}, "h2", {"sha256": "f2"})
        self.assertIsNone(idle_reason([first], [changed]))

    def test_repeating_part_of_the_previous_round_still_added_nothing(self) -> None:
        first = Action(1, "read_file_raw", {"path": "a.py"}, "h1")
        second = Action(1, "read_file_raw", {"path": "b.py"}, "h2")
        self.assertEqual(idle_reason([first, second], [Action(2, "read_file_raw", {"path": "a.py"}, "h1")]),
                         "repeated_actions")

    def test_a_folded_repeat_of_a_read_or_check_is_compared_by_what_it_is_about(self) -> None:
        fresh = Action(1, "read_file_raw", {"path": "a.py"}, "r1", {"sha256": "f1", "content": "x"})
        folded = Action(2, "read_file_raw", {"path": "a.py"}, "r2",
                        {"file_sha256": "f1", "unchanged": True, "content": ""})
        self.assertEqual(idle_reason([fresh], [folded]), "repeated_actions")
        first = Action(1, "motion_check", {"path": "index.html"}, "r1",
                       {"sha256": "art", "cached": False})
        cached = Action(2, "motion_check", {"path": "index.html"}, "r2",
                        {"sha256": "art", "cached": True, "cache_note": "no new render"})
        self.assertEqual(idle_reason([first], [cached]), "repeated_actions")
        edited = Action(2, "motion_check", {"path": "index.html"}, "r3",
                        {"sha256": "art2", "cached": False})
        self.assertIsNone(idle_reason([first], [edited]))

    def test_a_command_is_compared_by_output_not_by_how_long_it_took(self) -> None:
        first = Action(1, "run_command", {"command": "ls"}, "r1",
                       {"exit_code": 1, "output": "FAIL", "duration_ms": 75})
        again = Action(2, "run_command", {"command": "ls"}, "r2",
                       {"exit_code": 1, "output": "FAIL", "duration_ms": 81})
        self.assertEqual(idle_reason([first], [again]), "repeated_actions")
        fixed = Action(2, "run_command", {"command": "ls"}, "r3",
                       {"exit_code": 0, "output": "OK", "duration_ms": 81})
        self.assertIsNone(idle_reason([first], [fixed]))

    def test_waiting_on_a_job_or_subagent_is_time_passing_not_a_loop(self) -> None:
        wait = Action(1, "job_control", {"job_id": "j1", "action": "wait"}, "still-running")
        self.assertIsNone(idle_reason([wait], [Action(2, "job_control", {"job_id": "j1", "action": "wait"}, "still-running")]))

    def test_an_unrecorded_result_is_never_treated_as_a_repeat(self) -> None:
        blank = Action(1, "read_file_raw", {"path": "a.py"}, "")
        self.assertIsNone(idle_reason([blank], [Action(2, "read_file_raw", {"path": "a.py"}, "")]))

    def test_the_same_failure_twice_is_named_as_such(self) -> None:
        broke = Action(1, "edit_file", {"path": "a.py"}, "", error_code="ANCHOR_NOT_FOUND")
        self.assertEqual(idle_reason([broke], [Action(2, "edit_file", {"path": "a.py"}, "", error_code="ANCHOR_NOT_FOUND")]),
                         "repeated_failure")
        other = Action(2, "edit_file", {"path": "a.py"}, "", error_code="ANCHOR_AMBIGUOUS")
        self.assertIsNone(idle_reason([broke], [other]))
        fixed = Action(2, "edit_file", {"path": "a.py"}, "h1")
        self.assertIsNone(idle_reason([broke], [fixed]))


class TrackerTests(unittest.TestCase):
    def test_one_wasted_round_is_notice_two_are_a_stop_and_a_good_round_resets(self) -> None:
        tracker = ProgressTracker()
        read = [Action(1, "read_file_raw", {"path": "a.py"}, "h1")]
        first = tracker.observe(2, read, read)
        self.assertTrue(first["notice"])
        self.assertEqual((first["streak"], first["notice"], first["stop"]), (1, True, False))
        second = tracker.observe(3, read, read)
        self.assertEqual((second["streak"], second["notice"], second["stop"]), (2, True, True))
        moved = tracker.observe(4, read, [Action(4, "write_file", {"path": "o"}, "h7")])
        self.assertEqual((moved["label"], moved["streak"], moved["stop"]), ("neutral", 0, False))
        self.assertEqual(tracker.idle_rounds, [2, 3])
        self.assertEqual(tracker.longest, 2)

    def test_reads_only_and_exact_separate_the_read_notice_from_the_general_one(self) -> None:
        tracker = ProgressTracker()
        two = [Action(1, "read_file_raw", {"path": "a.py"}, "h1"),
               Action(1, "ls_workspace", {}, "h2")]
        exact = tracker.observe(2, two, [Action(2, "read_file_raw", {"path": "a.py"}, "h1"),
                                         Action(2, "ls_workspace", {}, "h2")])
        self.assertEqual((exact["reads_only"], exact["exact"]), (True, True))
        tracker.observe(3, [], [])
        part = tracker.observe(4, two, [Action(4, "read_file_raw", {"path": "a.py"}, "h1")])
        self.assertEqual((part["reads_only"], part["exact"]), (True, False))
        command = [Action(1, "run_command", {"command": "ls"}, "h5")]
        general = tracker.observe(5, [], [])
        general = tracker.observe(6, command, [Action(6, "run_command", {"command": "ls"}, "h5")])
        self.assertEqual(general["reads_only"], False)


class EfficiencyReportTests(unittest.TestCase):
    def test_actions_are_paired_per_round_in_outcome_order(self) -> None:
        events = [
            _started(1, "read_file_raw", {"path": "a"}, "c1"),
            _done(1, "read_file_raw", {"path": "a"}, "h1"),
            _started(2, "write_file", {"path": "o"}, "c2"),
            _started(2, "run_command", {"command": "ls"}, "c3"),
            _done(2, "run_command", {"command": "ls"}, "h9"),
            _failed(2, "write_file", {"path": "o"}, "DENIED"),
            # An outcome whose start never made it onto the chain still counts.
            _done(3, "read_file_raw", {"path": "b"}, "h3"),
        ]
        rounds = actions_by_round(events)
        self.assertEqual([action.tool for action in rounds[1]], ["read_file_raw"])
        self.assertEqual([action.tool for action in rounds[2]], ["run_command", "write_file"])
        self.assertEqual(rounds[2][1].error_code, "DENIED")
        self.assertEqual(len(rounds[3]), 1)

    def test_the_report_counts_idle_rounds_with_the_loops_verdicts(self) -> None:
        read = {"path": "a"}
        events = [
            _started(1, "read_file_raw", read, "c1"), _done(1, "read_file_raw", read, "h1"),
            _started(2, "read_file_raw", read, "c2"), _done(2, "read_file_raw", read, "h1"),
            _started(3, "read_file_raw", read, "c3"), _done(3, "read_file_raw", read, "h1"),
            _started(4, "read_file_raw", {"path": "b"}, "c4"),
            _done(4, "read_file_raw", {"path": "b"}, "h2"),
            _started(5, "run_command", {"command": "test"}, "c5"),
            _failed(5, "run_command", {"command": "test"}, "FAILED"),
            _started(6, "run_command", {"command": "test"}, "c6"),
            _failed(6, "run_command", {"command": "test"}, "FAILED"),
            {"type": "task_failed", "at": "2026-12-10T16:00:10.000Z",
             "payload": {"detail": {"code": "NO_PROGRESS"}}},
        ]
        for round_no in range(1, 7):
            events.append({"type": "model_started",
                           "at": f"2026-12-10T16:00:0{round_no}.000Z",
                           "payload": {"detail": {"round": round_no}}})
        report = efficiency_report(events, ledger={
            "calls_used": 6, "reads_used": 6, "tokens_used": 69_257, "cost_used": 139_320,
            "cost_settled": False,
        }, status="failed")
        self.assertEqual(report["rounds"], 6)
        self.assertEqual(report["model_rounds"], 6)
        self.assertEqual(report["actions"], 6)
        self.assertEqual(report["failed_actions"], 2)
        self.assertEqual([item["round"] for item in report["idle"]], [2, 3, 6])
        self.assertEqual([item["reason"] for item in report["idle"]],
                         ["repeated_actions", "repeated_actions", "repeated_failure"])
        self.assertEqual(report["idle_rounds"], 3)
        self.assertEqual(report["idle_ratio_bp"], 5_000)
        self.assertEqual(report["longest_idle_streak"], 2)
        self.assertEqual(report["elapsed_ms"], 9_000)
        self.assertEqual(report["failure_code"], "NO_PROGRESS")
        self.assertEqual(report["ledger"]["tokens_used"], 69_257)
        self.assertFalse(report["ledger"]["cost_settled"])
        self.assertFalse(_has_float(report))

    def test_a_store_that_cannot_be_read_is_unavailable_not_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_efficiency(pathlib.Path(tmp) / "missing.sqlite")["status"],
                             "unavailable")
            empty = pathlib.Path(tmp) / "empty.sqlite"
            empty.write_bytes(b"not a database")
            report = run_efficiency(empty)
            self.assertEqual(report["status"], "unavailable")
            self.assertIn("reason", report)


class LoopReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stack = Stack(tmp.name)
        self.addCleanup(self.stack.close)

    def _drive(self, provider: ShapedProvider, *, limits=LIMITS, engine=Loop,
               max_rounds: int = 24):
        harness = self.stack.harness(provider, limits=limits)
        task = self.stack.task(harness)
        loop = engine(
            harness, planner=GENERAL_DOMAIN.make_planner(self.stack.world),
            max_rounds=max_rounds, result_tools=GENERAL_DOMAIN.result_tools,
        )
        return harness, loop.run(task.id)

    def test_ten_real_calls_finish_where_three_were_allowed(self) -> None:
        # The pre-E1 count: budget // (6,000 + the full output allowance).
        self.assertEqual(120_000 // (6_000 + 32_768), 3)
        self.assertEqual(_operator_call_count(), 16)
        rounds = [(read("stats.py"), []), (read("test_stats.py"), []), (read("README.md"), []),
                  (step("read_file", {"path": "stats.py", "offset": 0, "limit": 1}), []),
                  (step("read_file", {"path": "stats.py", "offset": 1, "limit": 1}), []),
                  (step("read_file", {"path": "stats.py", "offset": 2, "limit": 1}), []),
                  (step("read_file", {"path": "stats.py", "offset": 3, "limit": 1}), []),
                  (step("read_file", {"path": "stats.py", "offset": 4, "limit": 1}), []),
                  (FIX, []), (REPORT, [])]
        provider = ShapedProvider(rounds)
        harness, final = self._drive(provider)
        self.assertEqual(final.status, "succeeded", final.failure)
        snapshot = harness.budget(final).snapshot()
        self.assertEqual(snapshot["calls_used"], 10)
        self.assertEqual(snapshot["tokens_used"], 10 * USABLE_TOKENS_PER_CALL)
        self.assertEqual(len(provider.contexts), 10)
        harness.store.verify_chain(final.id)

    def test_the_default_rule_still_stops_at_the_ceiling(self) -> None:
        for index in range(24):
            (self.stack.ws / f"note{index}.txt").write_text(f"note {index}\n", encoding="utf-8")
        provider = ShapedProvider([(read(f"note{index}.txt"), []) for index in range(24)])
        harness, final = self._drive(provider)
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "BUDGET_EXCEEDED")
        self.assertEqual(final.failure["diagnostics"]["dimension"], "tokens")
        snapshot = harness.budget(final).snapshot()
        # Ten calls settle at 90,000; the eleventh would have needed 126,864.
        self.assertEqual(snapshot["calls_used"], 10)
        self.assertLessEqual(snapshot["tokens_used"], 120_000)
        self.assertEqual(len(provider.contexts), 10, "the refused call was never sent")
        harness.store.verify_chain(final.id)

    def test_a_pure_read_loop_stops_after_two_repeats(self) -> None:
        provider = ShapedProvider([(read("stats.py"), [])] * 8)
        harness, final = self._drive(provider, max_rounds=12)
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "NO_PROGRESS")
        self.assertEqual(len(provider.contexts), 3, "the original read and two identical repeats")
        self.assertNotIn("repeated_reads", provider.contexts[1])
        self.assertEqual(provider.contexts[2]["repeated_reads"]["rounds"], [1, 2])
        diagnostics = final.failure["diagnostics"]
        self.assertEqual(diagnostics["reason"], "repeated_actions")
        self.assertEqual(diagnostics["idle_rounds"], [2, 3])
        self.assertEqual(harness.budget(final).snapshot()["calls_used"], 3)

    def test_what_the_loop_already_wrote_stays_on_disk(self) -> None:
        partial = step("write_file", {"path": "notes.md", "content": "partial findings\n"})
        rounds = [(partial, [addition("later", "read_file", {"path": "README.md"})]),
                  (read("stats.py"), []), (read("stats.py"), []), (read("stats.py"), [])]
        provider = ShapedProvider(rounds)
        harness, final = self._drive(provider, max_rounds=12)
        self.assertEqual(final.failure["code"], "NO_PROGRESS")
        self.assertEqual((self.stack.ws / "notes.md").read_text(), "partial findings\n")
        report = run_efficiency(self.stack.tmp / "task.sqlite", status=final.status)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["rounds"], 4)
        self.assertEqual(report["idle_rounds"], 2)
        self.assertEqual(report["idle_ratio_bp"], 5_000)
        self.assertEqual(report["ledger"]["calls_used"], 4)
        self.assertTrue(report["ledger"]["cost_settled"], "the scripted provider reports a cost")
        self.assertEqual(report["failure_code"], "NO_PROGRESS")

    def test_a_command_repeated_with_identical_output_gets_the_general_notice(self) -> None:
        command = step("run_command", {"command": "git", "args": ["status"]})
        # git status is a legal read-only command; its output cannot change
        # here because nothing in the workspace is touched between rounds.
        provider = ShapedProvider([(command, [])] * 6)
        harness, final = self._drive(provider, max_rounds=10)
        self.assertEqual(final.failure["code"], "NO_PROGRESS")
        self.assertIn("progress_guard", provider.contexts[2])
        self.assertEqual(provider.contexts[2]["progress_guard"]["reason"], "repeated_actions")
        self.assertNotIn("repeated_reads", provider.contexts[2])

    def test_the_model_is_not_told_how_many_calls_are_left(self) -> None:
        provider = ShapedProvider([(read("stats.py"), []), (read("README.md"), []), (REPORT, [])])
        self._drive(provider)
        for context in provider.contexts:
            budget = context["budget"]
            self.assertNotIn("calls_remaining", budget)
            self.assertNotIn("max_calls", budget["limits"])
            self.assertEqual(budget["limits"]["max_tokens"], 120_000)
            self.assertIn("tokens_used", budget)

    def test_frozen_contexts_keep_the_full_budget_snapshot(self) -> None:
        provider = ShapedProvider([(read("stats.py"), []), (REPORT, [])])
        harness = self.stack.harness(provider, limits=LIMITS)
        loop = Loop(harness, planner=GENERAL_DOMAIN.make_planner(self.stack.world),
                    max_rounds=4, result_tools=GENERAL_DOMAIN.result_tools)
        snapshot = {"calls_used": 1, "calls_remaining": 15, "limits": {"max_calls": 16},
                    "family": {"scope": "family:r", "remaining": {"calls": 3, "tokens": 10}}}
        trimmed = loop._model_budget(snapshot)
        self.assertNotIn("calls_remaining", trimmed)
        self.assertEqual(trimmed["limits"], {})
        self.assertEqual(trimmed["family"]["remaining"], {"tokens": 10})
        self.assertEqual(snapshot["calls_remaining"], 15, "the caller's dict is not mutated")
        # A frozen (finance) context renders the snapshot exactly as it was.
        loop.memory_prompt_profile = None
        self.assertIs(loop._model_budget(snapshot), snapshot)

    def test_records_of_one_round_come_back_in_call_order(self) -> None:
        class Record:
            def __init__(self, round_no: int, tool: str) -> None:
                self.round, self.tool = round_no, tool
                self.arguments, self.result, self.result_hash = {"path": tool}, {}, "h"

        records = [Record(1, "a"), Record(2, "b"), Record(2, "c")]
        self.assertEqual([action.tool for action in actions_from_records(records, 2)], ["b", "c"])
        self.assertEqual(actions_from_records(records, 3), [])

    @unittest.skipUnless(_HAS_LANGGRAPH, "langgraph is not installed")
    def test_the_graph_engine_stops_the_same_loop(self) -> None:
        provider = ShapedProvider([(read("stats.py"), [])] * 8)
        _, final = self._drive(provider, engine=GraphLoop, max_rounds=12)
        self.assertEqual(final.failure["code"], "NO_PROGRESS")
        self.assertEqual(len(provider.contexts), 3)


def _operator_call_count() -> int:
    from types import SimpleNamespace

    from console_common import _scaled_budget_for_prices

    price = SimpleNamespace(input_microusd_per_mtok=280_000, output_microusd_per_mtok=1_100_000)
    return _scaled_budget_for_prices(LIMITS, price, 32_768)["max_calls"]


if __name__ == "__main__":
    unittest.main()
