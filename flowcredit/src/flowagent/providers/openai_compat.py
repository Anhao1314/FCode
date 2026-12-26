"""The OpenAI-compatible provider engine: one transport, preset front-ends.

Every chat-style API that speaks ``/v1/chat/completions`` with
``Authorization: Bearer`` — Kimi, DeepSeek, LM Studio, Ollama's OpenAI shim,
vLLM, any of a dozen gateways — is the *same wire discipline* under FixAccept's
rules:

* the key comes only from the host environment and never enters a trace;
* prices are host-reviewed and mandatory (zeros for a free local endpoint —
  the budget machinery stays honest even when money is not involved);
* budget is reserved from a conservative upper bound before dispatch;
* transport failure is an unknown outcome — no retry, no mock fallback.
  Two narrow exceptions are provably-unexecuted requests: a disconnect before
  *any* response byte arrived, and the statuses a provider returns when it
  refused the work (429 rate limiting, 502/503/504 gateway/overload). Both
  retry with bounded exponential backoff + jitter (honoring ``Retry-After``),
  are capped by ``FCODE_PROVIDER_RETRY_ATTEMPTS`` (default 3, 1 disables),
  and are recorded on the receipt as ``transport_retries`` /
  ``status_retries`` / ``retry_wait_ms``. Timeouts, partial bodies, bad JSON
  and every other HTTP status stay fail-fast — bytes crossed the wire and a
  re-send could be a second, separately billed call;
* calls are paced apart when the host sets an interval.

This module is the general engine. ``kimi`` and ``deepseek`` are preset
front-ends (their env names, defaults and receipts are pinned by their own
tests); brand-new endpoints need no code at all — the host declares a prefix
in ``FCODE_OPENAI_COMPAT_PROVIDERS`` and configures it with that prefix's
environment variables (see docs/openai-compat.md, the four-step checklist).

Knobs the presets and generic entries differ on:

* ``completion_field`` — ``max_completion_tokens`` (modern) vs the older
  ``max_tokens`` some servers still require;
* ``temperature_mode`` — ``omit-unless-pinned`` (Kimi: K-series models reject
  every temperature but the server default), ``pin-zero`` (DeepSeek preset:
  deterministic, always sent), ``send-configured`` (generic: send the
  configured value, default 0);
* ``json_mode`` — request ``response_format: json_object``;
* ``billing`` — ``input-price-v1`` (every input token at the input price,
  cache reported as metadata only) vs ``cache-split`` (cache hits at a
  cheaper price when the server reports them);
* ``receipt_detail`` — ``full`` (prices, effort, calibration, cached tokens,
  raw content; the externally-billed preset contract) vs ``compact``;
* ``require_https`` — presets with cloud defaults refuse plain http; a
  generic entry may point at ``http://127.0.0.1`` for a local server.
"""

from __future__ import annotations

import hashlib
import secrets
import http.client
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from ..core.contracts import PLAN_VERSION, AgentError
from ..core.numbers import NumberNormalizationError, normalize_json_numbers
from ..pacing import pace_key, reserve_slot
from .base import Proposal
from .prompt import (
    build_proposal_plan,
    parse_proposal_text,
    prompt_profile_for,
    render_prompt,
)

__all__ = [
    "PriceSnapshot",
    "PromptCalibration",
    "GENERIC_COMPAT_DEFAULTS",
    "CompatSettings",
    "load_compat_settings",
    "CompatClient",
    "OpenAICompatProvider",
    "declared_compat_prefixes",
]

RawSink = Callable[[dict[str, Any]], None]
IssueReceipt = Callable[..., str]


def _micro(tokens: int, microusd_per_mtok: int) -> int:
    return (tokens * microusd_per_mtok + 500_000) // 1_000_000


def _ceil_div(value: int, divisor: int) -> int:
    return (value + divisor - 1) // divisor


#: Host-declared generic prefixes, comma-separated in this environment
#: variable. Each prefix names its own ``{PREFIX}_*`` configuration set.
COMPAT_PROVIDERS_ENV = "FCODE_OPENAI_COMPAT_PROVIDERS"

#: The fast profile's plan-proposal "tool". It never executes: the provider
#: intercepts the call and converts it into the JSON contract's ``additions``,
#: so the existing plan governance (validate → plan_steered → settle by
#: identity) applies unchanged. Todos without arguments settle on the first
#: observation of their tool — that is the lenient path the general planner
#: already gives identity-settled todos.
SUBMIT_PLAN_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_plan",
        "description": (
            "Submit this run's 3-5 step plan once at the start. Each todo is "
            "{text, tool, arguments?}; read/grep todos should omit arguments so "
            "any call of that tool marks them done. Not executed directly."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "description": "what this step does"},
                            "tool": {"type": "string", "description": "tool that performs it"},
                            "arguments": {"type": "object", "description": "optional; omit for read/grep todos"},
                        },
                        "required": ["text", "tool"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["todos"],
            "additionalProperties": False,
        },
    },
}

#: Defaults for host-declared generic entries. ``require_https`` is False so
#: a local server (LM Studio, Ollama's OpenAI shim on 127.0.0.1) can be
#: declared; a cloud endpoint simply configures an https base URL. The
#: declaring host is the trust boundary — the same authority that edits
#: mcp.json.
GENERIC_COMPAT_DEFAULTS = {
    "require_https": False,
    "require_api_key": False,
    "temperature_mode": "send-configured",
    "completion_field": "max_completion_tokens",
    "json_mode": True,
    "receipt_detail": "full",
}


