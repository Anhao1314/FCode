"""Scripted proposals, real Work execution, verified on-disk edits and replay."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flowagent.core.contracts import AgentError
from flowagent.runtime.loop import Loop
from flowagent.runtime.graph_loop import GraphLoop
from test_fast_batch_loop import _proposal
from test_plan_extension import GENERAL_DOMAIN, PlannedProvider, Stack, addition, step
from test_verification import DECLARATION, Stack as VerifiedStack, spec_with


def edit(anchor):
    return step("edit_file", {"path": "stats.py", "old_text": anchor,
                              "new_text": "    return sum(values) / len(values)"})


READ = step("read_file", {"path": "stats.py"})
FIX = edit("    return sum(values) // len(values)")
REPORT = step("write_file", {"path": "SUMMARY.md", "content": "# summary\n"})
BAD = step("grep_workspace", {"pattern": "("})


def events(store, task, kind):
    return [e["payload"]["detail"] for e in store.events(task.id) if e["type"] == kind]


class WorkRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stack = Stack(tmp.name)
        self.addCleanup(self.stack.close)

    def build(self, provider, *, fast=False):
        harness = self.stack.harness(provider)
        if fast:
            harness.max_steps = 4
        task = self.stack.task(harness)
        return harness, task

    def loop(self, harness, cls=Loop):
        return cls(harness, planner=GENERAL_DOMAIN.make_planner(self.stack.world),
                   max_rounds=9, result_tools=GENERAL_DOMAIN.result_tools)

    def test_missing_anchor_replans_reads_real_file_and_repairs(self):
        provider, harness, _, _, final = self.stack.run([
            (edit("not here"), []), (READ, []), (FIX, []), (REPORT, []),
        ])
        self.assertEqual(final.status, "succeeded", final.failure)
        self.assertIn("sum(values) / len(values)", (self.stack.ws / "stats.py").read_text())
        self.assertEqual(len(events(harness.store, final, "tool_failed")), 1)
        feedback = provider.contexts[1]["rejected_proposals"][-1]
        self.assertEqual(feedback["code"], "SANDBOX_EDIT_ANCHOR_NOT_FOUND")
        self.assertIn("read_file", feedback["message"])
        self.assertEqual(harness.budget(final).snapshot()["calls_used"], 4)
        harness.store.verify_chain(final.id)

    def test_ambiguous_edit_cannot_mutate_a_file_or_retry_forever(self):
        original = (self.stack.ws / "stats.py").read_text()
        provider, harness, _, _, final = self.stack.run([(edit("values"), [])] * 5)
        self.assertEqual(final.failure["code"], "SANDBOX_EDIT_ANCHOR_AMBIGUOUS")
        self.assertEqual(len(provider.contexts), 3)
        self.assertEqual((self.stack.ws / "stats.py").read_text(), original)
        offers = events(harness.store, final, "tool_repair_requested")
        self.assertEqual([o["attempt"] for o in offers], [1, 2])

    def test_unknown_outcome_wins_over_a_repairable_code(self):
        provider = PlannedProvider([(FIX, []), (REPORT, [])])
        harness, task = self.build(provider)
        error = AgentError("SANDBOX_EDIT_ANCHOR_NOT_FOUND", "unknown", details={"outcome": "unknown"})
        with patch.object(harness.registry, "execute", side_effect=error):
            final = self.loop(harness).run(task.id)
        self.assertEqual(final.failure["code"], "TOOL_OUTCOME_UNKNOWN")
        self.assertEqual(len(provider.contexts), 1)
        self.assertFalse(events(harness.store, final, "tool_repair_requested"))

    def test_budget_and_feedback_survive_restarting_the_loop(self):
        provider = PlannedProvider([(BAD, [])] * 5)
        harness, task = self.build(provider)
        propose = provider.propose

        def stop_at_boundary(context):
            if provider.contexts:
                raise AssertionError("unexpected dispatch")
            return propose(context)

        class Pause(Exception):
            pass

        def checkpoint(*args, **kwargs):
            raise Pause

        loop = self.loop(harness)
        with patch.object(provider, "propose", side_effect=stop_at_boundary), \
                patch.object(loop.observer, "round_end", side_effect=checkpoint):
            with self.assertRaises(Pause):
                loop.run(task.id)
        final = self.loop(harness).run(task.id)
        self.assertEqual(len(provider.contexts), 3)
        self.assertEqual(provider.contexts[1]["rejected_proposals"][-1]["code"], "GREP_PATTERN_INVALID")
        self.assertEqual(final.failure["code"], "GREP_PATTERN_INVALID")
        harness.store.verify_chain(task.id)

    def test_mixed_parallel_failures_charge_one_repair_per_batch(self):
        provider = PlannedProvider([])
        harness, task = self.build(provider, fast=True)
        batch = _proposal(BAD, step("read_file", {"path": "stats.py"}, "second"))
        with patch.object(provider, "propose", return_value=batch) as propose:
            final = self.loop(harness).run(task.id)
        self.assertEqual(final.failure["code"], "GREP_PATTERN_INVALID")
        self.assertEqual(propose.call_count, 3)
        self.assertEqual(len(events(harness.store, task, "tool_succeeded")), 3)
        self.assertEqual(len(events(harness.store, task, "tool_failed")), 3)
        self.assertEqual(len(events(harness.store, task, "tool_repair_requested")), 2)

    def test_gate_and_execution_errors_share_the_same_ceiling(self):
        invalid = step("read_file", {"path": "stats.py", "offset": 0})
        provider, harness, _, _, final = self.stack.run([
            (invalid, []), (BAD, []), (edit("missing"), []), (REPORT, []),
        ])
        self.assertEqual(final.failure["code"], "SANDBOX_EDIT_ANCHOR_NOT_FOUND")
        self.assertEqual(len(provider.contexts), 3)
        self.assertEqual(len(events(harness.store, final, "proposal_rejected")), 1)
        self.assertEqual(events(harness.store, final, "tool_repair_requested")[0]["attempt"], 2)
        self.assertFalse((self.stack.ws / "SUMMARY.md").exists())

    def test_changed_content_at_the_same_path_is_progress(self):
        provider = PlannedProvider([(READ, []), (READ, []), (REPORT, [])])
        harness, task = self.build(provider)
        propose = provider.propose

        def change(context):
            if len(provider.contexts) == 1:
                (self.stack.ws / "stats.py").write_text("updated")
            return propose(context)

        with patch.object(provider, "propose", side_effect=change):
            self.loop(harness).run(task.id)
        self.assertNotIn("repeated_reads", provider.contexts[2])

    def test_different_errors_in_one_batch_allow_one_new_proposal(self):
        provider = PlannedProvider([])
        harness, task = self.build(provider, fast=True)
        invalid = step("read_file", {"path": "stats.py"}, "invalid")
        execute = harness.registry.execute

        def fail_read(name, arguments):
            if name == "read_file":
                raise AgentError("READ_RANGE_INVALID", "range rejected by handler")
            return execute(name, arguments)

        with patch.object(harness.registry, "execute", side_effect=fail_read), \
                patch.object(provider, "propose", side_effect=[_proposal(BAD, invalid), _proposal(REPORT)]):
            final = self.loop(harness).run(task.id)
        self.assertEqual(final.status, "succeeded", final.failure)
        self.assertEqual(len(events(harness.store, task, "tool_failed")), 2)
        self.assertEqual(len(events(harness.store, task, "tool_repair_requested")), 1)
        self.assertIsNone(final.failure)

    def test_edit_feedback_is_not_a_general_retry_license(self):
        provider = PlannedProvider([(READ, []), (REPORT, [])])
        harness, task = self.build(provider)
        error = AgentError("SANDBOX_EDIT_ANCHOR_NOT_FOUND", "not an edit")
        with patch.object(harness.registry, "execute", side_effect=error):
            final = self.loop(harness).run(task.id)
        self.assertEqual(final.status, "failed")
        self.assertEqual(len(provider.contexts), 1)

    def test_repeated_reads_steer_without_forcing_a_write(self):
        provider, _, _, _, final = self.stack.run([(READ, []), (READ, []), (FIX, []), (REPORT, [])])
        self.assertEqual(final.status, "succeeded", final.failure)
        self.assertNotIn("repeated_reads", provider.contexts[1])
        self.assertEqual(provider.contexts[2]["repeated_reads"]["rounds"], [1, 2])
        self.assertNotIn("repeated_reads", provider.contexts[3])

    def test_distinct_reads_need_no_steering(self):
        other = step("read_file", {"path": "README.md"})
        provider, _, _, _, final = self.stack.run([(READ, []), (other, []), (REPORT, [])])
        self.assertEqual(final.status, "succeeded")
        self.assertNotIn("repeated_reads", provider.contexts[2])

    def test_graph_repair_discards_the_rest_of_the_invalid_batch(self):
        harness, task = self.build(PlannedProvider([]), fast=True)
        graph = self.loop(harness, GraphLoop)
        graph._task = task
        graph._memory = graph.restore(task)
        graph._plan = graph.rebuild_plan(task, graph._memory)
        graph._round_no = 1
        graph._steps = [edit("missing"), REPORT]
        graph._current_step = graph._steps[0]
        graph._step_index = 1
        # Start with a real validated proposal so normal transition rules apply.
        harness.provider.rounds.append((graph._current_step, []))
        graph._task, _ = harness.propose(task, graph._memory.build(1, {}, graph._plan))
        self.assertFalse(graph._node_execute_step({}).get("done"))
        self.assertTrue(graph._node_step_dispatch({})["batch_done"])
        self.assertFalse((self.stack.ws / "SUMMARY.md").exists())


class VerificationTests(unittest.TestCase):
    def test_failed_host_check_never_abandons_advice_or_records_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = VerifiedStack(tmp, spec_with(DECLARATION))
            try:
                provider = PlannedProvider([
                    (step("ls_workspace", {}), [addition("extra", "read_file", {"path": "README.md"})]),
                    (REPORT, []),
                ])
                harness = stack.harness(provider)
                harness.max_steps = 4
                task = Stack.task(stack, harness)
                loop = Loop(harness, planner=GENERAL_DOMAIN.make_planner(stack.world),
                            max_rounds=2, result_tools=GENERAL_DOMAIN.result_tools)
                final = loop.run(task.id)
                self.assertEqual(final.status, "failed")
                self.assertFalse(events(harness.store, final, "task_succeeded"))
                actions = [e["action"] for e in events(harness.store, final, "plan_steered")]
                self.assertNotIn("settle_advisory", actions)
                self.assertFalse(events(harness.store, final, "verification_result")[0]["verified"])
            finally:
                stack.close()

    def test_advice_only_settles_after_the_host_check_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            stack = VerifiedStack(tmp, spec_with(DECLARATION))
            self.addCleanup(stack.close)
            original = stack.harness

            def fast(*args, **kwargs):
                harness = original(*args, **kwargs)
                harness.max_steps = 4
                harness.plan_tool = True
                return harness

            with patch.object(stack, "harness", side_effect=fast):
                provider, harness, _, final = stack.run([
                    (step("ls_workspace", {}), [addition("extra", "read_file", {"path": "README.md"})]),
                    (REPORT, []), (FIX, []),
                ])
            self.assertEqual(final.status, "succeeded", final.failure)
            history = harness.store.events(final.id)
            order = [e["payload"]["detail"].get("verified") if e["type"] == "verification_result"
                     else "settle" for e in history if e["type"] == "verification_result"
                     or e["payload"]["detail"].get("action") == "settle_advisory"]
            self.assertEqual(order, [False, True, "settle"])
            restored = Loop(harness, planner=None, max_rounds=8, result_tools=()).restore(final)
            self.assertEqual(restored.verification_failures[-1]["exit_code"], 1)
            self.assertIn("test_stats.py", restored.verification_failures[-1]["command"])
            harness.store.verify_chain(final.id)
