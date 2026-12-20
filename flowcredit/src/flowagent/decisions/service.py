"""System One decision layer for FCode (advisory, typed, auditable).

The service is deliberately small and strict:

* providers return typed answers, never free-form text;
* probabilities and scores are normalised to integers (basis points / milli)
  before they can enter FCode's canonical JSON hash chain;
* ``shadow`` records decisions without changing any behaviour;
* remote endpoints require an explicit host opt-in; local Laya is the default.

This module never executes a tool, creates a run or changes a verdict.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import time
import urllib.error
import urllib.request
from copy import deepcopy
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from ..core.contracts import AgentError
from .contracts import CONTRACTS, DEFAULT_THRESHOLD_BP, contract_request, get_contract

__all__ = [
    "DecisionError",
    "DecisionProvider",
    "DecisionService",
    "SystemOneHttpProvider",
    "decision_service_from_env",
    "normalize_answers",
]


class DecisionError(AgentError):
    """A decision call failed; ``outcome`` distinguishes confirmed/unknown."""

    def __init__(self, code: str, message: str, *, outcome: str = "confirmed",
                 retryable: bool = False) -> None:
        super().__init__(code, message, retryable=retryable, details={"outcome": outcome})


class DecisionProvider(Protocol):
    name: str
    model: str

    def decide(self, request: dict[str, Any]) -> dict[str, Any]: ...


def _bp(value: Any) -> int:
    """Convert a probability/confidence in [0,1] to integer basis points."""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number:  # NaN
        return 0
    return max(0, min(10000, int(round(number * 10000))))


def _probability_map(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(key, str):
            out[key] = _bp(value)
    return out


def _state_sha256(state: Any) -> str:
    try:
        encoded = json.dumps(
            state, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str,
        )
    except (TypeError, ValueError):
        encoded = str(state)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _object_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def normalize_answers(contract_id: str, payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Normalise one System One response into integer-only typed answers.

    Raw float probabilities are never returned: they are converted to basis
    points so the event chain stays canonical and float-free. Missing or
    malformed required answers are a confirmed bad response, not a guess.
    """
    contract = get_contract(contract_id)
    answers = payload.get("answers") if isinstance(payload, dict) else None
    if not isinstance(answers, dict):
        raise DecisionError("DECISION_BAD_RESPONSE", "decision response has no answers object")
    out: dict[str, dict[str, Any]] = {}
    for name, question in contract["questions"].items():
        raw = answers.get(name)
        if not isinstance(raw, dict):
            raise DecisionError("DECISION_BAD_RESPONSE", f"decision response lacks answer {name!r}")
        qtype = str(question.get("type") or "")
        item: dict[str, Any] = {"type": qtype}
        if qtype == "noul":
            value = raw.get("noul")
            if value is None:
                value = raw.get("probability", raw.get("prob"))
            if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DecisionError("DECISION_BAD_RESPONSE", f"answer {name!r} has no numeric noul")
            item["noul_bp"] = _bp(value)
            confidence = raw.get("answer_confidence", raw.get("confidence"))
            if confidence is not None:
                item["confidence_bp"] = _bp(confidence)
        elif qtype == "choice":
            choice = raw.get("choice")
            if not isinstance(choice, str) or not choice:
                raise DecisionError("DECISION_BAD_RESPONSE", f"answer {name!r} has no choice")
            item["choice"] = choice[:160]
            item["probabilities_bp"] = _probability_map(raw.get("probabilities"))
            has_answer_confidence = raw.get("answer_confidence") is not None
            confidence = raw.get("answer_confidence", raw.get("confidence"))
            item["confidence_bp"] = _bp(confidence)
            item["confidence_source"] = "answer_confidence" if has_answer_confidence else "confidence"
        elif qtype == "score":
            score = raw.get("score")
            if isinstance(score, bool) or not isinstance(score, (int, float)):
                raise DecisionError("DECISION_BAD_RESPONSE", f"answer {name!r} has no numeric score")
            item["score_milli"] = int(round(float(score) * 1000))
            item["probabilities_bp"] = _probability_map(raw.get("probabilities"))
            has_answer_confidence = raw.get("answer_confidence") is not None
            confidence = raw.get("answer_confidence", raw.get("confidence"))
            item["confidence_bp"] = _bp(confidence)
            item["confidence_source"] = "answer_confidence" if has_answer_confidence else "confidence"
            legend = raw.get("legend")
            if isinstance(legend, list):
                item["legend"] = [str(entry)[:100] for entry in legend[:20]]
        elif qtype == "box":
            box = raw.get("box")
            if not isinstance(box, dict):
                raise DecisionError("DECISION_BAD_RESPONSE", f"answer {name!r} has no box")
            item["box_bp"] = {
                str(key): _bp(value) for key, value in box.items() if isinstance(key, str)
            }
            item["confidence_bp"] = _bp(raw.get("confidence"))
        else:
            raise DecisionError("DECISION_CONTRACT_INVALID", f"unsupported question type {qtype!r}")
        out[name] = item
    return out


