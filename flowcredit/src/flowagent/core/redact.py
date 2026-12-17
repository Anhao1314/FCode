"""Credential withholding on tool output, applied where every loop meets.

Three loops call tools — Work (``Harness``), Chat and the read batch — and all
of them end in :meth:`ToolRegistry.observe <flowagent.tools.registry.ToolRegistry.observe>`.
Withholding happens there, *before* ``Observation.result_hash`` is computed:
what the chain stores, what the hash covers, what the model is shown and what
the UI renders are one and the same text. Verification is unaffected — it
still proves the stored bytes were not altered afterwards — and history is
never rewritten: only new observations pass through here.

What counts as a credential:

* **Known values** — the runtime's own credential values: the provider keys it
  was configured with, learned from its settings file (:func:`configure`) and
  from the environment. Matched exactly, so they carry no false positives.
* **Credential-shaped lines** — tokens in well-known provider formats, private
  key blocks, URLs with an embedded password, and ``NAME=…`` secret
  assignments. A heuristic: it errs toward leaving ordinary code alone.

Two outcomes, chosen so the evidence stays truthful:

* free-form output (command output, fetched text, MCP results): each affected
  line is replaced by :data:`MARKER`; everything else is untouched;
* a result that carries a digest *of its own content* (``content`` +
  ``sha256``) is never rewritten — that would turn its digest into a false
  statement. If it contains a known credential the call is refused instead
  (``TOOL_OUTPUT_WITHHELD``); third-party text in it is left as the file has it.

This is output hygiene, not an isolation boundary: a tool that can read a
file can still exfiltrate a third-party secret in shapes nobody anticipated.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Iterable

from .contracts import AgentError

__all__ = [
    "MARKER",
    "configure",
    "known_secret_values",
    "redact_error",
    "redact_result",
    "register_secret_values",
    "reset",
    "withhold",
]

#: Replaces every withheld line. Says what happened without saying what it was.
MARKER = "[withheld: credential-like content]"
#: Shorter values are too likely to be ordinary words to treat as secrets.
MIN_SECRET_LEN = 8

_lock = threading.Lock()
_registered: set[str] = set()
_settings_path: Path | None = None
_settings_cache: tuple[tuple[int, int], frozenset[str]] | None = None

#: Environment variables that are credentials by name. Used only to learn the
#: runtime's *own* keys for exact matching — the environment handed to tool
#: processes is decided by an allowlist elsewhere, never by this pattern.
_ENV_SECRET_NAME = re.compile(
    r"(?:^|_)(?:API_?KEY|ACCESS_?KEY|SECRET(?:_?KEY)?|TOKEN|PASSWORD|PASSWD|CREDENTIALS?)$",
    re.I,
)
#: …except when the name says the value is a locator rather than the secret.
_ENV_LOCATOR_SUFFIX = re.compile(
    r"(?:_FILE|_PATH|_NAME|_DIR|_ENV|_URL|_CMD|_SET|_TYPE|_ALG|_HEADER|_VERSION)$", re.I
)

# A cheap "is there anything worth a closer look?" before the real patterns run.
_PREFILTER = re.compile(
    r"(?i:sk-|eyj|akia|gh[pousr]_|github_pat_|xox|aiza|_live_|-----begin|bearer|://"
    r"|key|token|secret|password|passwd|credential)"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_TOKEN_SHAPES = re.compile(
    r"\bsk-[A-Za-z0-9_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|\bAKIA[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{22,}"
    r"|\bxox[baprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{35}"
    r"|\b[sr]k_live_[A-Za-z0-9]{16,}"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]{20,}"
)
_URL_WITH_PASSWORD = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@", re.I)
#: ``NAME=value`` in an env file or an ``export`` line (uppercase name only:
#: lower-case ``name=value`` is how ordinary code and config look).
_ENV_ASSIGNMENT = re.compile(r"\b(?P<name>[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS)[A-Z0-9_]*)=(?P<value>[^\s\"']{8,})")
#: ``secret: "…"``, ``api_key = '…'`` — a quoted value made of token characters.
_QUOTED_ASSIGNMENT = re.compile(
    r"(?i:\b(?:api[_-]?key|secret(?:[_-]?key)?|access[_-]?token|auth[_-]?token|client[_-]?secret"
    r"|password|passwd|private[_-]?key)\s*[:=]\s*[\"'][A-Za-z0-9+/=_.\-]{16,}[\"'])"
)


# ------------------------------------------------------------------ registry

def reset() -> None:
    """Forget every known secret and the settings path (tests, reconfiguration)."""
    global _settings_cache, _settings_path
    with _lock:
        _registered.clear()
        _settings_cache = None
        _settings_path = None


def configure(settings_path: Path | str | None) -> None:
    """Name the runtime's settings file; its credential values become known secrets.

    The file is read lazily and re-read when it changes. Values are held in
    memory for matching only — never logged, never returned by any API here.
    """
    global _settings_cache, _settings_path
    with _lock:
        _settings_cache = None
        _settings_path = Path(settings_path) if settings_path else None


def register_secret_values(values: Iterable[str]) -> None:
    """Learn credential values explicitly (a provider built at runtime, a test)."""
    with _lock:
        _registered.update(value for value in values if isinstance(value, str))


def _env_secrets() -> list[str]:
    found = []
    for name, value in os.environ.items():
        if not _ENV_SECRET_NAME.search(name) or _ENV_LOCATOR_SUFFIX.search(name):
            continue
        if len(value) < MIN_SECRET_LEN or value.startswith(("/", "~", "file:")):
            continue
        found.append(value)
    return found


def _file_secrets(path: Path) -> list[str]:
    global _settings_cache
    try:
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return []
    if _settings_cache is not None and _settings_cache[0] == stamp:
        return list(_settings_cache[1])
    values: set[str] = set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        blocks = [block for block in (data.get("providers") or {}).values() if isinstance(block, dict)]
        if isinstance(data.get("vision"), dict):
            blocks.append(data["vision"])
        for block in blocks:
            key = str(block.get("api_key") or "")
            if len(key) >= MIN_SECRET_LEN:
                values.add(key)
    _settings_cache = (stamp, frozenset(values))
    return list(values)


def known_secret_values() -> frozenset[str]:
    """The runtime's own credential values: registered, env-sourced, settings-file."""
    with _lock:
        registered = frozenset(_registered)
        path = _settings_path
    values = set(registered)
    values.update(_env_secrets())
    if path is not None:
        values.update(_file_secrets(path))
    return frozenset(values)


