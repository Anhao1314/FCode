"""System One decision layer: typed answers, integer-only chain data, shadow safety."""

from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.decisions.contracts import CONTRACTS, contract_request, get_contract  # noqa: E402
from flowagent.decisions.service import (  # noqa: E402
    DecisionError,
    DecisionService,
    SystemOneHttpProvider,
    decision_service_from_env,
    normalize_answers,
)
from gov_chat import GovChatService  # noqa: E402


def _has_float(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(_has_float(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_float(item) for item in value)
    return False


class FakeProvider:
    name = "fake"
    model = "fake-decision-1"

    def __init__(self, payload=None, error=None, raw_sha="a" * 64):
        self.payload = payload
        self.error = error
        self.raw_sha = raw_sha
        self.requests: list[dict] = []

    def decide(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return {"payload": self.payload, "raw_response_sha256": self.raw_sha, "latency_ms": 7}


def _intent_payload(choice="audit", confidence=0.91):
    probs = {key: 0.01 for key in ("audit", "verify", "analyze", "chat")}
    probs[choice] = confidence
    total = sum(probs.values())
    probs = {key: value / total for key, value in probs.items()}
    return {
        "answers": {
            "intent": {
                "choice": choice,
                "probabilities": probs,
                "answer_confidence": confidence,
                "confidence": 0.42,
            }
        }
    }


class ContractTests(unittest.TestCase):
    def test_contracts_are_flat_and_typed(self) -> None:
        self.assertEqual(set(CONTRACTS), {"gov_intent", "action_target_match"})
        self.assertEqual(CONTRACTS["gov_intent"]["questions"]["intent"]["type"], "choice")
        self.assertEqual(
            list(CONTRACTS["gov_intent"]["questions"]["intent"]["criteria"]),
            ["audit", "verify", "analyze", "chat"],
        )
        request = contract_request("gov_intent", {"user_message": "帮我审计 x"}, model="m")
        self.assertEqual(request["model"], "m")
        self.assertEqual(request["state"], {"user_message": "帮我审计 x"})
        self.assertNotIn("maximum", json.dumps(request))
        # Defensive copies keep callers from mutating the registry.
        clone = get_contract("gov_intent")
        clone["questions"].clear()
        self.assertIn("intent", CONTRACTS["gov_intent"]["questions"])
        with self.assertRaises(KeyError):
            get_contract("unknown")


class NormalizationAndServiceTests(unittest.TestCase):
    def test_answers_become_integer_only_and_keep_confidence_source(self) -> None:
        normalized = normalize_answers("gov_intent", _intent_payload("audit", 0.91))
        intent = normalized["intent"]
        self.assertEqual(intent["choice"], "audit")
        self.assertEqual(intent["confidence_bp"], 9100)
        self.assertEqual(intent["confidence_source"], "answer_confidence")
        self.assertFalse(_has_float(normalized))
        self.assertLessEqual(abs(sum(intent["probabilities_bp"].values()) - 10000), 4)

    def test_service_returns_typed_shadow_result_and_caches_without_floats(self) -> None:
        provider = FakeProvider(_intent_payload("verify", 0.88))
        service = DecisionService(provider, mode="shadow")
        state = {"user_message": "帮我复核最近一次审计"}
        result = service.decide("gov_intent", state)
        self.assertEqual(result["selected"], "verify")
        self.assertEqual(result["confidence_bp"], 8800)
        self.assertEqual(result["threshold_bp"], 7000)
        self.assertFalse(result["below_threshold"])
        self.assertEqual(result["provider"], "fake")
        self.assertEqual(result["mode"], "shadow")
        self.assertFalse(result["applied"])
        self.assertEqual(len(result["state_sha256"]), 64)
        self.assertEqual(len(result["questions_sha256"]), 64)
        self.assertFalse(_has_float(result))
        cached = service.decide("gov_intent", state)
        self.assertTrue(cached["cached"])
        self.assertEqual(cached["latency_ms"], 0)
        self.assertNotEqual(cached["decision_id"], result["decision_id"])
        self.assertEqual(len(provider.requests), 1)
        self.assertNotIn("user_message", json.dumps(result, ensure_ascii=False))

    def test_off_mode_does_not_call_provider(self) -> None:
        provider = FakeProvider(_intent_payload())
        self.assertIsNone(DecisionService(provider, mode="off").decide("gov_intent", {"user_message": "x"}))
        self.assertEqual(provider.requests, [])

    def test_bad_provider_payload_is_a_confirmed_failure(self) -> None:
        service = DecisionService(FakeProvider({"answers": {}}), mode="shadow")
        with self.assertRaises(DecisionError) as ctx:
            service.decide("gov_intent", {"user_message": "x"})
        self.assertEqual(ctx.exception.code, "DECISION_BAD_RESPONSE")

    def test_action_target_match_noul_uses_integer_basis_points(self) -> None:
        provider = FakeProvider({"answers": {
            "target_matches_user": {"noul": 0.02},
            "action_matches_intent": {"noul": 0.97},
            "needs_human_review": {"noul": 0.01},
        }})
        result = DecisionService(provider, mode="shadow").decide(
            "action_target_match", {"user_message": "audit a.com", "target": "b.com", "action": "audit"},
        )
        self.assertEqual(result["answers"]["target_matches_user"]["noul_bp"], 200)
        self.assertEqual(result["selected"], "false")
        self.assertFalse(_has_float(result))


class EnvTests(unittest.TestCase):
    def test_off_by_default_and_remote_requires_explicit_opt_in(self) -> None:
        self.assertIsNone(decision_service_from_env({"FCODE_DECISION_MODE": "off"}))
        local = decision_service_from_env({
            "FCODE_DECISION_MODE": "shadow",
            "FCODE_DECISION_PROVIDER": "laya",
            "FCODE_DECISION_ENDPOINT": "http://127.0.0.1:11436/v1/systemone",
        })
        assert local is not None
        self.assertEqual(local.provider_name, "laya")
        self.assertEqual(local.provider.model, "laya-en")
        with self.assertRaises(DecisionError) as ctx:
            decision_service_from_env({
                "FCODE_DECISION_MODE": "shadow",
                "FCODE_DECISION_PROVIDER": "jev",
                "FCODE_DECISION_ENDPOINT": "https://api.typesafe.ai/v1/systemone",
            })
        self.assertEqual(ctx.exception.code, "DECISION_REMOTE_DISABLED")
        remote = decision_service_from_env({
            "FCODE_DECISION_MODE": "shadow",
            "FCODE_DECISION_PROVIDER": "jev",
            "FCODE_DECISION_ENDPOINT": "https://api.typesafe.ai/v1/systemone",
            "FCODE_DECISION_ALLOW_REMOTE": "1",
            "FCODE_DECISION_API_KEY": "test-key",
        })
        assert remote is not None
        self.assertEqual(remote.provider_name, "jev")


class _DecisionHandler(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def do_POST(self):  # noqa: N802
        size = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(size).decode("utf-8")
        type(self).seen.append({
            "path": self.path,
            "auth": self.headers.get("authorization"),
            "body": json.loads(body),
        })
        payload = json.dumps(_intent_payload("analyze", 0.81)).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # noqa: ANN002
        pass


class HttpProviderTests(unittest.TestCase):
    def test_http_provider_posts_systemone_request_and_reads_answers(self) -> None:
        _DecisionHandler.seen = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _DecisionHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_address[1]}/v1/systemone"
            provider = SystemOneHttpProvider(endpoint, "laya-test", api_key="secret", name="laya")
            service = DecisionService(provider, mode="shadow")
            result = service.decide("gov_intent", {"user_message": "分析一下最新审计"})
            self.assertEqual(result["selected"], "analyze")
            self.assertEqual(result["confidence_bp"], 8100)
            self.assertEqual(_DecisionHandler.seen[0]["path"], "/v1/systemone")
            self.assertEqual(_DecisionHandler.seen[0]["auth"], "Bearer secret")
            self.assertEqual(_DecisionHandler.seen[0]["body"]["model"], "laya-test")
            self.assertIn("intent", _DecisionHandler.seen[0]["body"]["questions"])
        finally:
            server.shutdown()
            server.server_close()

    def test_unreachable_provider_is_confirmed_unavailable(self) -> None:
        # Port 1 is closed; connection refused is confirmed, not an unknown dispatch.
        provider = SystemOneHttpProvider("http://127.0.0.1:1/v1/systemone", "none", timeout=1)
        with self.assertRaises(DecisionError) as ctx:
            provider.decide({"state": {"x": 1}, "questions": {}})
        self.assertIn(ctx.exception.code, ("DECISION_UNAVAILABLE", "DECISION_TRANSPORT"))


class GovernanceAdvisoryTests(unittest.TestCase):
    def test_advisory_high_confidence_injects_prompt_hint_and_low_confidence_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            high = DecisionService(
                FakeProvider(_intent_payload("audit", 0.93)), mode="advisory",
            )
            service = GovChatService(
                pathlib.Path(tmp) / "high.sqlite", None, None, decision_service=high,
            )
            thread = service._create_thread("high")
            user = {"id": "u1", "role": "user", "text": "帮我审计 https://a.test"}
            thread = service._append(thread, "chat_user", user)
            thread = service._record_decision(thread, user)
            messages = service._prompt_messages(thread.id)
            chain = service.store.events(thread.id)
            service.store.verify_chain(thread.id)
            system = messages[0]["content"]
            self.assertIn("System One 意图建议", system)
            self.assertIn("audit", system)
            self.assertEqual(service._last_context["decision_hint"]["selected"], "audit")
            event = next(item for item in chain if item["type"] == "decision_result")
            detail = event["payload"]["detail"]
            self.assertEqual(detail["mode"], "advisory")
            self.assertTrue(detail["applied"])
            self.assertFalse(_has_float(detail))

            low = DecisionService(
                FakeProvider(_intent_payload("audit", 0.35)), mode="advisory",
            )
            service_low = GovChatService(
                pathlib.Path(tmp) / "low.sqlite", None, None, decision_service=low,
            )
            thread_low = service_low._create_thread("low")
            thread_low = service_low._append(thread_low, "chat_user", user)
            thread_low = service_low._record_decision(thread_low, user)
            system_low = service_low._prompt_messages(thread_low.id)[0]["content"]
            chain_low = service_low.store.events(thread_low.id)
            event_low = next(item for item in chain_low if item["type"] == "decision_result")
            self.assertNotIn("System One 意图建议", system_low)
            self.assertEqual(event_low["payload"]["detail"]["mode"], "advisory")
            self.assertFalse(event_low["payload"]["detail"]["applied"])
            self.assertTrue(event_low["payload"]["detail"]["below_threshold"])


class GovernanceShadowTests(unittest.TestCase):
    def test_shadow_decision_is_recorded_without_changing_chat_answer(self) -> None:
        provider = FakeProvider(_intent_payload("audit", 0.93))
        decision = DecisionService(provider, mode="shadow")
        with tempfile.TemporaryDirectory() as tmp:
            service = GovChatService(
                pathlib.Path(tmp) / "gov.sqlite", None, None, decision_service=decision,
            )
            events = list(service.send(
                thread_id=None, text="帮我审计 https://example.org/demo", model="mock",
            ))
            thread_id = next(e["thread_id"] for e in events if e.get("type") == "start")
            chain = service.store.events(thread_id)
            service.store.verify_chain(thread_id)
            stored = service.get_thread(thread_id)
        kinds = [event["type"] for event in chain]
        self.assertIn("decision_result", kinds)
        self.assertIn("chat_assistant", kinds)
        decision_event = next(event for event in chain if event["type"] == "decision_result")
        payload = decision_event["payload"]
        detail = payload.get("detail") if isinstance(payload, dict) else None
        self.assertIsInstance(detail, dict)
        self.assertEqual(detail["selected"], "audit")
        self.assertEqual(detail["mode"], "shadow")
        self.assertFalse(detail["applied"])
        self.assertFalse(_has_float(detail))
        self.assertEqual(len(stored["messages"]), 2)
        self.assertEqual(stored["messages"][1]["status"], "ok")

    def test_shadow_failure_is_recorded_and_never_breaks_answer(self) -> None:
        provider = FakeProvider(error=DecisionError(
            "DECISION_UNAVAILABLE", "decision endpoint unavailable",
        ))
        decision = DecisionService(provider, mode="shadow")
        with tempfile.TemporaryDirectory() as tmp:
            service = GovChatService(
                pathlib.Path(tmp) / "gov.sqlite", None, None, decision_service=decision,
            )
            events = list(service.send(thread_id=None, text="帮我复核最近一次审计", model="mock"))
            thread_id = next(e["thread_id"] for e in events if e.get("type") == "start")
            chain = service.store.events(thread_id)
            service.store.verify_chain(thread_id)
            stored = service.get_thread(thread_id)
        kinds = [event["type"] for event in chain]
        self.assertIn("decision_error", kinds)
        self.assertIn("chat_assistant", kinds)
        self.assertEqual(stored["messages"][1]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