def _choose_summary(contract: dict[str, Any], answers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Pick the first question as the contract's headline answer (int only)."""
    first = next(iter(contract["questions"]), "")
    answer = answers.get(first, {})
    confidence = answer.get("confidence_bp")
    if confidence is None and "noul_bp" in answer:
        # A noul has no separate confidence; its distance from 0.5 is the
        # decision's certainty signal. Keep it integer.
        confidence = min(10000, abs(int(answer["noul_bp"]) - 5000) * 2)
    selected = answer.get("choice")
    if selected is None and "noul_bp" in answer:
        selected = "true" if answer["noul_bp"] >= 5000 else "false"
    threshold = int(contract.get("threshold_bp", DEFAULT_THRESHOLD_BP) or DEFAULT_THRESHOLD_BP)
    return {
        "primary_question": first,
        "selected": selected,
        "confidence_bp": confidence,
        "threshold_bp": threshold,
        "below_threshold": bool(confidence is not None and confidence < threshold),
    }


class SystemOneHttpProvider:
    """POST a System One request to a Jev-compatible HTTP endpoint.

    Works with TypeSafe Jev, Ollaya, or our local Laya HTTP sidecar. The
    default caller is localhost; ``decision_service_from_env`` refuses a
    non-loopback endpoint unless the operator explicitly opts in.
    """

    def __init__(self, endpoint: str, model: str, *, api_key: str = "",
                 name: str = "systemone", timeout: float = 10.0) -> None:
        self.endpoint = str(endpoint or "").strip()
        self.model = str(model or "").strip()
        self.api_key = str(api_key or "").strip()
        self.name = str(name or "systemone")
        self.timeout = float(timeout)
        if not self.endpoint:
            raise DecisionError("DECISION_CONFIG_INVALID", "decision endpoint is empty")

    def decide(self, request: dict[str, Any]) -> dict[str, Any]:
        body = dict(request)
        if self.model and "model" not in body:
            body["model"] = self.model
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        http_request = urllib.request.Request(
            self.endpoint, data=encoded, headers=headers, method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(http_request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:500]
            raise DecisionError(
                "DECISION_HTTP_ERROR", f"decision endpoint HTTP {error.code}: {detail}",
            ) from None
        except (TimeoutError, socket.timeout) as error:
            raise DecisionError(
                "DECISION_TIMEOUT",
                f"decision endpoint did not answer within {self.timeout:.0f}s; outcome unknown",
                outcome="unknown",
            ) from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise DecisionError(
                    "DECISION_TIMEOUT",
                    f"decision endpoint did not answer within {self.timeout:.0f}s; outcome unknown",
                    outcome="unknown",
                ) from error
            raise DecisionError(
                "DECISION_UNAVAILABLE", f"decision endpoint unavailable: {error.reason}",
            ) from error
        except OSError as error:
            raise DecisionError(
                "DECISION_TRANSPORT", f"decision transport failed: {error}", outcome="unknown",
            ) from error
        latency_ms = int((time.monotonic() - started) * 1000)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise DecisionError(
                "DECISION_BAD_RESPONSE", f"decision endpoint returned non-JSON: {error}",
            ) from error
        if not isinstance(payload, dict):
            raise DecisionError("DECISION_BAD_RESPONSE", "decision endpoint returned a non-object")
        return {
            "payload": payload,
            "raw_response_sha256": hashlib.sha256(raw).hexdigest(),
            "latency_ms": latency_ms,
        }


class DecisionService:
    """Typed decision entry point with shadow/advisory modes and a small cache."""

    def __init__(self, provider: DecisionProvider, *, mode: str = "shadow",
                 cache_size: int = 128) -> None:
        if mode not in ("off", "shadow", "advisory"):
            raise DecisionError("DECISION_MODE_INVALID", f"unknown decision mode {mode!r}")
        self.provider = provider
        self.mode = mode
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_order: list[str] = []
        self._cache_size = max(0, int(cache_size))

    @property
    def provider_name(self) -> str:
        return str(getattr(self.provider, "name", "unknown"))

    def decide(self, contract_id: str, state: Any, *, mode: str | None = None) -> dict[str, Any] | None:
        effective = self.mode if mode is None else mode
        if effective not in ("off", "shadow", "advisory"):
            raise DecisionError("DECISION_MODE_INVALID", f"unknown decision mode {effective!r}")
        if effective == "off":
            return None
        contract = get_contract(contract_id)
        state_hash = _state_sha256(state)
        questions_hash = _object_sha256(contract["questions"])
        cache_key = f"{self.provider_name}:{getattr(self.provider, 'model', '')}:{contract_id}:{state_hash}"
        if self._cache_size and cache_key in self._cache:
            cached = deepcopy(self._cache[cache_key])
            cached["decision_id"] = f"dec-{secrets.token_hex(8)}"
            cached["mode"] = effective
            cached["cached"] = True
            cached["latency_ms"] = 0
            cached["applied"] = False
            return cached
        request = contract_request(contract_id, state, model=str(getattr(self.provider, "model", "")))
        start = time.monotonic()
        raw = self.provider.decide(request)
        if not isinstance(raw, dict):
            raise DecisionError("DECISION_BAD_RESPONSE", "provider returned a non-object response")
        payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else raw
        raw_sha = str(raw.get("raw_response_sha256") or _object_sha256(payload))
        latency = int(raw.get("latency_ms") or int((time.monotonic() - start) * 1000))
        answers = normalize_answers(contract_id, payload)
        summary = _choose_summary(contract, answers)
        result: dict[str, Any] = {
            "decision_id": f"dec-{secrets.token_hex(8)}",
            "contract": contract_id,
            "mode": effective,
            "provider": self.provider_name,
            "model": str(getattr(self.provider, "model", "")),
            "state_sha256": state_hash,
            "questions_sha256": questions_hash,
            "answers": answers,
            **summary,
            "latency_ms": latency,
            "cost_microusd": int(payload.get("cost_microusd") or 0),
            "raw_response_sha256": raw_sha,
            "cached": False,
            "applied": False,
        }
        if self._cache_size:
            self._cache[cache_key] = deepcopy(result)
            self._cache_order.append(cache_key)
            while len(self._cache_order) > self._cache_size:
                victim = self._cache_order.pop(0)
                self._cache.pop(victim, None)
        return result


def _is_loopback_endpoint(endpoint: str) -> bool:
    host = (urlsplit(endpoint).hostname or "").strip().lower()
    return host in ("localhost", "127.0.0.1", "::1")


def decision_service_from_env(env: dict[str, str] | None = None,
                              event_sink: Callable[[dict[str, Any]], None] | None = None) -> DecisionService | None:
    """Build a DecisionService from host environment; ``off`` means no layer."""
    values = os.environ if env is None else env
    mode = str(values.get("FCODE_DECISION_MODE", "off")).strip().lower() or "off"
    if mode == "off":
        return None
    if mode not in ("shadow", "advisory"):
        raise DecisionError("DECISION_MODE_INVALID", f"unknown FCODE_DECISION_MODE={mode!r}")
    provider_name = str(values.get("FCODE_DECISION_PROVIDER", "laya")).strip().lower() or "laya"
    timeout_raw = str(values.get("FCODE_DECISION_TIMEOUT", "10")).strip() or "10"
    try:
        timeout = float(timeout_raw)
    except ValueError as error:
        raise DecisionError("DECISION_CONFIG_INVALID", "FCODE_DECISION_TIMEOUT must be a number") from error
    if provider_name == "laya":
        endpoint = str(values.get(
            "FCODE_DECISION_ENDPOINT", "http://127.0.0.1:11436/v1/systemone"
        )).strip()
        model = str(values.get("FCODE_DECISION_MODEL", "laya-en")).strip() or "laya-en"
        api_key = str(values.get("FCODE_DECISION_API_KEY", "")).strip()
    elif provider_name == "jev":
        endpoint = str(values.get(
            "FCODE_DECISION_ENDPOINT", "https://api.typesafe.ai/v1/systemone"
        )).strip()
        model = str(values.get("FCODE_DECISION_MODEL", "jev-1.16.0")).strip() or "jev-1.16.0"
        api_key = str(values.get("FCODE_DECISION_API_KEY", "") or values.get("TYPESAFE_API_KEY", "")).strip()
    else:
        raise DecisionError("DECISION_PROVIDER_UNKNOWN", f"unknown decision provider {provider_name!r}")
    if not _is_loopback_endpoint(endpoint) and str(values.get("FCODE_DECISION_ALLOW_REMOTE", "")).strip() != "1":
        raise DecisionError(
            "DECISION_REMOTE_DISABLED",
            "non-loopback decision endpoint requires FCODE_DECISION_ALLOW_REMOTE=1",
        )
    provider = SystemOneHttpProvider(
        endpoint, model, api_key=api_key, name=provider_name, timeout=timeout,
    )
    service = DecisionService(provider, mode=mode)
    if event_sink is not None:
        # Kept for future host adapters; callers may also read the result.
        service.event_sink = event_sink  # type: ignore[attr-defined]
    return service
