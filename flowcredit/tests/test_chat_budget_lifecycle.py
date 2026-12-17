"""REFORM-01B-3: one budget lifecycle for Chat.

Chat used to recompute its caps from ``FCODE_CHAT_MAX_*`` on every call, so a
historical thread's ceiling moved whenever the environment did, and there was
no operator extension at all. This suite pins the converged lifecycle:

* a new thread freezes ``binding.budget_base`` at creation (env only decides
  the starting caps of a *new* scope);
* a thread created before this change is migrated once, in the chain, with an
  honest ``legacy-migration`` label — the original caps are never fabricated;
* extensions reuse ``plan_adjustment`` / ``replay_limits`` / ``request_id``
  idempotency, are operator-only, and survive restart;
* exhaustion stops before dispatch, keeps the thread and its ledger, and a
  granted extension lets the next turn run — without replaying unknown tool
  calls;
* UNKNOWN occupation is invariant across extension and restart, and is
  reported as a floor, never as confirmed spend.
"""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.chat import CHAT_BUDGET_BASELINE, ChatService  # noqa: E402
from flowagent.chat_config import ChatProviderConfig  # noqa: E402
from flowagent.core.contracts import AgentError, Task  # noqa: E402
from flowagent.runtime.budget import (  # noqa: E402
    USAGE_PRESENT,
    Budget,
    BudgetLimits,
    UsageFacts,
)


def _config() -> ChatProviderConfig:
    return ChatProviderConfig(
        key="fake", label="fake", model="m", base_url="", api_key="k",
        input_price_microusd_per_mtok=1000,
        output_price_microusd_per_mtok=2000,
        min_interval_seconds=0.0, max_completion_tokens=8,
        supports_tools=False, price_as_of="2026-12-06", price_source="test",
    )


class _CountingProvider:
    """Deterministic offline provider; reports no usage (the worst case)."""

    def __init__(self) -> None:
        self.calls = 0
        self.messages: list[list[dict]] = []

    def stream(self, messages, tools=None):  # noqa: ANN001, ANN201
        self.calls += 1
        self.messages.append(list(messages))
        yield {"delta": "ok"}


class _Base(unittest.TestCase):
    limits = BudgetLimits(6, 10, 300_000, 200_000)

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.db = self.root / "chat.sqlite"
        self.service = self._service()
        self.provider = _CountingProvider()

    def _service(self) -> ChatService:
        service = ChatService(self.db, None, workspace_root=self.root)
        self.addCleanup(service.close)
        return service

    def _bind(self, service: ChatService | None = None) -> _CountingProvider:
        target = service or self.service
        config = _config()

        def provider_for(_model):
            return config, self.provider

        target._provider = provider_for  # type: ignore[method-assign]
        return target

    def _send(self, text: str, *, thread_id: str | None = None,
              service: ChatService | None = None) -> list[dict]:
        target = service or self.service
        self._bind(target)
        return list(target.send(thread_id=thread_id, text=text, model="fake"))

    def _new_thread(self, title: str = "t") -> str:
        with mock.patch.object(ChatService, "limits", lambda _self: self.limits):
            thread = self.service._create_thread(title)
        return thread.id

    def _legacy_thread(self) -> str:
        task = Task(
            id="chat-legacy-000000000000-aa",
            principal="console-operator",
            objective="legacy",
            binding={"kind": "chat"},
            allowed_tools=[],
            model_grant={},
        )
        self.service.store.create(task)
        return task.id

    def _budget(self, thread_id: str, service: ChatService | None = None) -> Budget:
        target = service or self.service
        return Budget(target.store, f"chat:{thread_id}",
                      target.effective_limits(thread_id))

    @staticmethod
    def _baseline_events(service: ChatService, thread_id: str) -> list[dict]:
        return [event for event in service.store.events(thread_id)
                if event.get("type") == CHAT_BUDGET_BASELINE]


