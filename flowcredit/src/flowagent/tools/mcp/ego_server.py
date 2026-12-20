"""Flat-schema MCP adapter for ego lite's `ego-browser` CLI.

ego lite is a standalone Chromium browser whose agent interface is a JavaScript
API executed by ``ego-browser nodejs`` (a "round") plus a skill document. FCode
does not load agent skill directories; it imports typed tools through MCP.
This adapter exposes a small, flat subset of ego's TaskSpace API over
line-delimited MCP JSON-RPC, so FCode's existing bridge, gate, approval, budget
and evidence pipeline applies unchanged.

Read-only tools (``list_spaces`` / ``snapshot``) never change browser state.
``navigate`` / ``click`` / ``fill`` are consequential and act only in an
agent-owned TaskSpace; the host classifies them in ``mcp.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any, Callable, TextIO
from urllib.parse import urlsplit

__all__ = ["TOOLS", "handle_call", "main", "serve"]

_PROTOCOL_VERSION = "2024-11-05"
_MARKER = "__EGO_JSON__"
_DEFAULT_BINARY = "ego-browser"
_DEFAULT_TIMEOUT = 60.0
_MAX_SPACE = 120
_PAGE_LABEL = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_MAX_CHARS_MIN = 1000
_MAX_CHARS_MAX = 24000
_MAX_CHARS_DEFAULT = 8000

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "list_spaces",
        "description": (
            "List ego lite TaskSpaces (browser workspaces) with ownership and recent tab titles. "
            "Read-only. An agent-owned space is required for the other ego tools."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
    },
    {
        "name": "snapshot",
        "description": (
            "Read a compact accessibility-tree text snapshot of a page in an agent-owned ego lite "
            "TaskSpace. Read-only; does not click, fill, or navigate. Use scope=full_page for below-fold "
            "content; increase max_chars when the default snapshot is cut off."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "space": {"type": "string", "minLength": 1, "maxLength": _MAX_SPACE,
                          "description": "Exact TaskSpace name."},
                "page": {"type": "string", "minLength": 1, "maxLength": 32,
                         "pattern": _PAGE_LABEL.pattern,
                         "description": "Page label in the space (default p1)."},
                "scope": {"type": "string", "enum": ["viewport", "full_page"],
                          "description": "Snapshot scope (default viewport)."},
                "max_chars": {"type": "integer", "minimum": _MAX_CHARS_MIN,
                              "maximum": _MAX_CHARS_MAX,
                              "description": "Maximum snapshot characters returned (default 8000)."},
            },
            "required": ["space"],
        },
    },
    {
        "name": "navigate",
        "description": (
            "Open an http(s) URL in an agent-owned ego lite TaskSpace page and return a text snapshot. "
            "Creates the TaskSpace and its p1 page when the space does not exist yet. Consequential."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "space": {"type": "string", "minLength": 1, "maxLength": _MAX_SPACE,
                          "description": "TaskSpace name to create or reuse."},
                "url": {"type": "string", "minLength": 1, "maxLength": 2000,
                        "description": "Absolute http or https URL to open."},
                "page": {"type": "string", "minLength": 1, "maxLength": 32,
                         "pattern": _PAGE_LABEL.pattern,
                         "description": "Page label in the space (default p1)."},
                "max_chars": {"type": "integer", "minimum": _MAX_CHARS_MIN,
                              "maximum": _MAX_CHARS_MAX,
                              "description": "Maximum snapshot characters returned (default 6000)."},
            },
            "required": ["space", "url"],
        },
    },
    {
        "name": "click",
        "description": (
            "Click one element on a page in an agent-owned ego lite TaskSpace and return the resulting "
            "snapshot. Target forms: @ref from snapshot, text=..., CSS, loc=role:... etc. Consequential."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "space": {"type": "string", "minLength": 1, "maxLength": _MAX_SPACE,
                          "description": "TaskSpace name."},
                "target": {"type": "string", "minLength": 1, "maxLength": 512,
                           "description": "Element ref from a snapshot (@21) or a supported selector."},
                "page": {"type": "string", "minLength": 1, "maxLength": 32,
                         "pattern": _PAGE_LABEL.pattern,
                         "description": "Page label in the space (default p1)."},
                "max_chars": {"type": "integer", "minimum": _MAX_CHARS_MIN,
                              "maximum": _MAX_CHARS_MAX,
                              "description": "Maximum post-action snapshot characters (default 6000)."},
            },
            "required": ["space", "target"],
        },
    },
    {
        "name": "fill",
        "description": (
            "Fill an input, textarea or select on a page in an agent-owned ego lite TaskSpace and return "
            "the resulting snapshot. Consequential."
        ),
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "space": {"type": "string", "minLength": 1, "maxLength": _MAX_SPACE,
                          "description": "TaskSpace name."},
                "target": {"type": "string", "minLength": 1, "maxLength": 512,
                           "description": "Element ref from a snapshot (@21) or a supported selector."},
                "text": {"type": "string", "maxLength": 8000,
                         "description": "Text to enter (empty string clears the field)."},
                "page": {"type": "string", "minLength": 1, "maxLength": 32,
                         "pattern": _PAGE_LABEL.pattern,
                         "description": "Page label in the space (default p1)."},
                "max_chars": {"type": "integer", "minimum": _MAX_CHARS_MIN,
                              "maximum": _MAX_CHARS_MAX,
                              "description": "Maximum post-action snapshot characters (default 6000)."},
            },
            "required": ["space", "target", "text"],
        },
    },
)

_JS_PREAMBLE = r"""
const emit = (payload) => console.log("__EGO_JSON__" + JSON.stringify(payload));
const receiptSummary = (receipt) => {
  const out = {};
  if (receipt && typeof receipt === "object") {
    if (Array.isArray(receipt.popups)) {
      out.popups = receipt.popups.map((p) => ({ label: p.label, targetId: p.targetId }));
    }
    if (receipt.dialog) {
      out.dialog = { type: receipt.dialog.type || "", message: receipt.dialog.message || "" };
    }
  }
  return out;
};
async function findSpace(name) {
  const spaces = await listTaskSpaces();
  return (spaces || []).find((s) => s.name === name) || null;
}
async function spaceForRead(name) {
  const entry = await findSpace(name);
  if (!entry) throw new Error("no task space named " + JSON.stringify(name));
  if (entry.ownership !== "agent") {
    throw new Error("task space " + JSON.stringify(name) + " is not agent-controlled (ownership=" + String(entry.ownership) + ")");
  }
  return await useTaskSpace(name);
}
async function spaceForWrite(name) {
  const entry = await findSpace(name);
  if (!entry) return await createTaskSpace(name);
  if (entry.ownership === "agent") return await useTaskSpace(name);
  throw new Error("task space " + JSON.stringify(name) + " is not agent-controlled (ownership=" + String(entry.ownership) + ")");
}
async function pageFor(task, label) {
  const pages = await task.pages();
  if (!pages.some((p) => p.label === label)) {
    throw new Error("page " + JSON.stringify(label) + " is not open in this task space");
  }
  return task.page(label);
}
"""


class EgoToolError(Exception):
    """A user-visible, confirmed adapter/tool failure (MCP isError)."""


def _result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }


def _js(value: Any) -> str:
    """A JSON value embedded in the script as a safe JavaScript literal."""
    return json.dumps(value, ensure_ascii=True)


def _space_arg(arguments: dict[str, Any]) -> str:
    value = arguments.get("space")
    if not isinstance(value, str):
        raise EgoToolError("space must be a string")
    value = value.strip()
    if not value or len(value) > _MAX_SPACE:
        raise EgoToolError(f"space must be 1..{_MAX_SPACE} characters")
    if any(ord(ch) < 32 for ch in value):
        raise EgoToolError("space must not contain control characters")
    return value


def _page_arg(arguments: dict[str, Any]) -> str:
    value = arguments.get("page", "p1")
    if not isinstance(value, str) or not _PAGE_LABEL.match(value):
        raise EgoToolError("page must be a label such as p1 (letters, digits, _ or -)")
    return value


def _int_arg(arguments: dict[str, Any], key: str, default: int) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EgoToolError(f"{key} must be an integer")
    if not _MAX_CHARS_MIN <= value <= _MAX_CHARS_MAX:
        raise EgoToolError(f"{key} must be between {_MAX_CHARS_MIN} and {_MAX_CHARS_MAX}")
    return value


def _text_arg(arguments: dict[str, Any], key: str, *, maximum: int,
              allow_empty: bool = False) -> str:
    value = arguments.get(key)
    if not isinstance(value, str):
        raise EgoToolError(f"{key} must be a string")
    if not allow_empty and not value.strip():
        raise EgoToolError(f"{key} must not be empty")
    if len(value) > maximum:
        raise EgoToolError(f"{key} must be at most {maximum} characters")
    if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in value):
        raise EgoToolError(f"{key} contains control characters")
    return value


def _url_arg(arguments: dict[str, Any]) -> str:
    value = _text_arg(arguments, "url", maximum=2000)
    if any(ord(ch) < 32 for ch in value) or any(ch.isspace() for ch in value):
        raise EgoToolError("url must not contain whitespace or control characters")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https"):
        raise EgoToolError("url must use http or https")
    if not parsed.hostname or parsed.username or parsed.password:
        raise EgoToolError("url must have a host and must not contain credentials")
    return value


def _parse_marker(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        if line.startswith(_MARKER):
            try:
                value = json.loads(line[len(_MARKER):])
            except ValueError as error:
                raise EgoToolError(f"ego-browser returned invalid JSON: {error}") from error
            if isinstance(value, dict):
                return value
            raise EgoToolError("ego-browser returned a non-object JSON payload")
    return None


def _default_runner(script: str, *, binary: str, timeout: float) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            [binary, "nodejs", "-e", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(os.path.expanduser("~")),
            shell=False,
        )
    except FileNotFoundError as error:
        raise EgoToolError(
            f"ego-browser CLI not found: {binary!r}; install ego lite and finish its onboarding"
        ) from error
    except subprocess.TimeoutExpired as error:
        raise EgoToolError(f"ego-browser did not finish within {timeout:.0f}s") from error
    except OSError as error:
        raise EgoToolError(f"cannot launch ego-browser: {error}") from error
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise EgoToolError(
            f"ego-browser failed (exit {completed.returncode}): {detail[-1200:] or 'no output'}"
        )
    payload = _parse_marker(completed.stdout or "")
    if payload is None:
        # ego-browser's embedded Node runtime writes script console.log to
        # stderr; stdout may be empty. Parse both streams for our marker.
        payload = _parse_marker(completed.stderr or "")
    if payload is not None:
        return payload
    text = (completed.stdout or "").strip() or (completed.stderr or "").strip()
    if text:
        return {"text": text[-12000:]}
    raise EgoToolError("ego-browser returned no output")


def _format_page(payload: dict[str, Any], *, receipt: dict[str, Any] | None = None) -> str:
    lines = [
        f"space={payload.get('space', '')}",
        f"page={payload.get('page', '')}",
        f"url={payload.get('url', '')}",
        f"title={payload.get('title', '')}",
        f"truncated={'true' if payload.get('truncated') else 'false'}",
    ]
    if receipt is not None:
        lines.append("receipt=" + json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    if payload.get("snapshot_error"):
        lines.append("snapshot_error=" + str(payload["snapshot_error"])[:300])
    snapshot = str(payload.get("snapshot") or "")
    return "\n".join(lines) + "\n\n" + snapshot


_ALLOWED_ARGUMENTS = {
    "list_spaces": frozenset(),
    "snapshot": frozenset({"space", "page", "scope", "max_chars"}),
    "navigate": frozenset({"space", "url", "page", "max_chars"}),
    "click": frozenset({"space", "target", "page", "max_chars"}),
    "fill": frozenset({"space", "target", "text", "page", "max_chars"}),
}


def _script_for(name: str, arguments: dict[str, Any]) -> tuple[str, Callable[[dict[str, Any]], str]]:
    """Validate arguments and build one ego-browser round script + formatter."""
    if name not in _ALLOWED_ARGUMENTS:
        raise EgoToolError(f"unknown tool {name!r}")
    extra = sorted(set(arguments) - _ALLOWED_ARGUMENTS[name])
    if extra:
        raise EgoToolError(f"unknown argument(s): {', '.join(extra)}")
    if name == "list_spaces":
        script = _JS_PREAMBLE + "\nemit({spaces: (await listTaskSpaces()) || []});\n"
        return script, lambda payload: json.dumps(
            payload, ensure_ascii=False, indent=2, sort_keys=True
        )
    space = _space_arg(arguments)
    page = _page_arg(arguments)
    if name == "snapshot":
        scope = arguments.get("scope", "viewport")
        if scope not in ("viewport", "full_page"):
            raise EgoToolError("scope must be viewport or full_page")
        max_chars = _int_arg(arguments, "max_chars", _MAX_CHARS_DEFAULT)
        call = ("await page.snapshot({ scope: \"full_page\" })" if scope == "full_page"
                else "await page.snapshot()")
        script = (
            _JS_PREAMBLE
            + f"\nconst SPACE = {_js(space)};\nconst PAGE = {_js(page)};\n"
            + f"const MAX = {max_chars};\n"
            + "const task = await spaceForRead(SPACE);\n"
            + "const page = await pageFor(task, PAGE);\n"
            + f"const snap = String(({call}) || \"\");\n"
            + "emit({space: SPACE, page: PAGE, url: await page.url(), title: await page.title(), "
              "truncated: snap.length > MAX, snapshot: snap.slice(0, MAX)});\n"
        )
        return script, _format_page
    if name == "navigate":
        url = _url_arg(arguments)
        max_chars = _int_arg(arguments, "max_chars", 6000)
        script = (
            _JS_PREAMBLE
            + f"\nconst SPACE = {_js(space)};\nconst PAGE = {_js(page)};\n"
            + f"const URL = {_js(url)};\nconst MAX = {max_chars};\n"
            + "const task = await spaceForWrite(SPACE);\n"
            + "const page = await pageFor(task, PAGE);\n"
            + "await page.goto(URL);\n"
            + "const snap = String((await page.snapshot()) || \"\");\n"
            + "emit({space: SPACE, page: PAGE, url: await page.url(), title: await page.title(), "
              "truncated: snap.length > MAX, snapshot: snap.slice(0, MAX)});\n"
        )
        return script, _format_page
    if name in ("click", "fill"):
        target = _text_arg(arguments, "target", maximum=512)
        max_chars = _int_arg(arguments, "max_chars", 6000)
        if name == "fill":
            text = _text_arg(arguments, "text", maximum=8000, allow_empty=True)
            action = f"await page.fill({_js(target)}, {_js(text)})"
        else:
            action = f"await page.click({_js(target)})"
        script = (
            _JS_PREAMBLE
            + f"\nconst SPACE = {_js(space)};\nconst PAGE = {_js(page)};\nconst MAX = {max_chars};\n"
            + "const task = await spaceForWrite(SPACE);\n"
            + "const page = await pageFor(task, PAGE);\n"
            + f"const receipt = {action};\n"
            + "let snap = \"\"; let snapshotError = \"\";\n"
            + "try { snap = String((await page.snapshot()) || \"\"); } "
              "catch (error) { snapshotError = String((error && error.message) || error); }\n"
            + "emit({space: SPACE, page: PAGE, url: await page.url(), title: await page.title(), "
              "receipt: receiptSummary(receipt), truncated: snap.length > MAX, "
              "snapshot: snap.slice(0, MAX), snapshot_error: snapshotError});\n"
        )
        return script, lambda payload: _format_page(
            payload, receipt=payload.get("receipt") if isinstance(payload.get("receipt"), dict) else {}
        )
    raise EgoToolError(f"unknown tool {name!r}")


def handle_call(
    name: str,
    arguments: dict[str, Any],
    *,
    binary: str | None = None,
    timeout: float | None = None,
    runner: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one adapter call and return an MCP tool result."""
    if not isinstance(arguments, dict):
        return _result("ERROR: arguments must be an object", is_error=True)
    try:
        script, formatter = _script_for(name, arguments)
        if runner is None:
            resolved = os.environ.get("EGO_BROWSER_BIN", "").strip() or binary or _DEFAULT_BINARY
            effective_timeout = timeout if timeout is not None else _DEFAULT_TIMEOUT
            try:
                effective_timeout = float(
                    os.environ.get("EGO_MCP_TIMEOUT", "").strip() or effective_timeout
                )
            except ValueError:
                pass
            payload = _default_runner(script, binary=resolved, timeout=effective_timeout)
        else:
            payload = runner(script)
            if not isinstance(payload, dict):
                payload = {"text": str(payload)}
        if "spaces" in payload:
            return _result(formatter(payload))
        if "text" in payload and "snapshot" not in payload:
            return _result(str(payload["text"]))
        return _result(formatter(payload))
    except EgoToolError as error:
        return _result(f"ERROR: {error}", is_error=True)
    except Exception as error:  # noqa: BLE001 — surface a confirmed tool failure, never crash stdio
        return _result(f"ERROR: {type(error).__name__}: {error}", is_error=True)


