"""Bounded tool-result helpers: source limits plus a persistence safety net.

Tools still enforce their own domain limits (entry counts, file size, time,
output caps). This module is the last host-side guard before an observation is
hashed and written to the event chain/trace: an unexpectedly huge handler
result is converted into a bounded, honest preview instead of a 27 MB SQLite
payload. Full artifacts remain reachable through bounded queries/read ranges.
"""

from __future__ import annotations

import json
from typing import Any

__all__ = [
    "MAX_TOOL_RESULT_CHARS",
    "MAX_TOOL_PREVIEW_CHARS",
    "bound_result",
    "estimate_json_chars",
    "json_preview",
]

#: A single tool observation above this size is replaced by a bounded preview.
MAX_TOOL_RESULT_CHARS = 160_000
#: Size of the stored preview once the cap is crossed.
MAX_TOOL_PREVIEW_CHARS = 16_000


def estimate_json_chars(value: Any, limit: int = MAX_TOOL_RESULT_CHARS) -> int:
    """Return a cheap upper bound on the JSON text length, capped at limit+1.

    Stops as soon as the budget is exceeded so a huge nested structure is not
    serialized just to discover it is huge.
    """
    budget = max(0, int(limit))

    def walk(item: Any, depth: int) -> int:
        if depth > 16:
            return budget + 1
        if item is None:
            return 4
        if isinstance(item, bool):
            return 5
        if isinstance(item, (int,)):
            return len(str(item))
        if isinstance(item, float):
            return len(repr(item))
        if isinstance(item, str):
            # Escapes can make a string longer; a 2x allowance avoids
            # underestimating control-heavy content.
            return len(item) + 2 + item.count("\\") + item.count('"')
        if isinstance(item, (list, tuple)):
            total = 2
            for child in item:
                total += walk(child, depth + 1) + 1
                if total > budget:
                    return budget + 1
            return total
        if isinstance(item, dict):
            total = 2
            for key, child in item.items():
                total += walk(str(key), depth + 1) + walk(child, depth + 1) + 2
                if total > budget:
                    return budget + 1
            return total
        return len(str(item)) + 2

    return min(walk(value, 0), budget + 1)


def _shrink(value: Any, *, depth: int = 0, string_cap: int = 2000) -> Any:
    """Produce a compact, JSON-safe projection for the fallback preview."""
    if depth > 5:
        return "…"
    if value is None or isinstance(value, (bool, int, float)):
        return value if not isinstance(value, float) else str(value)
    if isinstance(value, str):
        return value if len(value) <= string_cap else value[:string_cap] + f"…[+{len(value)-string_cap}]"
    if isinstance(value, (list, tuple)):
        items = [_shrink(item, depth=depth + 1, string_cap=string_cap) for item in list(value)[:50]]
        if len(value) > 50:
            items.append(f"…[+{len(value)-50} items]")
        return items
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        items = list(value.items())
        for key, child in items[:60]:
            out[str(key)[:120]] = _shrink(child, depth=depth + 1, string_cap=string_cap)
        if len(items) > 60:
            out["…"] = f"+{len(items)-60} keys omitted"
        return out
    return str(value)[:500]


def json_preview(value: Any, limit: int) -> tuple[str, int, bool]:
    """Return ``(text, observed_chars, truncated)`` bounded to ~limit chars."""
    ceiling = max(1, int(limit))
    estimated = estimate_json_chars(value, ceiling)
    if estimated <= ceiling:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
        if len(text) <= ceiling:
            return text, len(text), False
    # Large result: serialize a shrunk structure first, then cap the final text.
    # The per-string cap follows the requested ceiling so a single oversized
    # field fills the preview budget instead of collapsing to a short stub.
    try:
        shrunk = _shrink(value, string_cap=ceiling)
        text = json.dumps(shrunk, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(_shrink(value, string_cap=ceiling))
    truncated = True
    if len(text) > ceiling:
        text = text[:ceiling]
    return text, max(ceiling, len(text)), truncated


def bound_result(
    result: dict[str, Any],
    *,
    max_chars: int = MAX_TOOL_RESULT_CHARS,
    preview_chars: int = MAX_TOOL_PREVIEW_CHARS,
) -> tuple[dict[str, Any], bool]:
    """Bound an observation result; return ``(result, was_truncated)``."""
    if not isinstance(result, dict):
        result = {"value": result}
    if estimate_json_chars(result, max_chars) <= max_chars:
        return result, False
    text, original_at_least, _ = json_preview(result, preview_chars)
    bounded: dict[str, Any] = {
        "truncated": True,
        "original_chars_at_least": int(original_at_least),
        "preview": text,
        "note": (
            "tool result exceeded the host result limit; the full value is not "
            "embedded. Use a narrower tool query or read_file with offset/limit."
        ),
    }
    # Keep a small identity/evidence pointer when the result had one.
    path = result.get("path")
    if isinstance(path, str) and path:
        bounded["path"] = path[:500]
    artifact = result.get("artifact")
    if isinstance(artifact, dict) and isinstance(artifact.get("path"), str):
        bounded["artifact"] = {
            "path": artifact["path"][:500],
            "sha256": str(artifact.get("sha256") or "")[:64],
        }
    return bounded, True