class BaselineTests(_Base):
    def test_01_new_thread_freezes_the_creation_limits(self) -> None:
        thread_id = self._new_thread()
        task = self.service.store.load(thread_id)
        self.assertEqual(task.binding["budget_base"], self.limits.to_dict())
        self.assertEqual(self.service.effective_limits(thread_id), self.limits)

    def test_02_environment_does_not_move_an_existing_thread(self) -> None:
        with mock.patch.dict(os.environ, {"FCODE_CHAT_MAX_CALLS": "7"}, clear=False):
            thread_id = self.service._create_thread("env").id
        with mock.patch.dict(os.environ, {"FCODE_CHAT_MAX_CALLS": "99"}, clear=False):
            self.assertEqual(self.service.effective_limits(thread_id).max_calls, 7)
            newer = self.service._create_thread("newer").id
            self.assertEqual(self.service.effective_limits(newer).max_calls, 99)

    def test_03_restart_restores_caps_and_counters(self) -> None:
        thread_id = self._new_thread()
        self._send("hi", thread_id=thread_id)
        used = self.service.get_thread(thread_id)["budget"]["tokens_used"]
        self.assertGreater(used, 0)
        self.service.close()
        reopened = self._service()
        self.assertEqual(reopened.effective_limits(thread_id), self.limits)
        report = reopened.get_thread(thread_id)
        self.assertEqual(report["budget_lifecycle"]["baseline_source"], "binding")
        self.assertEqual(report["budget"]["tokens_used"], used)
        self.assertEqual(report["budget"]["calls_used"], 1)

    def test_04_concurrent_first_use_writes_exactly_one_baseline(self) -> None:
        thread_id = self._legacy_thread()
        first = self._service()
        second = self._service()
        barrier = threading.Barrier(2)
        results: list[BudgetLimits] = []
        errors: list[BaseException] = []

        def worker(service: ChatService) -> None:
            try:
                barrier.wait(timeout=5)
                results.append(service.effective_limits(thread_id))
            except BaseException as error:  # noqa: BLE001 — surfaced below
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(service,))
                   for service in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])
        events = self._baseline_events(self.service, thread_id)
        self.assertEqual(len(events), 1, "迁移基线只能写入一次")

    def test_05_legacy_thread_is_migrated_honestly(self) -> None:
        thread_id = self._legacy_thread()
        with mock.patch.object(ChatService, "limits", lambda _self: self.limits):
            limits = self.service.effective_limits(thread_id)
        self.assertEqual(limits, self.limits)
        events = self._baseline_events(self.service, thread_id)
        self.assertEqual(len(events), 1)
        detail = events[0]["payload"]["detail"]
        self.assertEqual(detail["source"], "legacy-migration")
        self.assertIn("original limits unknown", detail["note"])
        self.assertEqual(detail["limits"], self.limits.to_dict())
        # Idempotent: a second resolution does not append another record.
        self.service.effective_limits(thread_id)
        self.assertEqual(len(self._baseline_events(self.service, thread_id)), 1)

    def test_06_read_path_does_not_fabricate_a_baseline(self) -> None:
        thread_id = self._legacy_thread()
        report = self.service.get_thread(thread_id)
        self.assertEqual(
            report["budget_lifecycle"]["baseline_source"], "legacy-unfrozen")
        self.assertEqual(self._baseline_events(self.service, thread_id), [])
        # The first write path is what freezes it.
        with mock.patch.object(ChatService, "limits", lambda _self: self.limits):
            self._send("hi", thread_id=thread_id)
        self.assertEqual(len(self._baseline_events(self.service, thread_id)), 1)
        after = self.service.get_thread(thread_id)
        self.assertEqual(
            after["budget_lifecycle"]["baseline_source"], "legacy-migration")

    def test_07_invalid_binding_base_is_refused(self) -> None:
        task = Task(
            id="chat-badbase-000000000000-bb",
            principal="console-operator",
            objective="bad",
            binding={"kind": "chat", "budget_base": {"max_calls": "many"}},
            allowed_tools=[], model_grant={},
        )
        self.service.store.create(task)
        with self.assertRaises(AgentError) as raised:
            self.service.effective_limits(task.id)
        self.assertEqual(raised.exception.code, "CHAT_BUDGET_BASE_INVALID")
        # A turn fails closed on the same corruption: an error on the chain,
        # never a provider call.
        self.provider.calls = 0
        events = self._send("hi", thread_id=task.id)
        errors = [event for event in events if event.get("type") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "CHAT_BUDGET_BASE_INVALID")
        self.assertEqual(self.provider.calls, 0)
        self.assertEqual(self.service.store.events(task.id)[-1]["type"], "chat_error")


class ExtensionTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.thread_id = self._new_thread()

    def _extend(self, *, total=None, delta=None, reason="need more",
                request_id="req-1", service=None):
        return (service or self.service).adjust_budget(
            self.thread_id, reason=reason, request_id=request_id,
            total=total, delta=delta, operator="console-operator",
            auth="open-loopback",
        )

    def test_08_single_grant_is_capped_to_half_the_base(self) -> None:
        # base calls = 6 → at most +3 in one grant, even when 10 were asked.
        before = self.service.get_thread(self.thread_id)["budget"]
        record = self._extend(total={"calls": 16})
        self.assertEqual(record["granted"]["calls"], 3)
        self.assertTrue(record["capped"]["calls"])
        self.assertEqual(record["after"]["max_calls"], 9)
        self.assertEqual(self.service.effective_limits(self.thread_id).max_calls, 9)
        self.assertEqual(record["reason"], "need more")
        self.assertEqual(record["request_id"], "req-1")
        after = self.service.get_thread(self.thread_id)["budget"]
        self.assertEqual(after["calls_used"], before["calls_used"])
        self.assertEqual(after["tokens_used"], before["tokens_used"],
                         "扩额是上限调整，本身不消耗预算")

    def test_09_cumulative_grants_stop_at_twice_the_base(self) -> None:
        self._extend(total={"calls": 16}, request_id="req-1")
        second = self._extend(total={"calls": 16}, request_id="req-2")
        self.assertEqual(second["after"]["max_calls"], 12)  # 2 x 6
        with self.assertRaises(AgentError) as raised:
            self._extend(total={"calls": 16}, request_id="req-3")
        self.assertEqual(raised.exception.code, "CHAT_BUDGET_CAP_REACHED")
        self.assertEqual(self.service.effective_limits(self.thread_id).max_calls, 12)

    def test_10_same_request_id_is_idempotent(self) -> None:
        first = self._extend(total={"calls": 7})
        events = len(self.service.store.events(self.thread_id))
        replay = self._extend(total={"calls": 7})
        self.assertTrue(replay["duplicate"])
        self.assertEqual(replay["after"], first["after"])
        self.assertEqual(len(self.service.store.events(self.thread_id)), events)
        self.assertEqual(self.service.effective_limits(self.thread_id).max_calls, 7)

    def test_11_same_request_id_with_other_limits_conflicts(self) -> None:
        self._extend(total={"calls": 7})
        with self.assertRaises(AgentError) as raised:
            self._extend(total={"calls": 8})
        self.assertEqual(raised.exception.code, "CHAT_BUDGET_CONFLICT")
        self.assertEqual(self.service.effective_limits(self.thread_id).max_calls, 7)

    def test_12_extension_requires_a_reason(self) -> None:
        with self.assertRaises(AgentError) as raised:
            self._extend(total={"calls": 7}, reason="   ")
        self.assertEqual(raised.exception.code, "CHAT_BUDGET_REASON_REQUIRED")
        self.assertEqual(self.service.effective_limits(self.thread_id), self.limits)

    def test_13_extension_refuses_limits_below_current_usage(self) -> None:
        with mock.patch.object(
            ChatService, "limits",
            lambda _self: BudgetLimits(6, 10, 300_000, 1_000),
        ):
            thread_id = self.service._create_thread("tight tokens").id
        budget = self._budget(thread_id)
        budget.charge_call(tokens=900, cost_microusd=0, model_call_id="mc-1")
        budget.settle_usage(
            UsageFacts(USAGE_PRESENT, tokens=1500, cost_microusd=0, source="test"),
            reserved_tokens=900, reserved_cost_microusd=0, model_call_id="mc-1",
        )
        with self.assertRaises(AgentError) as raised:
            self.service.adjust_budget(
                thread_id, reason="r", request_id="below",
                total={"tokens": 1100}, operator="console-operator",
            )
        self.assertEqual(raised.exception.code, "CHAT_BUDGET_BELOW_USAGE")

    def test_14_extension_survives_restart_and_replays(self) -> None:
        self._extend(total={"calls": 9})
        self.service.close()
        reopened = self._service()
        self.assertEqual(reopened.effective_limits(self.thread_id).max_calls, 9)
        report = reopened.get_thread(self.thread_id)
        self.assertEqual(report["budget_lifecycle"]["baseline_source"], "binding")
        self.assertEqual(report["budget_lifecycle"]["limits"]["max_calls"], 9)
        self.assertEqual(report["budget_lifecycle"]["chain_diagnostics"], [])

    def test_21_concurrent_extensions_respect_the_cumulative_cap(self) -> None:
        first = self._service()
        second = self._service()
        barrier = threading.Barrier(2)
        records: list[dict] = []
        errors: list[BaseException] = []

        def worker(service: ChatService, request_id: str) -> None:
            try:
                barrier.wait(timeout=5)
                records.append(service.adjust_budget(
                    self.thread_id, reason="race", request_id=request_id,
                    total={"calls": 16}, operator="console-operator",
                ))
            except BaseException as error:  # noqa: BLE001 — surfaced below
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(first, "race-1")),
                   threading.Thread(target=worker, args=(second, "race-2"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(records), 2)
        final = self.service.effective_limits(self.thread_id).max_calls
        self.assertEqual(final, 12, "并发扩额也不得越过 2x base")
        events = [event for event in self.service.store.events(self.thread_id)
                  if event.get("type") == "budget_adjusted"]
        self.assertEqual(len(events), 2)

    def test_15_http_route_uses_server_identity(self) -> None:
        from console_post import dispatch_post

        class _Handler:
            token = ""

            def __init__(self, body):
                self.manager = type("M", (), {"chat": self_service})()
                self.body = body
                self.response = None

            def _read_body(self):
                return self.body

            def _json(self, payload, status=200):
                self.response = (payload, status)
                return payload

            def _operator_principal(self):
                return {"operator": "console-operator", "auth": "open-loopback"}

        self_service = self.service
        handler = _Handler({
            "reason": "operator granted",
            "requestId": "http-1",
            "maxCalls": 9,
            "operator": "somebody-else",  # ignored: identity is the server's
        })
        dispatch_post(handler, f"/api/chat/threads/{self.thread_id}/budget")
        payload, status = handler.response
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["after"]["max_calls"], 9)
        event = [item for item in self.service.store.events(self.thread_id)
                 if item.get("type") == "budget_adjusted"][-1]
        detail = event["payload"]["detail"]
        self.assertEqual(detail["by"], "console-operator")
        self.assertEqual(detail["auth"], "open-loopback")
        self.assertEqual(detail["decision_source"], "operator")

        missing = _Handler({"maxCalls": 10})
        dispatch_post(missing, f"/api/chat/threads/{self.thread_id}/budget")
        payload, status = missing.response
        self.assertEqual(status, 400)
        self.assertEqual(payload["code"], "CHAT_BUDGET_REASON_REQUIRED")


