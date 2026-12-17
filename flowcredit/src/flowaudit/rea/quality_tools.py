"""Optional external quality facts for the VIBE rules.

The native scanner in :mod:`flowaudit.rea.vibe` is deliberately dependency-free
and Python-heavy. This module adds *optional* multi-language facts from three
well-scoped tools:

* ``lizard``: function length, cyclomatic complexity and cognitive complexity
  for languages our AST path does not parse;
* ``jscpd``: token-level copy/paste clones across files and languages;
* ``ast-grep``: structural rules for patterns that are awkward to match with
  line regexes (empty catches, placeholder throws).

They are **fact collectors, never judges**. Every adapter runs as a separate
process against the pinned target copy, records its version and exit status,
and returns bounded file/line/metric rows. The rule engine and the host oracle
still decide whether a fact is a finding. A missing binary is reported as
``unavailable`` and never converted into a clean result.

Licenses (verified upstream): lizard is MIT-style, jscpd is MIT, ast-grep is
MIT. They are optional CLIs; the base runtime remains standard-library only.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

__all__ = [
    "scan_external_quality",
    "merge_external_facts",
    "neutralize_external_facts",
]

#: Explicit binary overrides. A path is better than PATH lookup for an audit
#: because the same target must be scanned by the same tool build.
TOOL_ENV = {
    "lizard": "FCODE_LIZARD_BIN",
    "jscpd": "FCODE_JSCPD_BIN",
    "ast_grep": "FCODE_AST_GREP_BIN",
}
DEFAULT_AST_GREP_CONFIG = (
    Path(__file__).resolve().parents[3] / "audit-rules" / "ast-grep" / "sgconfig.yml"
)

MAX_ROWS = 50
MAX_TIMEOUT_SECONDS = 120
MAX_STDOUT_BYTES = 8 * 1024 * 1024
_TEST_MARKERS = ("test_", "_test.", ".test.", ".spec.", "test-", "/tests/", "/test/")
_SOURCE_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".java", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".kts", ".scala",
    ".vue", ".svelte", ".astro",
}
_LANGUAGE_BY_SUFFIX = {
    ".py": "python", ".js": "javascript", ".jsx": "jsx", ".ts": "typescript",
    ".tsx": "tsx", ".mjs": "javascript", ".cjs": "javascript",
    ".java": "java", ".cs": "csharp", ".c": "c", ".cc": "cpp",
    ".cpp": "cpp", ".h": "c", ".hpp": "cpp", ".go": "go", ".rs": "rust",
    ".rb": "ruby", ".php": "php", ".swift": "swift", ".kt": "kotlin",
    ".kts": "kotlin", ".scala": "scala", ".vue": "vue",
    ".svelte": "svelte", ".astro": "astro",
}
_JSCPD_FORMATS = (
    "python,javascript,typescript,tsx,jsx,java,go,rust,csharp,cpp,c,"
    "kotlin,scala,swift,ruby,php,vue,svelte,astro"
)
_JSCPD_IGNORE = (
    "**/node_modules/**,**/.git/**,**/dist/**,**/build/**,"
    "**/vendor/**,**/.venv/**,**/__pycache__/**"
)


def _text(value: Any, limit: int = 300) -> str:
    return str(value or "")[:limit]


def _relative(path: str, root: Path) -> str:
    candidate = Path(path)
    try:
        resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
        return resolved.relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return candidate.as_posix().lstrip("./")


def _is_test(relative: str) -> bool:
    lowered = relative.lower()
    return any(marker in lowered for marker in _TEST_MARKERS)


def _language(relative: str) -> str:
    return _LANGUAGE_BY_SUFFIX.get(Path(relative).suffix.lower(), "")


def _command_for(name: str, env: Mapping[str, str]) -> list[str]:
    explicit = str(env.get(TOOL_ENV[name], "")).strip()
    if explicit:
        return [explicit]
    search_path = str(env.get("PATH", os.environ.get("PATH", "")))
    if name == "lizard":
        found = shutil.which("lizard", path=search_path)
        if found:
            return [found]
        # The governance process may run from a venv where lizard is a module
        # but has no console-script on PATH.
        if importlib.util.find_spec("lizard") is not None:
            return [sys.executable, "-m", "lizard"]
        return []
    if name == "ast_grep":
        for candidate in ("ast-grep", "sg"):
            found = shutil.which(candidate, path=search_path)
            if found:
                return [found]
        return []
    found = shutil.which(name, path=search_path)
    return [found] if found else []


def _run(command: list[str], *, cwd: Path, timeout: int = MAX_TIMEOUT_SECONDS) -> dict[str, Any]:
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {
            "status": "failed",
            "reason": _text(error, 300),
            "duration_ms": int(round((time.monotonic() - started) * 1000)),
            "stdout": "",
        }
    duration = int(round((time.monotonic() - started) * 1000))
    stdout = completed.stdout or ""
    if len(stdout) > MAX_STDOUT_BYTES:
        stdout = stdout[:MAX_STDOUT_BYTES]
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        return {
            "status": "failed",
            "reason": _text(detail[-1] if detail else f"exit {completed.returncode}", 300),
            "duration_ms": duration,
            "stdout": stdout,
        }
    return {"status": "executed", "reason": "", "duration_ms": duration, "stdout": stdout}


def _version(command: list[str], cwd: Path) -> str:
    if not command:
        return ""
    try:
        completed = subprocess.run(
            [*command, "--version"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    line = (completed.stdout or completed.stderr or "").strip().splitlines()
    return _text(line[0] if line else "", 80)


def _tool(name: str, command: list[str], cwd: Path, result: dict[str, Any], **facts: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": name,
        "status": result.get("status", "failed"),
        "version": _version(command, cwd) if command else "",
        "reason": _text(result.get("reason", ""), 300),
        "duration_ms": int(result.get("duration_ms") or 0),
    }
    if out["status"] == "executed":
        out.update(facts)
    return out


def _unavailable(name: str, reason: str) -> dict[str, Any]:
    return {
        "name": name,
        "status": "unavailable",
        "version": "",
        "reason": _text(reason, 300),
        "duration_ms": 0,
    }


def _lizard(root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    command = _command_for("lizard", env)
    if not command:
        return _unavailable("lizard", f"{TOOL_ENV['lizard']} is unset and lizard is not on PATH")
    result = _run(
        [
            *command,
            "-Ecognitive",
            "--csv",
            "-x", "./.git/*",
            "-x", "./node_modules/*",
            "-x", "./dist/*",
            "-x", "./build/*",
            "-x", "./vendor/*",
            "-x", "./.venv/*",
            str(root),
        ],
        cwd=root,
    )
    if result["status"] != "executed":
        return _tool("lizard", command, root, result)

    complex_rows: list[dict[str, Any]] = []
    god_rows: list[dict[str, Any]] = []
    scanned = 0
    for row in csv.reader(io.StringIO(result["stdout"])):
        if len(row) < 11:
            continue
        try:
            nloc = int(row[0])
            ccn = int(row[1])
            tokens = int(row[2])
            params = int(row[3])
            length = int(row[4])
            start_line = int(row[9])
        except (TypeError, ValueError):
            continue
        relative = _relative(row[6], root)
        if not relative or _is_test(relative):
            continue
        if Path(relative).suffix.lower() == ".py":
            # The native AST scanner owns Python; lizard is for the gap.
            continue
        scanned += 1
        cognitive = 0
        if len(row) > 11:
            try:
                cognitive = int(row[11])
            except (TypeError, ValueError):
                cognitive = 0
        fact = {
            "path": relative,
            "function": _text(row[7], 160),
            "line": start_line,
            "length": length,
            "ccn": ccn,
            "cognitive": cognitive,
            "params": params,
            "tokens": tokens,
            "nloc": nloc,
            "language": _language(relative),
            "source": "lizard",
        }
        if ccn > 15 or cognitive > 15:
            complex_rows.append(fact)
        if length > 80:
            god_rows.append(fact)
    complex_rows.sort(key=lambda item: (-item["ccn"], -item["length"], item["path"], item["line"]))
    god_rows.sort(key=lambda item: (-item["length"], item["path"], item["line"]))
    return _tool(
        "lizard", command, root, result,
        functions_scanned=scanned,
        complex_functions=complex_rows[:MAX_ROWS],
        god_functions=god_rows[:MAX_ROWS],
        truncated=(len(complex_rows) > MAX_ROWS or len(god_rows) > MAX_ROWS),
    )


def _jscpd(root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    command = _command_for("jscpd", env)
    if not command:
        return _unavailable("jscpd", f"{TOOL_ENV['jscpd']} is unset and jscpd is not on PATH")
    with tempfile.TemporaryDirectory(prefix="fcode-jscpd-") as tmp:
        result = _run(
            [
                *command,
                "--reporters", "json",
                "--output", tmp,
                "--silent",
                "--min-tokens", "50",
                "--min-lines", "6",
                "--max-size", "512kb",
                "--format", _JSCPD_FORMATS,
                "--ignore", _JSCPD_IGNORE,
                str(root),
            ],
            cwd=root,
        )
        report_path = Path(tmp) / "jscpd-report.json"
        if result["status"] != "executed":
            return _tool("jscpd", command, root, result)
        if not report_path.is_file():
            result = {**result, "status": "failed", "reason": "jscpd produced no JSON report"}
            return _tool("jscpd", command, root, result)
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            result = {**result, "status": "failed", "reason": f"jscpd JSON unreadable: {error}"}
            return _tool("jscpd", command, root, result)

    clones = []
    for item in report.get("duplicates") or []:
        if not isinstance(item, dict):
            continue
        first = item.get("firstFile") or {}
        second = item.get("secondFile") or {}
        path_a = _relative(str(first.get("name") or ""), root)
        path_b = _relative(str(second.get("name") or ""), root)
        if not path_a or not path_b:
            continue
        if _is_test(path_a) or _is_test(path_b):
            continue
        try:
            lines = int(item.get("lines") or 0)
            tokens = int(item.get("tokens") or 0)
            start_a = int(first.get("start") or 0)
            start_b = int(second.get("start") or 0)
            end_a = int(first.get("end") or 0)
            end_b = int(second.get("end") or 0)
        except (TypeError, ValueError):
            continue
        if lines < 6 or tokens < 50:
            continue
        clones.append({
            "path_a": path_a,
            "start_a": start_a,
            "end_a": end_a,
            "path_b": path_b,
            "start_b": start_b,
            "end_b": end_b,
            "lines": lines,
            "tokens": tokens,
            "format": _text(item.get("format"), 40),
            "kind": _text(item.get("kind"), 40),
            "source": "jscpd",
        })
    clones.sort(key=lambda item: (-item["lines"], -item["tokens"], item["path_a"], item["start_a"]))
    stats = ((report.get("statistics") or {}).get("total") or {})
    percentage = 0
    try:
        percentage = int(round(float(stats.get("percentage") or 0) * 100))
    except (TypeError, ValueError):
        percentage = 0
    return _tool(
        "jscpd", command, root, result,
        clones=clones[:MAX_ROWS],
        total_clones=int(stats.get("clones") or len(clones)),
        duplicated_lines=int(stats.get("duplicatedLines") or 0),
        duplicated_tokens=int(stats.get("duplicatedTokens") or 0),
        total_lines=int(stats.get("lines") or 0),
        total_tokens=int(stats.get("tokens") or 0),
        percentage_bp=max(0, min(10000, percentage)),
        truncated=len(clones) > MAX_ROWS,
    )


def _ast_grep(root: Path, env: Mapping[str, str], config: Path) -> dict[str, Any]:
    command = _command_for("ast_grep", env)
    if not command:
        return _unavailable("ast_grep", f"{TOOL_ENV['ast_grep']} is unset and ast-grep is not on PATH")
    if not config.is_file():
        return _unavailable("ast_grep", f"ast-grep config not found: {config}")
    result = _run(
        [*command, "scan", "-c", str(config), "--json", str(root)],
        cwd=root,
    )
    if result["status"] != "executed":
        return _tool("ast_grep", command, root, result)
    try:
        matches = json.loads(result["stdout"] or "[]")
    except ValueError as error:
        result = {**result, "status": "failed", "reason": f"ast-grep JSON unreadable: {error}"}
        return _tool("ast_grep", command, root, result)

    silent: list[dict[str, Any]] = []
    placeholders: list[dict[str, Any]] = []
    for match in matches if isinstance(matches, list) else []:
        if not isinstance(match, dict):
            continue
        path = _relative(str(match.get("file") or ""), root)
        rule = _text(match.get("ruleId"), 120)
        if not path or not rule or _is_test(path):
            continue
        try:
            line = int((match.get("range") or {}).get("start", {}).get("line") or 0) + 1
        except (TypeError, ValueError):
            continue
        row = {
            "path": path,
            "line": line,
            "rule": rule,
            "message": _text(match.get("message"), 200),
            "severity": _text(match.get("severity"), 20),
            "source": "ast-grep",
        }
        if rule.startswith("vibe-silent-catch"):
            silent.append(row)
        elif rule.startswith("vibe-placeholder"):
            placeholders.append({
                **row,
                "name": "placeholder-throw",
            })
    silent.sort(key=lambda item: (item["path"], item["line"], item["rule"]))
    placeholders.sort(key=lambda item: (item["path"], item["line"], item["rule"]))
    return _tool(
        "ast_grep", command, root, result,
        silent_catches=silent[:MAX_ROWS],
        placeholder_stubs=placeholders[:MAX_ROWS],
        matches=len(silent) + len(placeholders),
        truncated=(len(silent) > MAX_ROWS or len(placeholders) > MAX_ROWS),
    )


def scan_external_quality(
    root: str | Path,
    *,
    env: Mapping[str, str] | None = None,
    ast_grep_config: str | Path | None = None,
) -> dict[str, Any]:
    """Run optional external collectors and return bounded facts.

    ``env`` is injectable for tests; production reads ``os.environ``. Every
    collector returns a status even when the binary is absent, so callers can
    publish a coverage gap instead of a silent zero.
    """
    root_path = Path(root).resolve()
    source = dict(os.environ if env is None else env)
    config = Path(ast_grep_config).resolve() if ast_grep_config else DEFAULT_AST_GREP_CONFIG
    tools = {
        "lizard": _lizard(root_path, source),
        "jscpd": _jscpd(root_path, source),
        "ast_grep": _ast_grep(root_path, source, config),
    }
    return {
        "tools": [
            {key: tool.get(key) for key in ("name", "status", "version", "reason", "duration_ms")}
            for tool in tools.values()
        ],
        **tools,
    }


def _append_unique(rows: list[dict[str, Any]], row: dict[str, Any], key: tuple) -> None:
    if not any(tuple(item.get(field) for field in key) == tuple(row.get(field) for field in key)
               for item in rows):
        rows.append(dict(row))


def merge_external_facts(
    vibe_facts: dict[str, Any],
    external: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Merge external facts into the native VIBE facts and return host extras.

    Ast-grep supplements the existing ``placeholder_stubs`` and
    ``silent_catches`` groups so existing rules stay the single source of
    truth. Lizard and jscpd get their own top-level host surfaces, which makes
    a missing tool resolve to ``not_applicable`` in rule coverage instead of a
    fake clean ``executed`` result.
    """
    external = external or {}
    vibe_facts["external_tools"] = list(external.get("tools") or [])
    extras: dict[str, Any] = {}
    for key in ("lizard", "jscpd", "ast_grep"):
        tool = external.get(key)
        if isinstance(tool, dict) and tool.get("status") == "executed":
            extras[key] = tool

    ast_grep = extras.get("ast_grep") or {}
    for row in ast_grep.get("placeholder_stubs") or []:
        if not isinstance(row, dict):
            continue
        _append_unique(
            vibe_facts.setdefault("placeholder_stubs", []),
            row,
            ("path", "line", "name"),
        )
    for row in ast_grep.get("silent_catches") or []:
        if not isinstance(row, dict):
            continue
        _append_unique(
            vibe_facts.setdefault("silent_catches", []),
            {
                "path": row.get("path"),
                "line": row.get("line"),
                "source": "ast-grep",
            },
            ("path", "line", "source"),
        )
    return extras


def neutralize_external_facts(host: dict[str, Any]) -> None:
    """Clear external offender rows while keeping tool status/version.

    The negative control must still show that the tool ran; only its findings
    are removed. Clearing the whole surface would turn a negative control into
    ``not_applicable`` and weaken the oracle.
    """
    for key in ("lizard", "jscpd", "ast_grep"):
        tool = host.get(key)
        if not isinstance(tool, dict):
            continue
        for field in ("complex_functions", "god_functions", "clones",
                      "silent_catches", "placeholder_stubs"):
            if field in tool:
                tool[field] = []
        for field in ("functions_scanned", "matches", "total_clones",
                      "duplicated_lines", "duplicated_tokens", "percentage_bp"):
            if field in tool:
                tool[field] = 0
        if "truncated" in tool:
            tool["truncated"] = False
