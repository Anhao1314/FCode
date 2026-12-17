"""Chat token/cost reservation and provider-reported usage settlement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .chat_provider import _cost, _estimate_tokens
from .runtime.budget import (Budget, SOURCE_ESTIMATE, Settlement,
                             UsageFacts, classify_usage)


@dataclass
class AnswerAccounting:
    budget: Budget
    prompt_estimate: int
    reserved_tokens: int
    reserved_cost: int

    @classmethod
    def prepare(cls, service, thread_id: str, messages: list[dict], config) -> "AnswerAccounting":
        prompt_estimate = _estimate_tokens(messages)
        reserved_tokens = prompt_estimate + config.max_completion_tokens
        reserved_cost = _cost(prompt_estimate, config.max_completion_tokens, config)
        budget = Budget(service.store, f"chat:{thread_id}", service.effective_limits(thread_id))
        return cls(budget, prompt_estimate, reserved_tokens, reserved_cost)

    def reserve(self, *, model_call_id: str = "") -> None:
        self.budget.charge_call(
            tokens=self.reserved_tokens, cost_microusd=self.reserved_cost,
            model_call_id=model_call_id, source="chat-model",
        )

    def snapshot(self) -> dict[str, Any]:
        return self.budget.snapshot()

    def settle(self, usage: dict[str, Any], text: str, latency_ms: int) -> dict[str, Any]:
        """Describe the round for the message body (display only).

        This no longer decides what was spent: a missing figure is reported as
        missing here, and the money side is settled by ``settle_cost`` through
        the shared rule. Keep the displayed estimate clearly labelled so a
        reader cannot mistake it for a provider report.
        """
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
        total_tokens = usage.get("total_tokens")
        estimated = prompt_tokens is None or completion_tokens is None
        return {
            "prompt_tokens": int(prompt_tokens) if prompt_tokens is not None else self.prompt_estimate,
            "completion_tokens": (int(completion_tokens) if completion_tokens is not None
                                  else max(1, len(text) // 3)),
            "total_tokens": (int(total_tokens) if total_tokens is not None
                             else int(prompt_tokens or self.prompt_estimate)
                             + int(completion_tokens or max(1, len(text) // 3))),
            "latency_ms": latency_ms,
            "usage_estimated": estimated,
        }

    def settle_cost(self, config, usage: dict[str, Any], *,
                    model_call_id: str = "") -> int:
        """Settle through the one rule; returns the cost now booked (0 if unknown)."""
        # Pass the whole block through: the rule decides which dimensions are
        # known. Filtering keys here is what made every Chat call look PARTIAL.
        raw = {key: usage[key] for key in
               ("prompt_tokens", "completion_tokens", "total_tokens", "cost_microusd")
               if usage.get(key) is not None}
        facts = classify_usage(raw)
        if facts.status in ("present", "partial") and facts.tokens is not None:
            # Price what the provider reported. A cost the provider itself
            # stated wins; otherwise the local price snapshot derives one and
            # the source says so — the two are never conflated.
            if facts.cost_microusd is None:
                prompted = int(usage.get("prompt_tokens") or 0)
                completed = int(usage.get("completion_tokens") or 0)
                facts = UsageFacts(
                    facts.status, tokens=facts.tokens,
                    cost_microusd=_cost(prompted, completed, config),
                    source=SOURCE_ESTIMATE,
                    reported=facts.reported + ("cost(computed)",), note=facts.note,
                )
        settlement: Settlement = self.budget.settle_usage(
            facts,
            reserved_tokens=self.reserved_tokens,
            reserved_cost_microusd=self.reserved_cost,
            model_call_id=model_call_id, source="chat-model",
        )
        self.last_settlement = settlement
        return settlement.known_cost_microusd or 0