def declared_compat_prefixes(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The host-declared generic prefixes (uppercase, deduplicated, in order)."""
    source = os.environ if env is None else env
    raw = source.get(COMPAT_PROVIDERS_ENV, "")
    seen: list[str] = []
    for item in raw.split(","):
        prefix = item.strip().upper()
        if prefix and prefix.isalnum() and prefix not in seen:
            seen.append(prefix)
    return tuple(seen)


# ------------------------------------------------------------------- pricing


@dataclass(frozen=True)
class PriceSnapshot:
    """Host-reviewed prices, µUSD per million tokens.

    ``billing`` picks the v1 contract: ``input-price-v1`` charges every input
    token at the input price (cache hits are receipt metadata only — never
    cheaper than the honest worst case); ``cache-split`` charges reported
    cache hits at ``cache_hit_microusd_per_mtok``.
    """

    input_microusd_per_mtok: int
    output_microusd_per_mtok: int
    as_of: str
    source: str = "host"
    cache_hit_microusd_per_mtok: int | None = None
    billing: str = "cache-split"

    def __post_init__(self) -> None:
        for name in ("input_microusd_per_mtok", "output_microusd_per_mtok"):
            value = getattr(self, name)
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.cache_hit_microusd_per_mtok is not None:
            if (
                not isinstance(self.cache_hit_microusd_per_mtok, int)
                or self.cache_hit_microusd_per_mtok < 0
            ):
                raise ValueError("cache_hit_microusd_per_mtok must be a non-negative integer")
        if not isinstance(self.as_of, str) or not self.as_of.strip():
            raise ValueError("as_of is required")
        if self.billing not in ("cache-split", "input-price-v1"):
            raise ValueError("billing must be cache-split or input-price-v1")

    def cost(self, usage: dict[str, Any]) -> int:
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        if self.billing == "input-price-v1":
            return _micro(prompt, self.input_microusd_per_mtok) + _micro(
                completion, self.output_microusd_per_mtok
            )
        hit = max(0, min(int(usage.get("prompt_cache_hit_tokens") or 0), prompt))
        miss = max(0, prompt - hit)
        cache_price = (
            self.cache_hit_microusd_per_mtok
            if self.cache_hit_microusd_per_mtok is not None
            else self.input_microusd_per_mtok
        )
        return (
            _micro(hit, cache_price)
            + _micro(miss, self.input_microusd_per_mtok)
            + _micro(completion, self.output_microusd_per_mtok)
        )


# --------------------------------------------------------------- calibration


@dataclass
class PromptCalibration:
    """Prompt-token estimate and its one-time correction from real usage.

    The initial char-based estimate is intentionally conservative for
    English, but Chinese text can tokenize above one token per three
    characters. If the first real response reports more prompt tokens than
    reserved, the measured chars-to-token ratio replaces the guess for all
    later rounds and scenarios.
    """

    path: Path | None = None
    measured_ratio: float | None = None
    reports: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None) -> "PromptCalibration":
        if path is None or not path.exists():
            return cls(path=path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(
                path=path,
                measured_ratio=float(data.get("measured_ratio"))
                if data.get("measured_ratio") is not None
                else None,
                reports=list(data.get("reports") or []),
            )
        except (OSError, ValueError, TypeError):
            # A damaged calibration file must not become a reason to stop
            # calling the provider. Fall back to the conservative formula.
            return cls(path=path)

    def estimate(self, system: str, user: str) -> int:
        chars = len(system) + len(user)
        if self.measured_ratio is None:
            return max(1, _ceil_div(chars, 3)) + 64
        measured = math.ceil(chars * self.measured_ratio)
        return max(1, _ceil_div(chars, 2), measured)

    @property
    def formula(self) -> str:
        if self.measured_ratio is None:
            return "ceil(chars/3)+64"
        ratio = format(self.measured_ratio, ".6f").rstrip("0").rstrip(".")
        return f"max(ceil(chars/2), ceil(chars*{ratio}))"

    def record(self, *, chars: int, reserved: int, actual: int) -> dict[str, Any]:
        report = {
            "chars": int(chars),
            "reserved_prompt_tokens": int(reserved),
            "usage_prompt_tokens": int(actual),
            # Ratio in integer basis points: this report travels inside the
            # receipt metadata into committed event bodies, and canonical_json
            # rejects floats. The float measured_ratio stays in memory only.
            "ratio_actual_to_reserve_bp": int(round(actual / reserved * 10000))
            if reserved
            else None,
            "old_formula": self.formula,
            "adjusted": False,
        }
        if self.measured_ratio is None and actual > reserved and chars > 0:
            # One correction, based on the first real response. Later rounds
            # may legitimately differ in content mix; repeatedly refitting the
            # ratio would turn a budget guard into an experiment loop.
            self.measured_ratio = actual / chars
            report["adjusted"] = True
            report["new_formula"] = self.formula
        self.reports.append(report)
        self.save()
        return report

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "measured_ratio": self.measured_ratio,
            "formula": self.formula,
            "reports": self.reports,
        }
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)


# ------------------------------------------------------------------ settings


@dataclass(frozen=True)
class CompatSettings:
    """Validated settings for one OpenAI-compatible endpoint."""

    label: str
    api_key_env: str
    api_key: str
    base_url: str
    model: str
    price: PriceSnapshot
    timeout: float = 120.0
    max_completion_tokens: int = 512
    reasoning_effort: str | None = None
    temperature: float | None = None
    min_call_interval_seconds: float = 0.0
    completion_field: str = "max_completion_tokens"
    temperature_mode: str = "send-configured"
    json_mode: bool = True
    require_https: bool = True
    receipt_detail: str = "full"
    supports_effort: bool = False
    stream: bool = False

    def redacted(self) -> dict[str, Any]:
        return {
            "provider": self.label,
            "apiKey": f"env:{self.api_key_env}" if self.api_key else "",
            "baseURL": self.base_url,
            "model": self.model,
            "timeoutSeconds": self.timeout,
            "maxCompletionTokens": self.max_completion_tokens,
            "reasoningEffort": self.reasoning_effort,
            "temperature": self.temperature,
            "minCallIntervalSeconds": self.min_call_interval_seconds,
            "stream": self.stream,
            "price": {
                "inputMicrousdPerMtok": self.price.input_microusd_per_mtok,
                "outputMicrousdPerMtok": self.price.output_microusd_per_mtok,
                "asOf": self.price.as_of,
                "source": self.price.source,
            },
        }


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if value is None or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def _optional_int(env: Mapping[str, str], name: str) -> int | None:
    value = env.get(name)
    if value is None or not value.strip():
        return None
    try:
        return int(value)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer") from error


def _optional_float(env: Mapping[str, str], name: str) -> float | None:
    value = env.get(name)
    if value is None or not value.strip():
        return None
    try:
        return float(value)
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error


def load_compat_settings(
    prefix: str,
    *,
    env: Mapping[str, str] | None = None,
    label: str | None = None,
    defaults: Mapping[str, Any] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> CompatSettings:
    """Resolve one endpoint's settings: overrides → environment → defaults.

    Environment names are derived from the prefix:
    ``{PREFIX}_API_KEY`` (optional for keyless local servers — omitted from
    the request when empty), ``{PREFIX}_BASE_URL``, ``{PREFIX}_MODEL``,
    ``{PREFIX}_INPUT/OUTPUT_PRICE_MICROUSD_PER_MTOK`` (mandatory; zeros are
    honest for a free local endpoint), ``{PREFIX}_PRICE_AS_OF`` (mandatory),
    ``{PREFIX}_PRICE_SOURCE``, ``{PREFIX}_TIMEOUT_SECONDS``,
    ``{PREFIX}_MAX_COMPLETION_TOKENS``, ``{PREFIX}_TEMPERATURE``,
    ``{PREFIX}_REASONING_EFFORT``, ``{PREFIX}_MIN_CALL_INTERVAL_SECONDS``,
    ``{PREFIX}_SUPPORTS_EFFORT``.

    Prices and their date never receive a default: a stale guess would turn
    the budget ceiling into a false promise.
    """
    source = os.environ if env is None else env
    p = prefix.upper()
    preset = dict(defaults or {})
    override = dict(overrides or {})

    def resolve(key: str, env_name: str, fallback: Any, parser=lambda v: v) -> Any:
        if key in override and override[key] is not None:
            return override[key]
        raw = source.get(env_name, "")
        if raw.strip():
            try:
                return parser(raw.strip())
            except (TypeError, ValueError) as error:
                raise ValueError(f"{env_name} must be a valid {parser.__name__}") from error
        if key in preset and preset[key] is not None:
            return preset[key]
        return fallback

    label = label or p.lower()
    api_key = str(resolve("api_key", f"{p}_API_KEY", "", str) or "").strip()

    base_url = str(resolve("base_url", f"{p}_BASE_URL", "", str)).rstrip("/")
    if not base_url:
        raise ValueError(f"{p}_BASE_URL is required")
    require_https = bool(preset.get("require_https", True))
    if require_https and not base_url.startswith("https://"):
        raise ValueError(f"{p}_BASE_URL must use https")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError(f"{p}_BASE_URL must use http(s)")

    model = str(resolve("model", f"{p}_MODEL", "", str))
    if not model:
        raise ValueError(f"{p}_MODEL is required")

    require_key = bool(preset.get("require_api_key", False))
    if require_key and not api_key:
        raise ValueError(f"{p}_API_KEY is required")

    input_price = resolve("input_price", f"{p}_INPUT_PRICE_MICROUSD_PER_MTOK", None, int)
    output_price = resolve("output_price", f"{p}_OUTPUT_PRICE_MICROUSD_PER_MTOK", None, int)
    if input_price is None or output_price is None:
        raise ValueError(
            f"{p}_INPUT_PRICE_MICROUSD_PER_MTOK and {p}_OUTPUT_PRICE_MICROUSD_PER_MTOK are required"
        )
    price_as_of = str(resolve("price_as_of", f"{p}_PRICE_AS_OF", "", str))
    if not price_as_of:
        raise ValueError(f"{p}_PRICE_AS_OF is required")

    timeout = resolve("timeout", f"{p}_TIMEOUT_SECONDS", None, float)
    if timeout is None:
        timeout = float(preset.get("timeout", 120.0))
    if timeout <= 0:
        raise ValueError("timeout must be positive")

    max_completion = resolve("max_completion_tokens", f"{p}_MAX_COMPLETION_TOKENS", None, int)
    if max_completion is None:
        max_completion = int(preset.get("max_completion_tokens", 512))
    if max_completion <= 0:
        raise ValueError("max_completion_tokens must be positive")

    temperature = resolve("temperature", f"{p}_TEMPERATURE", None, float)
    effort_raw = str(resolve("reasoning_effort", f"{p}_REASONING_EFFORT", "", str) or "")
    preset_effort = preset.get("reasoning_effort")
    reasoning_effort = effort_raw or (preset_effort if preset_effort is not None else "")
    if reasoning_effort and reasoning_effort not in ("low", "medium", "high"):
        raise ValueError(f"{p}_REASONING_EFFORT must be low, medium or high")

    interval = resolve("min_call_interval_seconds", f"{p}_MIN_CALL_INTERVAL_SECONDS", None, float)
    if interval is None:
        interval = 0.0
    if interval < 0:
        raise ValueError(f"{p}_MIN_CALL_INTERVAL_SECONDS must be non-negative")

    supports_effort = str(
        resolve("supports_effort", f"{p}_SUPPORTS_EFFORT", "1" if reasoning_effort else "0", str)
    ).strip().lower() in ("1", "true", "yes", "on")

    stream = str(
        resolve("stream", f"{p}_STREAM", "1" if preset.get("stream") else "0", str)
    ).strip().lower() in ("1", "true", "yes", "on")

    # Request-shape knobs are preset defaults, overridable by the settings
    # page (via ``{PREFIX}_COMPLETION_FIELD`` etc.) so Chat and Work send the
    # same request shape for the same endpoint.
    completion_field = str(resolve(
        "completion_field", f"{p}_COMPLETION_FIELD",
        preset.get("completion_field", "max_completion_tokens"), str,
    )).strip()
    if completion_field not in ("max_tokens", "max_completion_tokens"):
        raise ValueError(
            f"{p}_COMPLETION_FIELD must be max_tokens or max_completion_tokens")
    temperature_mode = str(resolve(
        "temperature_mode", f"{p}_TEMPERATURE_MODE",
        preset.get("temperature_mode", "send-configured"), str,
    )).strip()
    if temperature_mode not in ("send-configured", "omit-unless-pinned", "pin-zero"):
        raise ValueError(
            f"{p}_TEMPERATURE_MODE must be send-configured, omit-unless-pinned or pin-zero")
    json_mode = str(resolve(
        "json_mode", f"{p}_JSON_MODE", "1" if preset.get("json_mode", True) else "0", str,
    )).strip().lower() in ("1", "true", "yes", "on")

    return CompatSettings(
        label=label,
        api_key_env=f"{p}_API_KEY",
        api_key=api_key,
        base_url=base_url,
        model=model,
        price=PriceSnapshot(
            input_microusd_per_mtok=input_price,
            output_microusd_per_mtok=output_price,
            as_of=price_as_of,
            source=str(resolve("price_source", f"{p}_PRICE_SOURCE", "host", str)),
            billing=str(preset.get("billing", "cache-split")),
        ),
        timeout=float(timeout),
        max_completion_tokens=int(max_completion),
        reasoning_effort=reasoning_effort or None,
        temperature=temperature,
        min_call_interval_seconds=float(interval),
        completion_field=completion_field,
        temperature_mode=temperature_mode,
        json_mode=json_mode,
        require_https=require_https,
        receipt_detail=str(preset.get("receipt_detail", "full")),
        supports_effort=supports_effort,
        stream=stream,
    )


# ------------------------------------------------------------------- client

#: One re-send at most, and only when the peer closed before sending a single
#: response byte. Anything else could already be a billed, executed call: an
#: HTTP status, a timeout, half a body or a bad JSON document all mean bytes
#: crossed the wire, and re-sending them would risk double billing.
MAX_ZERO_BYTE_TRANSPORT_RETRIES = 1

#: Statuses that prove the provider refused the work without executing it:
#: rate limiting (429) and gateway/overload failures (502/503/504). A plain
#: 500 and every other status stay fail-fast — we cannot prove they were not
#: (partially) processed and billed.
PROVIDER_RETRY_STATUSES = frozenset({429, 502, 503, 504})
#: 1 initial dispatch + 2 retries by default; the env override caps at 6 and
#: 1 disables retries entirely for strict deployments.
MAX_PROVIDER_ATTEMPTS = 3
PROVIDER_RETRY_BASE_MS = 1_000
PROVIDER_RETRY_MAX_WAIT_MS = 10_000
PROVIDER_RETRY_JITTER_MS = 250


def _retry_policy() -> tuple[int, int]:
    """(attempts, base_delay_ms) from constants with host env overrides."""
    attempts, base = MAX_PROVIDER_ATTEMPTS, PROVIDER_RETRY_BASE_MS
    try:
        raw = os.environ.get("FCODE_PROVIDER_RETRY_ATTEMPTS", "").strip()
        if raw:
            attempts = max(1, min(int(raw), 6))
    except ValueError:
        pass
    try:
        raw = os.environ.get("FCODE_PROVIDER_RETRY_BASE_MS", "").strip()
        if raw:
            base = max(0, min(int(raw), 30_000))
    except ValueError:
        pass
    return attempts, base


def _retry_after_ms(error: urllib.error.HTTPError) -> int | None:
    """``Retry-After`` in milliseconds (seconds or HTTP-date), or None."""
    try:
        raw = str(error.headers.get("Retry-After") or "").strip()
    except Exception:  # noqa: BLE001 — a header we cannot read is simply absent
        return None
    if not raw:
        return None
    try:
        return max(0, int(float(raw))) * 1_000
    except ValueError:
        pass
    try:
        from datetime import datetime, timezone
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, int((when - datetime.now(timezone.utc)).total_seconds())) * 1_000
    except Exception:  # noqa: BLE001 — malformed dates fall back to exponential backoff
        return None


def _backoff_ms(
    attempt: int, base_ms: int, *, retry_after_ms: int | None = None,
) -> int:
    """Exponential backoff with jitter, capped; Retry-After wins when larger."""
    import random

    delay = min(base_ms * (2 ** (attempt - 1)), PROVIDER_RETRY_MAX_WAIT_MS)
    delay += random.randint(0, PROVIDER_RETRY_JITTER_MS)
    if retry_after_ms is not None:
        delay = max(delay, min(retry_after_ms, PROVIDER_RETRY_MAX_WAIT_MS))
    return delay

#: Runtime annotations we fold into the usage dict ourselves. ``_has_usage``
#: must ignore them: a reply whose only "usage" is our own bookkeeping did not
#: report billable tokens and stays ``usage_missing``.
_USAGE_ANNOTATION_KEYS = frozenset({
    "provider_requests",
    "transport_retries",
    "status_retries",
    "retry_wait_ms",
    "stream",
    "stream_chunks",
    "stream_first_chunk_ms",
    "stream_digest",
    "finish_reason",
})


def _zero_byte_disconnect(error: BaseException) -> bool:
    """True only for a disconnect that delivered no response bytes at all.

    ``urllib`` wraps some transport errors in ``URLError.reason``; unwrap that
    chain rather than matching the wrapper. ``IncompleteRead`` is retryable
    only when ``partial`` is empty — a partial body is evidence the provider
    answered, which makes a re-send a second, separately billed call.
    """
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, http.client.RemoteDisconnected):
            return True
        if isinstance(current, http.client.IncompleteRead):
            return not current.partial
        current = getattr(current, "reason", None) or getattr(current, "__cause__", None)
    return False


def _parse_sse_line(raw_line: bytes, digest: "hashlib._Hash") -> dict[str, Any] | None:
    """One SSE line → one parsed event, feeding the receipt digest.

    Every ``data:`` payload is folded into the rolling sha256 before parsing,
    so the digest commits to exactly what arrived over the wire — including
    events too malformed to parse. Heartbeats (``:`` comments), blanks and
    the ``[DONE]`` sentinel carry no payload and parse to None.
    """
    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line or line.startswith(":"):
        return None
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    digest.update(payload.encode("utf-8"))
    try:
        value = json.loads(payload)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _accumulate_tool_fragments(
    fragments: Any,
    tool_calls: dict[int, dict[str, str]],
) -> None:
    """Fold streamed tool-call fragments into index-keyed slots.

    OpenAI streams a call as an id/name header fragment followed by argument
    chunks; the same index accumulates, never duplicates. Execution stays
    impossible until the assembled arguments parse as complete JSON.
    """
    if not isinstance(fragments, list):
        return
    for fragment in fragments:
        if not isinstance(fragment, dict):
            continue
        index = fragment.get("index")
        slot = tool_calls.setdefault(
            index if isinstance(index, int) else 0,
            {"id": "", "name": "", "arguments": ""},
        )
        if isinstance(fragment.get("id"), str) and fragment["id"]:
            slot["id"] = fragment["id"]
        function = fragment.get("function") or {}
        if isinstance(function, dict):
            if isinstance(function.get("name"), str) and function["name"]:
                slot["name"] = function["name"]
            if isinstance(function.get("arguments"), str):
                slot["arguments"] += function["arguments"]


class CompatClient:
    """One HTTP transport for one endpoint; no fallback, one narrow re-send."""

    def __init__(
        self,
        *,
        label: str,
        api_key: str,
        base_url: str,
        model: str,
        timeout: float,
        max_completion_tokens: int,
        completion_field: str = "max_completion_tokens",
        temperature_mode: str = "send-configured",
        temperature: float | None = None,
        reasoning_effort: str | None = None,
        json_mode: bool = True,
        require_https: bool = True,
        stream: bool = False,
        request_sink: Any = None,
    ) -> None:
        if not isinstance(api_key, str):
            raise ValueError(f"{label} API key is missing")
        if require_https and not base_url.startswith("https://"):
            raise ValueError(f"{label} base_url must use https")
        if not base_url.startswith(("http://", "https://")):
            raise ValueError(f"{label} base_url must use http(s)")
        if max_completion_tokens <= 0:
            raise ValueError("max_completion_tokens must be positive")
        if temperature is not None and not 0 <= temperature <= 2:
            raise ValueError("temperature must be within [0, 2] when provided")
        self.label = label
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_completion_tokens = max_completion_tokens
        self.completion_field = completion_field
        self.temperature_mode = temperature_mode
        self.temperature = temperature
        self.reasoning_effort = reasoning_effort or ""
        self.json_mode = json_mode
        self.stream = bool(stream)
        #: Optional callable(dict) receiving one event per transport attempt.
        #: The provider never decides what to do with it; the host binds it to
        #: the resource ledger. No request content ever enters these events.
        self.request_sink = request_sink

    def _emit_request(self, event: dict[str, Any]) -> None:
        sink = self.request_sink
        if sink is not None:
            sink(event)

    def _build_body(
        self,
        system: str,
        user: str,
        *,
        tools: list[dict[str, Any]] | None,
        tool_choice: str | None,
        max_completion_tokens: int | None,
        reasoning_effort: str | None,
        json_mode: bool | None,
        stream: bool,
        images: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """The wire body for one call. Identical bytes for the buffered path.

        ``images`` is an optional list of OpenAI content parts. Text-only
        callers pass nothing and the user message stays a plain string, byte
        for byte. A vision call passes ``image_url`` parts; the image bytes are
        neither logged nor hashed here, they only ride the HTTP body.
        """
        budget = (
            self.max_completion_tokens if max_completion_tokens is None
            else max_completion_tokens
        )
        if budget <= 0:
            raise ValueError("max_completion_tokens override must be positive")
        user_content: Any = user
        if images:
            user_content = [
                {"type": "text", "text": user},
                *images,
            ]
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            self.completion_field: budget,
            "stream": stream,
        }
        if stream:
            body["stream_options"] = {"include_usage": True}
        if self.temperature_mode == "pin-zero":
            body["temperature"] = 0
        elif self.temperature_mode == "omit-unless-pinned":
            # K-series chat models reject every temperature except the server
            # default; omit the field unless the host pins one explicitly.
            if self.temperature is not None:
                body["temperature"] = self.temperature
        else:  # send-configured: deterministic by default
            body["temperature"] = 0 if self.temperature is None else self.temperature
        if tools:
            # Native function calling replaces the JSON reply contract. Sending
            # response_format alongside tools is rejected by some endpoints and
            # redundant everywhere: the tool schema already constrains the shape.
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        elif self.json_mode if json_mode is None else json_mode:
            body["response_format"] = {"type": "json_object"}
        effort = reasoning_effort if reasoning_effort is not None else self.reasoning_effort
        if effort:
            body["reasoning_effort"] = effort
        return body

    def _request(self, body: dict[str, Any], *, stream: bool) -> urllib.request.Request:
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "fcode-runtime/1",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return urllib.request.Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers=headers,
        )

    def _post(
        self,
        system: str,
        user: str,
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        max_completion_tokens: int | None = None,
        reasoning_effort: str | None = None,
        json_mode: bool | None = None,
        images: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        body = self._build_body(
            system, user, tools=tools, tool_choice=tool_choice,
            max_completion_tokens=max_completion_tokens,
            reasoning_effort=reasoning_effort, json_mode=json_mode,
            stream=self.stream, images=images,
        )
        if self.stream:
            return self._post_stream(body)
        request = self._request(body, stream=False)
        transport_retries = 0
        status_retries = 0
        retry_wait_ms = 0
        provider_requests = 0
        attempts, base_ms = _retry_policy()
        while True:
            attempt_request_id = f"pr-{secrets.token_hex(8)}"
            provider_requests += 1
            self._emit_request({
                "request_id": attempt_request_id, "phase": "started",
                "attempt": provider_requests, "provider": self.label,
                "model": self.model,
            })
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "ok",
                    "http_status": int(getattr(response, "status", 200) or 200),
                })
                break
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")[:200]
                code = "MODEL_AUTH_FAILED" if error.code in (401, 403) else "MODEL_CALL_FAILED"
                if error.code in PROVIDER_RETRY_STATUSES and status_retries + 1 < attempts:
                    # The provider refused the work (rate limit / gateway):
                    # nothing was executed, so a bounded backoff re-send is safe.
                    status_retries += 1
                    wait = _backoff_ms(
                        status_retries, base_ms, retry_after_ms=_retry_after_ms(error),
                    )
                    retry_wait_ms += wait
                    time.sleep(wait / 1_000)
                    request = self._request(body, stream=False)
                    self._emit_request({
                        "request_id": attempt_request_id, "phase": "finished",
                        "attempt": provider_requests, "provider": self.label,
                        "model": self.model, "outcome": "http_error",
                        "http_status": int(error.code), "retry_reason": "status",
                    })
                    continue
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "http_error",
                    "http_status": int(error.code),
                })
                raise AgentError(code, f"{self.label} HTTP {error.code}: {detail}") from error
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                # A 0-byte disconnect is the only transport case where the
                # provider cannot have produced an answer. Everything else
                # (timeouts included) still resolves to MODEL_CALL_FAILED so
                # the caller lands in recovery_required instead of silently
                # re-billing the round.
                if (
                    transport_retries < MAX_ZERO_BYTE_TRANSPORT_RETRIES
                    and _zero_byte_disconnect(error)
                ):
                    transport_retries += 1
                    wait = _backoff_ms(transport_retries, base_ms)
                    retry_wait_ms += wait
                    time.sleep(wait / 1_000)
                    request = self._request(body, stream=False)
                    self._emit_request({
                        "request_id": attempt_request_id, "phase": "finished",
                        "attempt": provider_requests, "provider": self.label,
                        "model": self.model, "outcome": "unknown",
                        "retry_reason": "zero-byte",
                    })
                    continue
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "unknown",
                    "retry_reason": "transport",
                })
                raise AgentError("MODEL_CALL_FAILED", f"{self.label} transport: {error}") from error
            except ValueError as error:
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "invalid_response",
                })
                raise AgentError("MODEL_CALL_FAILED", f"{self.label} returned non-JSON") from error

        choices = payload.get("choices") or []
        if not choices:
            raise AgentError("MODEL_CALL_FAILED", f"{self.label} returned no choices")
        message = choices[0].get("message") or {}
        usage = dict(payload.get("usage") or {})
        usage["provider_requests"] = provider_requests
        if transport_retries:
            usage["transport_retries"] = transport_retries
        if status_retries:
            usage["status_retries"] = status_retries
        if retry_wait_ms:
            usage["retry_wait_ms"] = retry_wait_ms
        return message, usage, str(payload.get("id") or "")

    # ------------------------------------------------------------- streaming

    def _post_stream(
        self,
        body: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        """One SSE dispatch; returns the same shape as the buffered ``_post``.

        The buffered mode asks the endpoint to hold the whole completion until
        generation finishes; a long single-file artifact then races the
        provider's own response-time budget and loses with 0 body bytes read.
        Streaming keeps bytes flowing, and turns a disconnect from an opaque
        0-byte failure into an auditable prefix: how many deltas arrived, how
        much content and how much tool-call argument they carried.

        Discipline:

        * nothing executes mid-stream — deltas accumulate into one message and
          only the assembled ``tool_calls`` (complete JSON arguments) leave
          this method;
        * a disconnect before the first complete ``data:`` delta is the same
          provably-unanswered case as the 0-byte rule: one re-send, recorded;
        * a disconnect after one or more deltas is an unknown outcome — the
          provider may have finished and billed the generation — so it is
          never re-sent here; it raises with the partial prefix in details;
        * usage comes from the terminal usage chunk; when the endpoint omits
          it the annotations alone never count as reported usage.
        """
        request = self._request(body, stream=True)
        transport_retries = 0
        status_retries = 0
        retry_wait_ms = 0
        provider_requests = 0
        attempts, base_ms = _retry_policy()
        while True:
            attempt_request_id = f"pr-{secrets.token_hex(8)}"
            provider_requests += 1
            self._emit_request({
                "request_id": attempt_request_id, "phase": "started",
                "attempt": provider_requests, "provider": self.label,
                "model": self.model,
            })
            deltas = 0
            raw_bytes = 0
            digest = hashlib.sha256()
            started = time.monotonic()
            first_chunk_ms: int | None = None
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            tool_calls: dict[int, dict[str, str]] = {}
            usage: dict[str, Any] = {}
            request_id = ""
            finish_reason = ""
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    for raw_line in response:
                        raw_bytes += len(raw_line)
                        item = _parse_sse_line(raw_line, digest)
                        if item is None:
                            continue
                        deltas += 1
                        if first_chunk_ms is None:
                            first_chunk_ms = int((time.monotonic() - started) * 1000)
                        if not request_id:
                            request_id = str(item.get("id") or "")
                        if isinstance(item.get("usage"), dict) and item["usage"]:
                            usage = dict(item["usage"])
                        for choice in item.get("choices") or []:
                            if not isinstance(choice, dict):
                                continue
                            delta = choice.get("delta") or {}
                            if not isinstance(delta, dict):
                                continue
                            piece = delta.get("content")
                            if isinstance(piece, str) and piece:
                                content_parts.append(piece)
                            piece = delta.get("reasoning_content")
                            if isinstance(piece, str) and piece:
                                reasoning_parts.append(piece)
                            _accumulate_tool_fragments(delta.get("tool_calls"), tool_calls)
                            finish = choice.get("finish_reason")
                            if finish:
                                finish_reason = str(finish)
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "ok", "http_status": 200,
                })
                break
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")[:200]
                code = "MODEL_AUTH_FAILED" if error.code in (401, 403) else "MODEL_CALL_FAILED"
                if error.code in PROVIDER_RETRY_STATUSES and status_retries + 1 < attempts:
                    status_retries += 1
                    wait = _backoff_ms(
                        status_retries, base_ms, retry_after_ms=_retry_after_ms(error),
                    )
                    retry_wait_ms += wait
                    time.sleep(wait / 1_000)
                    request = self._request(body, stream=True)
                    self._emit_request({
                        "request_id": attempt_request_id, "phase": "finished",
                        "attempt": provider_requests, "provider": self.label,
                        "model": self.model, "outcome": "http_error",
                        "http_status": int(error.code), "retry_reason": "status",
                    })
                    continue
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "http_error",
                    "http_status": int(error.code),
                })
                raise AgentError(code, f"{self.label} HTTP {error.code}: {detail}") from error
            except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
                if (
                    deltas == 0
                    and transport_retries < MAX_ZERO_BYTE_TRANSPORT_RETRIES
                    and _zero_byte_disconnect(error)
                ):
                    # No complete delta arrived: the provider cannot have
                    # produced an answer, so one backoff re-send is safe and
                    # recorded.
                    transport_retries += 1
                    wait = _backoff_ms(transport_retries, base_ms)
                    retry_wait_ms += wait
                    time.sleep(wait / 1_000)
                    request = self._request(body, stream=True)
                    self._emit_request({
                        "request_id": attempt_request_id, "phase": "finished",
                        "attempt": provider_requests, "provider": self.label,
                        "model": self.model, "outcome": "unknown",
                        "retry_reason": "zero-byte",
                    })
                    continue
                self._emit_request({
                    "request_id": attempt_request_id, "phase": "finished",
                    "attempt": provider_requests, "provider": self.label,
                    "model": self.model, "outcome": "unknown",
                    "retry_reason": "stream-partial" if deltas else "transport",
                })
                details: dict[str, Any] = {
                    "stream_partial": deltas > 0,
                    "stream_chunks": deltas,
                    "stream_raw_bytes": raw_bytes,
                    "stream_digest": digest.hexdigest(),
                    "stream_content_chars": sum(len(part) for part in content_parts),
                    "stream_reasoning_chars": sum(len(part) for part in reasoning_parts),
                    "stream_argument_chars": sum(
                        len(slot["arguments"]) for slot in tool_calls.values()
                    ),
                }
                raise AgentError(
                    "MODEL_CALL_FAILED",
                    f"{self.label} stream transport: {error}",
                    details=details,
                ) from error

        message: dict[str, Any] = {
            "content": "".join(content_parts),
            "reasoning_content": "".join(reasoning_parts),
        }
        completed = [
            {
                "id": slot["id"] or f"call_{index}",
                "type": "function",
                "function": {"name": slot["name"], "arguments": slot["arguments"]},
            }
            for index, slot in sorted(tool_calls.items())
            if slot["name"]
        ]
        if completed:
            message["tool_calls"] = completed
        usage.update({
            "provider_requests": provider_requests,
            "stream": True,
            "stream_chunks": deltas,
            "stream_first_chunk_ms": first_chunk_ms if first_chunk_ms is not None else 0,
            "stream_digest": digest.hexdigest(),
            "finish_reason": finish_reason,
        })
        if transport_retries:
            usage["transport_retries"] = transport_retries
        if status_retries:
            usage["status_retries"] = status_retries
        if retry_wait_ms:
            usage["retry_wait_ms"] = retry_wait_ms
        if deltas > 0 and not finish_reason:
            # A clean socket EOF mid-stream is indistinguishable from a normal
            # end unless the server said why it finished. No finish_reason
            # means the generation was cut: nothing here may execute, and the
            # outcome is unknown (the provider may bill the partial prefix),
            # so this is never re-sent from the transport layer.
            raise AgentError(
                "MODEL_CALL_FAILED",
                f"{self.label} stream ended without finish_reason (truncated)",
                details={
                    "stream_partial": True,
                    "stream_chunks": deltas,
                    "stream_raw_bytes": raw_bytes,
                    "stream_digest": digest.hexdigest(),
                    "stream_content_chars": sum(len(part) for part in content_parts),
                    "stream_reasoning_chars": sum(len(part) for part in reasoning_parts),
                    "stream_argument_chars": sum(
                        len(slot["arguments"]) for slot in tool_calls.values()
                    ),
                },
            )
        return message, usage, request_id

    def _empty_content_error(self, message: dict[str, Any]) -> AgentError:
        # A reasoning model whose completion budget ran out during the reasoning
        # channel returns reasoning_content and no content. That is not "no
        # answer": it is a budget that was too small, and the operator can fix
        # exactly one number.
        reasoning = str(message.get("reasoning_content") or "")
        if reasoning.strip():
            env_name = getattr(
                self, "max_completion_env",
                f"{self.label.upper()}_MAX_COMPLETION_TOKENS",
            )
            return AgentError(
                "BUDGET_EXHAUSTED_REASONING",
                f"{self.label} 的补全预算被推理占满"
                f"（reasoning {len(reasoning)} 字，content 为空）；"
                f"把 {env_name} 调大后重试",
                details={
                    "failure_kind": "BUDGET_EXHAUSTED_REASONING",
                    "reasoning_chars": len(reasoning),
                    "max_completion_tokens": int(
                        getattr(self, "max_completion_tokens", 0) or 0
                    ),
                },
            )
        return AgentError(
            "EMPTY_CONTENT",
            f"{self.label} returned empty content",
            details={"failure_kind": "EMPTY_CONTENT"},
        )

    def chat(
        self,
        system: str,
        user: str,
        *,
        max_completion_tokens: int | None = None,
        reasoning_effort: str | None = None,
        json_mode: bool | None = None,
    ) -> tuple[str, dict[str, Any], str]:
        message, usage, request_id = self._post(
            system, user, max_completion_tokens=max_completion_tokens,
            reasoning_effort=reasoning_effort,
            json_mode=json_mode,
        )
        content = message.get("content") or ""
        if not isinstance(content, str) or not content.strip():
            raise self._empty_content_error(message)
        return content, usage, request_id

    def chat_with_tools(
        self,
        system: str,
        user: str,
        *,
        tools: list[dict[str, Any]],
        tool_choice: str | None = "auto",
        max_completion_tokens: int | None = None,
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any], str]:
        """One native-tool dispatch. Returns ``(content, tool_calls, usage, id)``.

        Empty content with populated ``tool_calls`` is the normal shape for a
        function-calling reply; empty both ways keeps the honest budget/failure
        error instead of pretending a tool call happened.
        """
        message, usage, request_id = self._post(
            system, user, tools=tools, tool_choice=tool_choice,
            max_completion_tokens=max_completion_tokens,
        )
        content = message.get("content") if isinstance(message.get("content"), str) else ""
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            calls = []
        if not calls and not content.strip():
            raise self._empty_content_error(message)
        return content, list(calls), usage, request_id


# ------------------------------------------------------------------ provider


def _cached_tokens(usage: dict[str, Any]) -> int:
    """Extract OpenAI-style cached input tokens, normalized to zero."""
    details = usage.get("prompt_tokens_details") or {}
    try:
        return max(0, int(details.get("cached_tokens") or 0))
    except (TypeError, ValueError):
        return 0


def _provider_cached_tokens(usage: dict[str, Any]) -> int:
    """Read either OpenAI-style details or DeepSeek-style cache-hit tokens."""
    return max(_cached_tokens(usage),
               max(0, int(usage.get("prompt_cache_hit_tokens") or 0)))


def _prompt_prefix_stats(previous: str | None, current: str) -> dict[str, Any]:
    """Measure how much of this request repeats the previous request prefix.

    The ratio is reported in integer basis points, never as a float: these
    fields travel inside a receipt, and a receipt is committed into the task
    body where ``canonical_json`` rejects floats by design.
    """
    if not previous or not current:
        return {"prompt_prefix_chars": 0, "prompt_prefix_bp": 0}
    limit = min(len(previous), len(current))
    common = 0
    while common < limit and previous[common] == current[common]:
        common += 1
    return {
        "prompt_prefix_chars": common,
        # Basis points over the current request: how much of what we are
        # sending now the provider could plausibly have cached previously.
        "prompt_prefix_bp": int(round(
            common / max(1, len(current)) * 10_000)),
    }


def _has_usage(usage: dict[str, Any]) -> bool:
    """True when the endpoint actually reported a usage block.

    ``transport_retries`` and the streaming annotations are runtime bookkeeping,
    not provider usage. A reply with no usage chunk must still be labelled
    ``usage_missing`` even when we had to re-send it once or streamed it —
    otherwise the annotation would silently turn an unknown bill into a zero
    bill.
    """
    return any(key not in _USAGE_ANNOTATION_KEYS for key in usage)


def _usage_tokens(usage: dict[str, Any]) -> tuple[int, int, int]:
    """Token figures for *display*; absent fields become 0 here.

    This deliberately keeps returning zeros so older readers keep working, but
    it is no longer what decides a bill: ``classify_usage`` answers that, and a
    ``missing`` verdict never reaches ``price.cost``.
    """
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + completion))
    return prompt, completion, total
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    total = int(usage.get("total_tokens") or (prompt + completion))
    return prompt, completion, total


def _stream_metadata(usage: dict[str, Any]) -> dict[str, Any]:
    """The receipt-facing view of one streamed call.

    Integers and strings only: receipt metadata is committed into chain event
    bodies where ``canonical_json`` rejects floats. Absent on buffered calls,
    so an old receipt and a new one can always be told apart.
    """
    if not usage.get("stream"):
        return {}
    metadata: dict[str, Any] = {
        "stream": True,
        "stream_chunks": int(usage.get("stream_chunks") or 0),
        "stream_first_chunk_ms": int(usage.get("stream_first_chunk_ms") or 0),
        "stream_digest": str(usage.get("stream_digest") or ""),
    }
    finish_reason = str(usage.get("finish_reason") or "")
    if finish_reason:
        metadata["finish_reason"] = finish_reason
    return metadata


class OpenAICompatProvider:
    """Full-proposal provider over any OpenAI-compatible chat endpoint.

    The model proposes; the host still gates, executes and verifies. Presets
    (kimi, deepseek) subclass this with pinned knobs so their receipts and
    request shapes stay byte-compatible with their locked tests.
    """

    name = "openai-compat"

    def __init__(
        self,
        *,
        api_key: str,
        price: PriceSnapshot,
        model: str,
        base_url: str,
        label: str | None = None,
        timeout: float = 120.0,
        max_completion_tokens: int = 512,
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        min_call_interval_seconds: float = 0.0,
        completion_field: str = "max_completion_tokens",
        temperature_mode: str = "send-configured",
        json_mode: bool = True,
        require_https: bool = True,
        receipt_detail: str = "full",
        stream: bool = False,
        max_prompt_tokens: int | None = None,
        calibration_path: Path | None = None,
        issue_receipt: IssueReceipt | None = None,
        raw_sink: RawSink | None = None,
    ) -> None:
        self.label = label or self.name
        self.name = self.label  # the provider identity receipts carry
        self.base_url = base_url
        self.client = CompatClient(
            label=self.label,
            api_key=api_key,
            base_url=base_url,
            model=model,
            timeout=timeout,
            max_completion_tokens=max_completion_tokens,
            completion_field=completion_field,
            temperature_mode=temperature_mode,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            json_mode=json_mode,
            require_https=require_https,
            stream=stream,
        )
        self.model = model
        self.price = price
        self.max_completion_tokens = max_completion_tokens
        self.reasoning_effort = reasoning_effort
        self.temperature = temperature
        if min_call_interval_seconds < 0:
            raise ValueError("min_call_interval_seconds must be non-negative")
        self.min_call_interval_seconds = min_call_interval_seconds
        self.calibration = PromptCalibration.load(calibration_path)
        self.issue_receipt = issue_receipt
        self.raw_sink = raw_sink
        self.calibration_reports: list[dict[str, Any]] = []
        self.receipt_detail = receipt_detail
        #: Previous rendered request for cache observability. This is process/
        #: provider-local; it never enters the event chain as content.
        self._last_prompt_key: str | None = None
        #: Native function-calling schemas, attached by the runtime that owns
        #: the registry. Empty keeps the JSON-proposal contract.
        self.native_tool_schemas: list[dict[str, Any]] = []
        # Fixed pre-dispatch reservation (the deepseek preset contract):
        # reserved once from the configured prompt ceiling, not per prompt.
        self.max_prompt_tokens = max_prompt_tokens
        if max_prompt_tokens is not None:
            self.reserve_tokens = max_prompt_tokens + max_completion_tokens
            self.reserve_cost_microusd = _micro(
                max_prompt_tokens, price.input_microusd_per_mtok
            ) + _micro(max_completion_tokens, price.output_microusd_per_mtok)

    @classmethod
    def from_settings(
        cls,
        settings: CompatSettings,
        *,
        calibration_path: Path | None = None,
        issue_receipt: IssueReceipt | None = None,
        raw_sink: RawSink | None = None,
    ) -> "OpenAICompatProvider":
        return cls(
            api_key=settings.api_key,
            price=settings.price,
            model=settings.model,
            base_url=settings.base_url,
            label=settings.label,
            timeout=settings.timeout,
            max_completion_tokens=settings.max_completion_tokens,
            reasoning_effort=settings.reasoning_effort,
            temperature=settings.temperature,
            min_call_interval_seconds=settings.min_call_interval_seconds,
            completion_field=settings.completion_field,
            temperature_mode=settings.temperature_mode,
            json_mode=settings.json_mode,
            require_https=settings.require_https,
            receipt_detail=settings.receipt_detail,
            stream=settings.stream,
            calibration_path=calibration_path,
            issue_receipt=issue_receipt,
            raw_sink=raw_sink,
        )

    @property
    def price_snapshot(self) -> PriceSnapshot:
        return self.price

    def set_native_tools(self, tools: list[dict[str, Any]]) -> None:
        """Attach registry schemas; called once by the owning Harness."""
        self.native_tool_schemas = list(tools or [])

    def _tool_schema_tokens(self) -> int:
        if not self.native_tool_schemas:
            return 0
        chars = len(json.dumps(self.native_tool_schemas, ensure_ascii=False))
        return max(1, chars // 4)

    def context_capacity_request(self, context: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """Expose the proposal's actual message/tool projection for R2-A.

        No transport or model call. Frozen profiles are excluded by the host.
        """
        profile = prompt_profile_for(context)
        system, user = render_prompt(context)
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": user}]
        schemas = list(self.native_tool_schemas) if profile.native_tools else []
        completion = self._completion_budget(context) or self.client.max_completion_tokens
        return messages, schemas, completion

    def reserve(self, context: dict[str, Any]) -> tuple[int, int]:
        system, user = render_prompt(context)
        prompt_tokens = self.calibration.estimate(system, user) + self._tool_schema_tokens()
        completion = self._completion_budget(context) or self.max_completion_tokens
        return (
            prompt_tokens + completion,
            _micro(prompt_tokens, self.price.input_microusd_per_mtok)
            + _micro(completion, self.price.output_microusd_per_mtok),
        )

    def _completion_budget(self, context: dict[str, Any]) -> int | None:
        """One bounded budget increase for a reasoning-exhausted retry.

        DeepSeek's thinking mode rejects ``tool_choice=required``, so forcing a
        tool call is not a portable downgrade. The retry instead gets a larger
        completion ceiling for this call only; the default and the hard global
        budget are unchanged.
        """
        retry = context.get("retry_feedback") or {}
        if str(retry.get("code") or "") != "BUDGET_EXHAUSTED_REASONING":
            return None
        base = int(self.max_completion_tokens or 0)
        return min(131_072, max(65_536, base * 2))

    def complete(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        json_mode: bool | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """One raw auxiliary completion (memory policy head, judges).

        Deliberately outside the proposal contract: no plan parsing, no receipt
        issuance, no tool schema. The caller only needs the text and an
        attributable cost record, so the metadata mirrors the fields a receipt
        carries without pretending this call produced a proposal.

        ``reasoning_effort`` lets a bounded classification call opt out of the
        provider's chain-of-thought budget. The override is only sent when the
        provider is configured for reasoning at all, so a non-reasoning
        endpoint never receives an unknown field.
        """
        started = time.monotonic()
        content, usage, request_id = self.client.chat(
            system, user, max_completion_tokens=max_tokens,
            # Only reasoning-configured endpoints get the override; a plain
            # chat endpoint would reject the field.
            reasoning_effort=(reasoning_effort if self.reasoning_effort else None),
            json_mode=json_mode,
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        prompt_tokens, completion_tokens, total_tokens = _usage_tokens(usage)
        cached_tokens = _provider_cached_tokens(usage)
        return content, {
            "provider": self.label,
            "model": self.model,
            "request_id": request_id,
            "latency_ms": latency_ms,
            "max_completion_tokens": (
                max_tokens if max_tokens is not None
                else self.client.max_completion_tokens
            ),
            "usage_prompt_tokens": prompt_tokens,
            "usage_completion_tokens": completion_tokens,
            "usage_total_tokens": total_tokens,
            "cached_tokens": cached_tokens,
            # Basis points, not a float: this metadata is committed inside a
            # chain event and canonical_json rejects floats by design.
            "cache_hit_bp": (
                int(round(cached_tokens / prompt_tokens * 10_000))
                if prompt_tokens else 0
            ),
            "cost_microusd": self.price.cost(usage) if _has_usage(usage) else 0,
            "usage_missing": not _has_usage(usage),
            "transport_retries": int(usage.get("transport_retries") or 0),
            **_stream_metadata(usage),
        }

    def _pace(self) -> None:
        """Reserve a dispatch slot on the endpoint's shared rate limiter.

        This is transport rate shaping before the send, not a retry. The slot
        table is process-wide, so a chat answer that just used the same
        endpoint also counts; the first agent dispatch keeps its conservative
        full-interval wait when nobody has called yet.
        """
        wait = reserve_slot(
            pace_key(self.label, self.base_url),
            self.min_call_interval_seconds,
            first_call_waits=True,
        )
        if wait > 0:
            time.sleep(wait)

    def _steps_from_tool_calls(
        self,
        calls: list[dict[str, Any]],
        max_steps: int,
        request_id: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int, int]:
        """Map native ``tool_calls`` onto plan steps, preserving call order.

        A ``submit_plan`` call is not a step: it is the fast profile's plan
        proposal, converted into the JSON contract's ``additions`` entries so
        the existing host-side plan governance (validate → plan_steered →
        settle-by-identity) applies unchanged.

        A malformed arguments blob is a model failure the paid retry can fix, so
        it raises PROPOSAL_MALFORMED rather than executing a guessed call. Calls
        beyond the batch bound are dropped and counted; the loop cannot execute
        what the profile did not promise to execute.

        Integral floats in arguments are normalized to ints before the step is
        built (returned as the fourth value); fractional numbers raise. The
        normalization happens here, before any plan hash is taken.
        """
        steps: list[dict[str, Any]] = []
        additions: list[dict[str, Any]] = []
        dropped = 0
        normalized_numbers = 0
        for index, call in enumerate(calls):
            if not isinstance(call, dict):
                continue
            function = call.get("function") or {}
            name = str(function.get("name") or "").strip()
            raw_arguments = function.get("arguments")
            if isinstance(raw_arguments, str):
                try:
                    arguments = json.loads(raw_arguments) if raw_arguments.strip() else {}
                except ValueError as error:
                    raise AgentError(
                        "PROPOSAL_MALFORMED",
                        f"tool call arguments are not JSON: {raw_arguments[:120]!r}",
                        details={"raw_tool_calls": calls[:4], "request_id": request_id},
                    ) from error
            elif isinstance(raw_arguments, dict):
                arguments = dict(raw_arguments)
            else:
                arguments = {}
            try:
                arguments, count = normalize_json_numbers(arguments)
                normalized_numbers += count
            except NumberNormalizationError as error:
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    f"tool call {name or '<unnamed>'}: {error}",
                    details={"raw_tool_calls": calls[:4], "request_id": request_id},
                ) from error
            if not name:
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    "tool call is missing a function name",
                    details={"raw_tool_calls": calls[:4], "request_id": request_id},
                )
            if name == "submit_plan":
                additions.extend(self._additions_from_submit_plan(arguments, request_id))
                continue
            if len(steps) >= max_steps:
                dropped += 1
                continue
            call_id = str(call.get("id") or "")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", call_id):
                call_id = f"call-{index + 1}"
            steps.append({"id": call_id, "tool": name, "arguments": arguments})
        if not steps and not additions:
            raise AgentError(
                "PROPOSAL_MALFORMED",
                "native reply carried no usable tool calls",
                details={"raw_tool_calls": calls[:4], "request_id": request_id},
            )
        if additions:
            try:
                additions, count = normalize_json_numbers(additions)
                normalized_numbers += count
            except NumberNormalizationError as error:
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    f"submit_plan arguments: {error}",
                    details={"raw_tool_calls": calls[:4], "request_id": request_id},
                ) from error
        return steps, additions, dropped, normalized_numbers

    def _additions_from_submit_plan(
        self, arguments: dict[str, Any], request_id: str,
    ) -> list[dict[str, Any]]:
        """Convert one submit_plan call into plan-addition entries.

        ``done_when`` is host-generated (`done:<id>`): settlement for these
        todos is by tool identity, not by the predicate sentence, so asking the
        model to author one is friction without governance value.
        """
        todos = arguments.get("todos") if isinstance(arguments, dict) else None
        if not isinstance(todos, list) or not todos:
            raise AgentError(
                "PROPOSAL_MALFORMED",
                "submit_plan needs a non-empty todos list",
                details={"request_id": request_id},
            )
        if len(todos) > 8:
            raise AgentError(
                "PROPOSAL_MALFORMED",
                "submit_plan carries at most 8 todos",
                details={"request_id": request_id},
            )
        entries: list[dict[str, Any]] = []
        for index, raw in enumerate(todos):
            if not isinstance(raw, dict):
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    f"submit_plan todos[{index}] must be an object",
                    details={"request_id": request_id},
                )
            text = str(raw.get("text") or "").strip()
            tool = str(raw.get("tool") or "").strip()
            if not text or not tool:
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    f"submit_plan todos[{index}] needs non-empty text and tool",
                    details={"request_id": request_id},
                )
            todo_id = str(raw.get("id") or "")
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", todo_id):
                todo_id = f"m{index + 1}"
            todo_arguments = raw.get("arguments")
            entries.append({
                "id": todo_id,
                "text": text[:400],
                "tool": tool,
                "done_when": f"done:{todo_id}",
                "arguments": todo_arguments if isinstance(todo_arguments, dict) else {},
            })
        return entries

    def propose(self, context: dict[str, Any]) -> Proposal:
        profile = prompt_profile_for(context)
        system, user = render_prompt(context)
        chars = len(system) + len(user)
        reserved_prompt_tokens = self.calibration.estimate(system, user) + self._tool_schema_tokens()
        # Cache observability: compare the full rendered request against this
        # provider's previous request. Tool schemas are not included because
        # they are stable for the whole run; user/system drift is the risk.
        prompt_key = f"{system}\n\x1e{user}"
        prefix_stats = _prompt_prefix_stats(self._last_prompt_key, prompt_key)
        self._last_prompt_key = prompt_key
        use_native = bool(profile.native_tools and self.native_tool_schemas)
        self._pace()
        started = time.monotonic()
        tool_calls: list[dict[str, Any]] | None = None
        completion_override = self._completion_budget(context)
        if use_native:
            content, tool_calls, usage, request_id = self.client.chat_with_tools(
                system, user, tools=self.native_tool_schemas,
                max_completion_tokens=completion_override,
            )
        else:
            content, usage, request_id = self.client.chat(
                system, user, max_completion_tokens=completion_override,
            )
        latency_ms = int((time.monotonic() - started) * 1000)

        if self.raw_sink is not None:
            raw = {
                "round": context.get("round"),
                "provider": self.label,
                "model": self.model,
                "request_id": request_id,
                "content": content,
                "usage": dict(usage),
            }
            if tool_calls is not None:
                raw["tool_calls"] = tool_calls
            self.raw_sink(raw)

        dropped_tool_calls = 0
        normalized_numbers = 0
        if use_native:
            (
                steps, plan_additions, dropped_tool_calls,
                normalized_numbers,
            ) = self._steps_from_tool_calls(
                tool_calls or [], profile.max_steps, request_id,
            )
            data: dict[str, Any] = {"version": PLAN_VERSION, "steps": steps}
            if plan_additions:
                data["additions"] = plan_additions
        else:
            try:
                data = parse_proposal_text(content, max_steps=profile.max_steps)
                # A model writing 30.0 for an integer field said 30. Normalize
                # before validation so no float can reach canonical_json; a
                # fractional value raises and becomes a paid, retryable error.
                data, normalized_numbers = normalize_json_numbers(data)
            except ValueError as error:
                raise AgentError(
                    "PROPOSAL_MALFORMED",
                    f"{error}: {content[:120]!r}",
                    details={"raw_content": content, "request_id": request_id},
                ) from error

        prompt_tokens, _, total_tokens = _usage_tokens(usage)
        plan = build_proposal_plan(data)

        # Integer, never a ratio: receipt metadata is committed on-chain and
        # canonical_json rejects floats. Absent from the raw usage block means 0.
        transport_retries = int(usage.get("transport_retries") or 0)
        cached_tokens = _provider_cached_tokens(usage)
        metadata: dict[str, Any] = {
            "prompt_version": profile.version,
            "billing": "external",
            "provider_request_id": request_id,
            "price_as_of": self.price.as_of,
            "price_source": self.price.source,
            "native_tools": use_native,
            "completion_tokens_override": int(completion_override or 0),
            "transport_retries": transport_retries,
            **prefix_stats,
            **_stream_metadata(usage),
        }
        if _has_usage(usage):
            metadata.update({
                "usage_prompt_tokens": prompt_tokens,
                "cached_tokens": cached_tokens,
                # Basis points: receipt metadata is committed on-chain.
                "cache_hit_bp": int(round(
                    cached_tokens / prompt_tokens * 10_000
                )) if prompt_tokens else 0,
            })
        if dropped_tool_calls:
            metadata["dropped_tool_calls"] = dropped_tool_calls
        if normalized_numbers:
            metadata["normalized_numbers"] = normalized_numbers
        if self.receipt_detail == "full":
            metadata.update({
                "input_microusd_per_mtok": self.price.input_microusd_per_mtok,
                "output_microusd_per_mtok": self.price.output_microusd_per_mtok,
                "reasoning_effort": self.reasoning_effort,
                "temperature_bp": (
                    int(round(self.temperature * 10_000))
                    if self.temperature is not None else None
                ),
                "reserved_prompt_tokens": reserved_prompt_tokens,
                "cache_billing": self.price.billing,
                "raw_content": content,
            })
            calibration_report = self.calibration.record(
                chars=chars,
                reserved=reserved_prompt_tokens,
                actual=prompt_tokens,
            )
            self.calibration_reports.append(calibration_report)
            metadata["calibration"] = calibration_report
        if not _has_usage(usage):
            metadata["usage_missing"] = True

        receipt_ref = ""
        if self.issue_receipt is not None:
            intent = context.get("intent")
            if isinstance(intent, dict):
                receipt_ref = self.issue_receipt(
                    intent=intent,
                    plan=plan,
                    usage={
                        "provider": self.label,
                        "model": self.model,
                        "tokens": total_tokens,
                        "cost_microusd": self.price.cost(usage),
                        "request_id": request_id,
                        "transport_retries": transport_retries,
                    },
                )
                metadata["hmac_receipt_ref"] = receipt_ref

        return Proposal(
            plan=plan,
            provider=self.label,
            model=self.model,
            tokens=total_tokens,
            cost_microusd=self.price.cost(usage),
            latency_ms=latency_ms,
            todo_id=data.get("todo_id"),
            metadata=metadata,
            # The raw usage block travels with the proposal: only the budget
            # authority decides what it means. The proposal's own tokens/cost
            # keep their historical values for existing readers.
            # Raw facts only. Whether this is complete, partial or missing is
            # decided once, downstream, by the settlement authority.
            usage=dict(usage) if _has_usage(usage) else None,
            usage_missing=not _has_usage(usage),
        )