class ContinuationTests(_Base):
    limits = BudgetLimits(2, 10, 300_000, 200_000)

    def test_16_exhaustion_stops_before_dispatch_and_keeps_state(self) -> None:
        thread_id = self._new_thread()
        self._send("one", thread_id=thread_id)
        self._send("two", thread_id=thread_id)
        self.assertEqual(self.provider.calls, 2)
        events = self._send("three", thread_id=thread_id)
        errors = [event for event in events if event.get("type") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["code"], "BUDGET_EXCEEDED")
        self.assertEqual(self.provider.calls, 2, "拒绝必须发生在 provider 之前")
        thread = self.service.get_thread(thread_id)
        self.assertEqual(thread["budget"]["calls_used"], 2)
        messages = thread["messages"]
        self.assertEqual(messages[-1]["role"], "assistant")
        self.assertEqual(messages[-1]["status"], "error")
        self.assertEqual(messages[-1]["error"]["code"], "BUDGET_EXCEEDED")
        self.assertEqual(messages[-2]["role"], "user", "被拒的回合保留用户消息")
        self.assertEqual(self.service.store.events(thread_id)[-1]["type"], "chat_error")

    def test_17_exhaustion_extension_restart_continue_end_to_end(self) -> None:
        thread_id = self._new_thread()
        self._send("one", thread_id=thread_id)
        self._send("two", thread_id=thread_id)
        refused = self._send("three", thread_id=thread_id)
        self.assertEqual(
            [event["code"] for event in refused if event.get("type") == "error"],
            ["BUDGET_EXCEEDED"],
        )
        record = self.service.adjust_budget(
            thread_id, reason="operator unblocks the thread", request_id="grant-1",
            total={"calls": 4}, operator="console-operator", auth="token",
        )
        self.assertEqual(record["after"]["max_calls"], 3)  # half of base 2, then cap
        self.service.close()
        reopened = self._service()
        self.assertEqual(reopened.effective_limits(thread_id).max_calls, 3)
        events = self._send("four", thread_id=thread_id, service=reopened)
        self.assertEqual([event["type"] for event in events][-1], "done")
        self.assertEqual(self.provider.calls, 3)
        thread = reopened.get_thread(thread_id)
        self.assertEqual(thread["budget"]["calls_used"], 3)
        self.assertEqual(thread["id"], thread_id, "继续的是同一个线程，不是新线程")

    def test_18_unknown_occupation_survives_extension_and_restart(self) -> None:
        thread_id = self._new_thread()
        budget = self._budget(thread_id)
        budget.charge_call(tokens=1000, cost_microusd=500, model_call_id="mc-u")
        budget.record_provider_request(
            request_id="pr-u", model_call_id="mc-u", phase="started",
            attempt=1, provider="p", model="m",
        )
        before = self.service.budget_report(thread_id)
        self.assertEqual(len(before["unknown_occupation"]["requests"]), 1)
        item = before["unknown_occupation"]["requests"][0]
        self.assertEqual(item["status"], "unknown")
        self.assertEqual(item["covered_by"], "charge_call")
        self.assertEqual(item["reserved"], {"tokens": 1000, "cost_microusd": 500})
        self.assertTrue(before["unknown_occupation"]["complete"])
        used_before = before["budget"]["tokens_used"]
        self.service.adjust_budget(
            thread_id, reason="more room", request_id="g-u",
            total={"calls": 8}, operator="console-operator",
        )
        after = self.service.budget_report(thread_id)
        self.assertEqual(after["budget"]["tokens_used"], used_before)
        self.assertEqual(after["unknown_occupation"], before["unknown_occupation"])
        self.service.close()
        reopened = self._service()
        restarted = reopened.budget_report(thread_id)
        self.assertEqual(restarted["unknown_occupation"],
                         before["unknown_occupation"])
        self.assertEqual(restarted["budget"]["tokens_used"], used_before)

    def test_22_one_charge_is_never_counted_for_two_open_attempts(self) -> None:
        thread_id = self._new_thread()
        budget = self._budget(thread_id)
        budget.charge_call(tokens=1000, cost_microusd=500, model_call_id="mc-two")
        # Historical shape: two attempts of one logical call, only one charge.
        budget.record_provider_request(
            request_id="pr-a", model_call_id="mc-two", phase="started", attempt=1,
        )
        budget.record_provider_request(
            request_id="pr-b", model_call_id="mc-two", phase="started", attempt=2,
        )
        report = self.service.budget_report(thread_id)["unknown_occupation"]
        by_id = {item["request_id"]: item for item in report["requests"]}
        self.assertEqual(by_id["pr-a"]["covered_by"], "charge_call")
        self.assertEqual(by_id["pr-b"]["covered_by"], "unknown")
        self.assertIsNone(by_id["pr-b"]["reserved"])
        self.assertFalse(report["complete"])
        self.assertEqual(report["known_floor_tokens"], 1000,
                         "一份 charge 只能覆盖一次尝试，不能重复计入")

    def test_19_unknown_tool_call_is_never_replayed_after_extension(self) -> None:
        thread_id = self._new_thread()
        self._send("hello", thread_id=thread_id)
        task = self.service.store.load(thread_id)
        task = self.service._append(task, "chat_tool_started", {
            "call_id": "call-x", "name": "read_file", "round": 2,
            "args": {"path": "a.txt"},
            "assistant_id": "a-x",
        })
        self.assertEqual(
            [call["call_id"] for call in self.service.open_tool_calls(thread_id)],
            ["call-x"],
        )
        self.service.adjust_budget(
            thread_id, reason="budget for the next turn", request_id="g-x",
            total={"calls": 8}, operator="console-operator",
        )
        self._send("next", thread_id=thread_id)
        results = [event for event in self.service.store.events(thread_id)
                   if event.get("type") == "chat_tool_result"
                   and (event.get("payload") or {}).get("detail", {}).get("call_id")
                   == "call-x"]
        self.assertEqual(results, [], "未知结果的工具调用不得被自动重放")
        self.assertEqual(
            [call["call_id"] for call in self.service.open_tool_calls(thread_id)],
            ["call-x"], "它仍然是一个待操作员对账的未决调用",
        )