def _write(stdout: TextIO, message: dict[str, Any]) -> None:
    stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    stdout.flush()


def serve(
    stdin: TextIO = sys.stdin,
    stdout: TextIO = sys.stdout,
    *,
    binary: str | None = None,
    timeout: float | None = None,
    runner: Callable[[str], dict[str, Any]] | None = None,
) -> int:
    """Line-delimited MCP JSON-RPC loop; stdout carries protocol only."""
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if not isinstance(request, dict):
            continue
        method = request.get("method")
        request_id = request.get("id")
        if method is None and request_id is None:
            continue
        if method == "initialize":
            _write(stdout, {
                "jsonrpc": "2.0", "id": request_id,
                "result": {
                    "protocolVersion": _PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ego-wrapper", "version": "1"},
                    "instructions": (
                        "Flat MCP adapter for ego lite. Read-only tools inspect agent-owned TaskSpaces; "
                        "navigate/click/fill act in them and should be host-approved."
                    ),
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _write(stdout, {
                "jsonrpc": "2.0", "id": request_id,
                "result": {"tools": list(TOOLS)},
            })
        elif method == "tools/call":
            params = request.get("params") if isinstance(request.get("params"), dict) else {}
            name = params.get("name")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if not isinstance(name, str):
                _write(stdout, {
                    "jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": "tools/call requires a tool name"},
                })
                continue
            _write(stdout, {
                "jsonrpc": "2.0", "id": request_id,
                "result": handle_call(name, arguments, binary=binary, timeout=timeout, runner=runner),
            })
        elif method == "ping":
            _write(stdout, {"jsonrpc": "2.0", "id": request_id, "result": {}})
        elif request_id is not None:
            _write(stdout, {
                "jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32601, "message": f"unknown method {method!r}"},
            })
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ego-browser", default=os.environ.get("EGO_BROWSER_BIN", _DEFAULT_BINARY))
    parser.add_argument("--timeout", type=float, default=_DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)
    return serve(binary=args.ego_browser, timeout=args.timeout)


if __name__ == "__main__":
    raise SystemExit(main())