# --------------------------------------------------------------- withholding

def _line_holds_credential(line: str, known: frozenset[str]) -> bool:
    if any(secret in line for secret in known):
        return True
    if (_PRIVATE_KEY.search(line) or _TOKEN_SHAPES.search(line)
            or _URL_WITH_PASSWORD.search(line) or _QUOTED_ASSIGNMENT.search(line)):
        return True
    for match in _ENV_ASSIGNMENT.finditer(line):
        if not _ENV_LOCATOR_SUFFIX.search(match.group("name")):
            return True
    return False


def withhold(text: str, known: frozenset[str] | None = None) -> tuple[str, int]:
    """``(text, number_of_withheld_lines)``. Unaffected text comes back as is."""
    if len(text) < MIN_SECRET_LEN:
        return text, 0
    known = known_secret_values() if known is None else known
    if not any(secret in text for secret in known) and not _PREFILTER.search(text):
        return text, 0
    kept: list[str] = []
    withheld = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        if _line_holds_credential(body, known):
            kept.append(MARKER + ending)
            withheld += 1
        else:
            kept.append(line)
    return "".join(kept), withheld


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings(item)]
    return []


def _rewrite(value: Any, known: frozenset[str]) -> tuple[Any, int]:
    """Copy ``value`` with credentials withheld; unchanged branches are shared."""
    if isinstance(value, str):
        return withhold(value, known)
    if isinstance(value, dict):
        total = 0
        copy = dict(value)
        for key, item in value.items():
            copy[key], count = _rewrite(item, known)
            total += count
        return (copy if total else value), total
    if isinstance(value, (list, tuple)):
        total = 0
        copy = [_rewrite(item, known) for item in value]
        total = sum(count for _item, count in copy)
        if not total:
            return value, 0
        rebuilt = [item for item, _count in copy]
        return (tuple(rebuilt) if isinstance(value, tuple) else rebuilt), total
    return value, 0


def redact_result(result: Any) -> tuple[Any, int]:
    """``(result, number_of_withheld_lines)``; refuses a digest-covered leak.

    ``AgentError`` ``TOOL_OUTPUT_WITHHELD`` when a result that carries a digest
    of its own content contains one of the runtime's known credentials.
    """
    known = known_secret_values()
    if (isinstance(result, dict) and isinstance(result.get("content"), str)
            and "sha256" in result):
        if any(secret in text for text in _strings(result) for secret in known):
            raise AgentError(
                "TOOL_OUTPUT_WITHHELD",
                "the output contained one of the runtime's own credentials; "
                "the call was not recorded and nothing from it was kept",
            )
        return result, 0
    return _rewrite(result, known)


def redact_error(error: AgentError) -> AgentError:
    """The same error with credentials withheld from its message and details.

    A new object: the caller must raise it ``from None`` so the original —
    secret included — is not chained into a traceback.
    """
    known = known_secret_values()
    message, first = withhold(error.message, known)
    details, second = _rewrite(error.details, known)
    if not (first or second):
        return error
    return AgentError(error.code, message, retryable=error.retryable,
                      details=details if isinstance(details, dict) else {})