class GovChatSharesLifecycleTests(_Base):
    """GovChat subclasses ChatService: one lifecycle, no second manager."""

    def test_20_gov_chat_inherits_baseline_and_extension(self) -> None:
        from gov_chat import GovChatService

        service = GovChatService(
            self.root / "gov.sqlite", None, None, policy_root=self.root,
        )
        self.addCleanup(service.close)
        with mock.patch.object(ChatService, "limits", lambda _self: self.limits):
            thread = service._create_thread("gov")
        self.assertEqual(service.effective_limits(thread.id), self.limits)
        service.adjust_budget(
            thread.id, reason="gov extension", request_id="gov-1",
            total={"calls": 7}, operator="console-operator",
        )
        self.assertEqual(service.effective_limits(thread.id).max_calls, 7)
        self.assertIsInstance(service, ChatService)

        # The gov route must use handler.gov_chat, never the main chat service.
        from console_post import dispatch_post

        class _Handler:
            token = ""

            def __init__(self, chat):
                self.gov_chat = chat
                self.response = None

            def _read_body(self):
                return {"reason": "route", "requestId": "gov-2", "maxCalls": 8}

            def _json(self, payload, status=200):
                self.response = (payload, status)
                return payload

            def _operator_principal(self):
                return {"operator": "console-operator", "auth": "token"}

        handler = _Handler(service)
        dispatch_post(handler, f"/api/gov/chat/threads/{thread.id}/budget")
        payload, status = handler.response
        self.assertEqual(status, 200, payload)
        self.assertEqual(service.effective_limits(thread.id).max_calls, 8)


if __name__ == "__main__":
    unittest.main()
