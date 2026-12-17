"""R2-A contract: offline budget, adapters, refusal and accounting tests."""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.context_budget import (
    ContextBudget, Resource, allocate, estimate_json, measure_request, policy_from_env,
)
from flowagent.core.contracts import AgentError
from flowagent.core.store import TaskStore
from flowagent.core.receipts import ReceiptStore
from flowagent.runtime.budget import BudgetLimits
from flowagent.runtime.harness import Harness
from flowagent.tools.registry import ToolRegistry
from flowagent.providers.openai_compat import OpenAICompatProvider, PriceSnapshot
from flowagent.providers.prompt import render_prompt
from flowagent.chat import ChatService
from gov_chat import GovChatService
from test_gov_chat import FakeGovBots

ENV = {"FCODE_R2_CONTEXT_MODE": "enforce", "FCODE_R2_CONTEXT_WINDOW_TOKENS": "100",
       "FCODE_R2_CONTEXT_MARGIN_TOKENS": "0"}


class BudgetContractTests(unittest.TestCase):
    def test_off_ignores_unused_invalid_window(self):
        self.assertIsNone(policy_from_env({"FCODE_R2_CONTEXT_WINDOW_TOKENS": "bad"}))

    def test_requires_explicit_capacity(self):
        with self.assertRaises(KeyError):
            policy_from_env({"FCODE_R2_CONTEXT_MODE": "observe"})
        with self.assertRaises(ValueError):
            policy_from_env({**ENV, "FCODE_R2_CONTEXT_WINDOW_TOKENS": "-1"})

    def test_includes_tool_args_results_and_schemas(self):
        simple = [{"role": "assistant", "content": ""}]
        calls = [{"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "function": {"name": "t", "arguments": "x" * 1000}}]},
            {"role": "tool", "tool_call_id": "a", "content": "result"}]
        schemas = [{"name": "t", "description": "description" * 100}]
        self.assertGreater(measure_request(calls).input_tokens, measure_request(simple).input_tokens)
        self.assertGreater(measure_request(calls, schemas).input_tokens,
                           measure_request(calls).input_tokens)
        self.assertNotEqual(measure_request(calls, schemas).request_sha256,
                            measure_request(calls).request_sha256)

    def test_multilingual_estimate_and_determinism(self):
        self.assertGreater(estimate_json("中" * 100), estimate_json("a" * 100))
        self.assertEqual(measure_request([{"role": "user", "content": "a"}]),
                         measure_request([{"content": "a", "role": "user"}]))

    def test_reserve_output_and_margin(self):
        measure = measure_request([{"role": "user", "content": "hello"}])
        budget = ContextBudget(measure.input_tokens + 30, 20, 10)
        report = measure.assess(budget, "enforce")
        self.assertEqual(report["status"], "FIT_ESTIMATED")
        self.assertEqual(report["estimated_overflow_tokens"], 0)
        self.assertEqual(measure.assess(replace(budget, output_tokens=21),
                                        "enforce")["estimated_overflow_tokens"], 1)
        self.assertNotIn("hello", json.dumps(report))
        self.assertTrue(report["estimated"])

    def test_required_never_silently_removed(self):
        resources = [Resource("goal", "user:1", "goal", 30, True),
                     Resource("evidence", "tool:2", "evidence", 70, True),
                     Resource("optional", "memory:3", "memory", 1, False, 100)]
        result = allocate(resources, ContextBudget(100, 10, 0))
        self.assertTrue(result.blocked)
        self.assertEqual(result.selected_ids, ("goal", "evidence"))
        self.assertEqual(result.omitted_ids, ("optional",))

    def test_selection_priority_and_stable_order(self):
        resources = [Resource("a", "a", "optional", 10, False, 1),
                     Resource("b", "b", "goal", 10, True),
                     Resource("c", "c", "optional", 20, False, 3),
                     Resource("d", "d", "optional", 20, False, 3)]
        result = allocate(resources, ContextBudget(42, 5, 2), fixed_tokens=5)
        self.assertEqual(result.selected_ids, ("b", "c"))
        self.assertEqual(result.used_tokens, 35)
        self.assertFalse(result.blocked)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            ContextBudget(True, 1)
        r = Resource("x", "source", "goal", 1)
        with self.assertRaises(ValueError):
            allocate([r, r], ContextBudget(20, 1, 0))


class RuntimeTests(unittest.TestCase):
    def make_chat(self, cls=ChatService):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        if cls is GovChatService:
            service = cls(root / "chat.sqlite", root / "config.json", FakeGovBots())
        else:
            service = cls(root / "chat.sqlite", root / "config.json", workspace_root=root)
        self.addCleanup(service.close)
        config, provider = service._provider("mock")
        provider.stream = Mock(wraps=provider.stream)
        service._provider = Mock(return_value=(config, provider))
        return service, provider

    def records(self, service, thread):
        return [e["payload"]["detail"] for e in service.store.events(thread)
                if e["type"] == "context_budget_assessed"]

    def test_preflight_repacks_only_old_replies_and_measures_the_sent_request(self):
        with patch.dict(os.environ, {**ENV, "FCODE_CHAT_MOCK_DELAY": "0"}):
            service, provider = self.make_chat()
            thread = service._create_thread("scope")
            for i in range(2):
                service._append(thread, "chat_user", {"id": f"u{i}", "text": f"keep-{i}"})
                service._append(thread, "chat_assistant", {
                    "id": f"a{i}", "text": "older" * 4000 if not i else "recent",
                })
            service._append(thread, "chat_user", {"id": "u", "text": "continue"})
            messages = service._prompt_messages(thread.id)
            tools = service._tool_context()["tool_defs"]
            config, _ = service._provider("mock")
            cap = measure_request(messages, tools).input_tokens + config.max_completion_tokens - 1
            with patch.dict(os.environ, {"FCODE_R2_CONTEXT_WINDOW_TOKENS": str(cap)}):
                events = list(service._answer(thread, {"id": "u", "text": "continue"}, "mock"))
        self.assertEqual(events[-1]["type"], "done")
        sent = provider.stream.call_args.args[0]
        self.assertEqual([m["content"] for m in sent[1:]], ["keep-0", "keep-1", "recent", "continue"])
        report = self.records(service, thread.id)[0]
        self.assertEqual(report["omitted_assistant_messages"], 1)
        self.assertEqual(report["request_context_sha256"], measure_request(sent, tools).request_sha256)

    def test_chat_enforce_refuses_before_charge(self):
        with patch.dict(os.environ, {**ENV, "FCODE_CHAT_MOCK_DELAY": "0"}):
            service, provider = self.make_chat()
            events = list(service.send(thread_id=None, text="hello", model="mock"))
        self.assertEqual(events[-1]["code"], "CONTEXT_CAPACITY_EXCEEDED")
        provider.stream.assert_not_called()
        thread = events[-1]["thread_id"]
        self.assertEqual(service.get_thread(thread)["budget"]["calls_used"], 0)
        self.assertEqual(self.records(service, thread)[0]["status"], "PRESSURE")
        service.store.verify_chain(thread)

    def test_observe_keeps_dispatch_and_governance_context(self):
        with patch.dict(os.environ, {**ENV, "FCODE_R2_CONTEXT_MODE": "observe",
                                     "FCODE_CHAT_MOCK_DELAY": "0", "FCODE_GOV_COMPACT_TOKENS": "0"}):
            service, provider = self.make_chat(GovChatService)
            events = list(service.send(thread_id=None, text="hello", model="mock"))
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(provider.stream.call_count, 1)
        thread = events[-1]["thread_id"]
        rec = self.records(service, thread)[0]
        self.assertEqual(rec["status"], "PRESSURE")
        messages = provider.stream.call_args.args[0]
        tools = provider.stream.call_args.kwargs.get("tools") or []
        self.assertEqual(rec["request_context_sha256"], measure_request(messages, tools).request_sha256)
        service.store.verify_chain(thread)

    def test_chat_tools_reassessed_each_round(self):
        with patch.dict(os.environ, {**ENV, "FCODE_R2_CONTEXT_MODE": "observe",
                                     "FCODE_CHAT_MOCK_DELAY": "0",
                                     "FCODE_CHAT_MOCK_TOOLS": json.dumps([
                                         {"name": "read_file", "arguments": {"path": "test.txt"}}])}):
            service, provider = self.make_chat()
            (service._workspace_root / "test.txt").write_text("sample evidence" * 100)
            events = list(service.send(thread_id=None, text="read it", model="mock"))
        self.assertEqual(events[-1]["type"], "done")
        reports = self.records(service, events[-1]["thread_id"])
        self.assertEqual([r["round"] for r in reports], [1, 2])
        self.assertGreater(reports[0]["estimated_tool_tokens"], 0)
        self.assertGreater(reports[1]["estimated_input_tokens"], reports[0]["estimated_input_tokens"])

    def test_second_round_pressure_stops_without_second_charge(self):
        env = {**ENV, "FCODE_CHAT_MOCK_DELAY": "0",
               "FCODE_CHAT_MOCK_TOOLS": json.dumps([
                   {"name": "read_file", "arguments": {"path": "test.txt"}}])}
        with patch.dict(os.environ, env):
            service, provider = self.make_chat()
            (service._workspace_root / "test.txt").write_text("sample evidence " * 150)
            thread = service._create_thread("read it")
            # Use a real first-round projection as the boundary. Re-create
            # exactly the user event used by the actual send path.
            thread = service._append(thread, "chat_user", {"id": "u", "text": "read it"})
            messages = service._prompt_messages(thread.id)
            tools = service._tool_context()["tool_defs"]
            config, _ = service._provider("mock")
            first_capacity = measure_request(messages, tools).input_tokens + config.max_completion_tokens
            with patch.dict(os.environ, {"FCODE_R2_CONTEXT_WINDOW_TOKENS": str(first_capacity)}):
                events = list(service._answer(thread, {"id": "u", "text": "read it"}, "mock"))
        self.assertEqual(events[-1]["code"], "CONTEXT_CAPACITY_EXCEEDED")
        self.assertEqual(provider.stream.call_count, 1)
        reports = self.records(service, thread.id)
        self.assertEqual([r["status"] for r in reports], ["FIT_ESTIMATED", "PRESSURE"])
        self.assertEqual(service.get_thread(thread.id)["budget"]["calls_used"], 1)
        service.store.verify_chain(thread.id)

    def test_default_off_preserves_chain(self):
        with patch.dict(os.environ, {"FCODE_R2_CONTEXT_MODE": "off",
                                     "FCODE_CHAT_MOCK_DELAY": "0"}):
            service, provider = self.make_chat()
            events = list(service.send(thread_id=None, text="hello", model="mock"))
        self.assertEqual(events[-1]["type"], "done")
        self.assertFalse(self.records(service, events[-1]["thread_id"]))

    def make_work(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = TaskStore(pathlib.Path(tmp.name) / "task.sqlite")
        self.addCleanup(store.close)
        provider = OpenAICompatProvider(api_key="dummy", model="offline",
            base_url="http://127.0.0.1:1/v1", require_https=False,
            max_completion_tokens=8, price=PriceSnapshot(1, 2, "2026-12-12"))
        provider.propose = Mock(side_effect=AssertionError("must not dispatch"))
        harness = Harness(store=store, registry=ToolRegistry([]), provider=provider,
                          world=None, limits=BudgetLimits(10, 10, 1000000, 1000000),
                          receipts=ReceiptStore(store), prompt_profile="general")
        task = harness.create(task_id="t", objective="test", principal="operator",
                              binding={}, allowed_tools=[], grant={})
        return harness, provider, task

    def test_work_preflight_blocks_before_reserve(self):
        harness, provider, task = self.make_work()
        with patch.dict(os.environ, ENV):
            with self.assertRaises(AgentError) as caught:
                harness.propose(task, {"round": 1, "state": {}, "prompt_profile": "general"})
        self.assertEqual(caught.exception.code, "CONTEXT_CAPACITY_EXCEEDED")
        provider.propose.assert_not_called()
        self.assertEqual(harness.budget(task).snapshot()["calls_used"], 0)
        self.assertEqual(self.records(harness, task.id)[0]["status"], "PRESSURE")
        harness.store.verify_chain(task.id)

    def test_work_observe_keeps_existing_dispatch(self):
        harness, provider, task = self.make_work()
        provider.propose = Mock(side_effect=AgentError("TEST_STOP", "offline fixture"))
        with patch.dict(os.environ, {**ENV, "FCODE_R2_CONTEXT_MODE": "observe"}):
            harness.propose(task, {"round": 1, "state": {}, "prompt_profile": "general"})
        self.assertEqual(provider.propose.call_count, 1)
        self.assertEqual(harness.budget(task).snapshot()["calls_used"], 1)
        self.assertEqual(self.records(harness, task.id)[0]["status"], "PRESSURE")

    def test_work_enforce_reports_unsupported_without_dispatch(self):
        harness, provider, task = self.make_work()
        provider.context_capacity_request = None
        with patch.dict(os.environ, ENV):
            with self.assertRaises(AgentError) as caught:
                harness.propose(task, {"round": 1, "state": {}, "prompt_profile": "general"})
        self.assertEqual(caught.exception.code, "CONTEXT_ADAPTER_UNSUPPORTED")
        provider.propose.assert_not_called()
        self.assertEqual(harness.budget(task).snapshot()["calls_used"], 0)
        self.assertEqual(self.records(harness, task.id)[0]["status"], "UNSUPPORTED")

    def test_frozen_finance_is_excluded_even_with_enforce(self):
        harness, provider, task = self.make_work()
        provider.context_capacity_request = Mock(side_effect=AssertionError("frozen adapter invoked"))
        provider.propose = Mock(side_effect=AgentError("TEST_STOP", "offline fixture"))
        with patch.dict(os.environ, ENV):
            harness.propose(task, {"round": 1, "state": {}, "prompt_profile": "finance"})
        provider.context_capacity_request.assert_not_called()
        provider.propose.assert_called_once()
        self.assertFalse(self.records(harness, task.id))

    def test_work_adapter_native_schema_and_retry_output(self):
        _, provider, _ = self.make_work()
        provider.set_native_tools([{"type": "function", "function": {"name": "sample"}}])
        context = {"round": 1, "prompt_profile": "general-fast-native",
                   "retry_feedback": {"code": "BUDGET_EXHAUSTED_REASONING"}}
        messages, tools, completion = provider.context_capacity_request(context)
        self.assertEqual(tuple(m["content"] for m in messages), render_prompt(context))
        self.assertEqual(tools, provider.native_tool_schemas)
        self.assertGreater(completion, provider.max_completion_tokens)
        self.assertEqual(provider.context_capacity_request({"prompt_profile": "general"})[1], [])


if __name__ == "__main__":
    unittest.main()
