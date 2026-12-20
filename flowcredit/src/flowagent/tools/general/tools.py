"""The general toolset: workspace files, edits, a restricted terminal, and
governed web fetches.

Registration order is the contract the tests pin. ``ls_workspace`` and
``read_file`` are reads; ``write_file`` and ``edit_file`` declare the write
effect (the grant decides whether that class ever runs) and are named
consequential by the domain, so the console asks a human before executing;
``run_command`` declares the write effect too — even a whitelisted readonly
program is dispatched through the same consequential-capable tool, and the
console's per-command readonly classification decides whether an approval is
needed. ``fetch_url`` declares the network effect. All of them flow through
the same gate → budget → receipt path as every finance tool.

``report_blocked`` is the one control action in the set: a read-effect
declaration that the work cannot proceed, whose consequence is the runtime's
to decide (``Loop._reported_blocked`` turns it into a terminal
``INSUFFICIENT_EVIDENCE`` failure, never a success). It is registered here
because the shared system prompt tells every model to propose it when the
evidence runs out: without it in the general registry, a model that follows
that instruction was refused as ``TOOL_NOT_REGISTERED`` and the run ended
``denied`` — a governance event for an honest stop the host itself asked for.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from ...core.contracts import AgentError
from ..base import EFFECT_NETWORK, EFFECT_READ, EFFECT_WRITE, Param, ToolSpec
from .browser import BrowserRunner
from .code_index import WorkspaceIndex
from .coding_contract import coding_path_violation
from .commands import CommandRunner
from .exec import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS, jail_available
from .fetch import UrlFetcher
from .knowledge import KnowledgeIndex, KnowledgeSource, summarize_search_knowledge
from .motion_quality import analyze_motion, merge_quality
from .sandbox import MAX_WRITE_CHARS, WorkspaceSandbox
from . import summaries

__all__ = ["GENERAL_TOOLS", "MAX_BLOCK_REASON_CHARS", "build_general_tools"]

#: A stop declaration is a reason, not a report: bounded so the prompt and the
#: chain entry stay small. The model's explanation survives whole up to this.
MAX_BLOCK_REASON_CHARS = 600

#: Motion artifacts can exceed a provider's single-response envelope. A large
#: full-file write gets a directional error instead of a transport drop; the
#: model must emit a skeleton and append the remaining chunks.
MOTION_MAX_SINGLE_WRITE_CHARS = 3_000

#: Source-level tool limits (characters/bytes/entries/time). These stop large
#: workspace reads/searches before they can become a model/event payload.
MAX_READ_TOOL_BYTES = 128 * 1024
MAX_READ_TOOL_LINE_CHARS = 4_000
MAX_REPO_MAP_PY_BYTES = 512 * 1024
MAX_SEARCH_FILES = 5_000
MAX_SEARCH_SECONDS = 5.0
MAX_MOTION_HTML_BYTES = 2 * 1024 * 1024


def _out(name: str, kind: str, required: bool = True, nullable: bool = False) -> Param:
    return Param(name=name, kind=kind, required=required, nullable=nullable)


def build_general_tools(
    sandbox: WorkspaceSandbox,
    fetcher: UrlFetcher,
    *,
    fetch_guard: Callable[[str], None] | None = None,
    command_runner: CommandRunner | None = None,
    terminal_jail: bool | None = None,
    #: Receives callables that stop whatever the toolset started and outlives
    #: a call (the persistent shell's background jobs). The owner of the run
    #: calls them when the run ends; ``None`` leaves that to garbage collection.
    teardowns: list[Callable[[], None]] | None = None,
    browser_artifact_root: Path | None = None,
    motion_probe: Any = None,
    repair_policy: bool = False,
    scaffolded_paths: tuple[str, ...] = (),
    computer: Any = None,
    vision: Any = None,
    knowledge_sources: list[KnowledgeSource] | tuple[KnowledgeSource, ...] = (),
    coding_contract: dict[str, Any] | None = None,
    browser_backend: str | None = None,
) -> list[ToolSpec]:
    """Bind the sandbox, fetcher and command runner to their tool specs.

    ``fetch_guard`` is an optional host hook that sees every URL before the
    network is touched (an allowlist the operator set for a run, say). It
    raises to refuse; it never rewrites the URL.
    """
    runner = command_runner or CommandRunner(sandbox)
    # One lazy index per registry: a run builds it on the first search and
    # reuses it for every later search; no disk cache and no new effect.
    code_index = WorkspaceIndex(sandbox.root)
    # Host-configured knowledge roots (policy docs, runbooks, specs). Empty
    # means the search_knowledge tool is not registered at all — a deployment
    # with no knowledge base must not advertise a search that would fail.
    knowledge_sources = list(knowledge_sources or [])
    knowledge_index = KnowledgeIndex(knowledge_sources) if knowledge_sources else None
    # Browser backend: the Playwright sidecar stays the default; opt in to the
    # agent-browser CLI (a11y-tree snapshot with element refs) per deployment.
    # Both runners speak the same contract, and the loopback URL gate is
    # host-side in either case.
    browser_backend = str(
        browser_backend or os.environ.get("FCODE_BROWSER_BACKEND") or ""
    ).strip().lower()
    if browser_backend == "agent-browser":
        from .agent_browser import AgentBrowserRunner

        browser = AgentBrowserRunner(sandbox.root, artifact_root=browser_artifact_root)
    else:
        browser = BrowserRunner(sandbox.root, artifact_root=browser_artifact_root)
    # Full-file reads already returned in this run, keyed by the sandbox's
    # canonical path. A repeat with the same hash is projected as an
    # ``unchanged`` marker instead of resending the body; the handler still
    # re-reads the file, so changed content always returns in full. This is a
    # context-economy cache, not an evidence cache: the chain still records a
    # read with the current sha256, and ``force=true`` is the explicit escape
    # hatch when a model needs the body again.
    read_cache: dict[str, str] = {}
    #: Motion quality is deterministic for a given artifact hash. Repeated
    #: checks avoid another browser render; the host's final publication still
    #: runs its own independent probe.
    quality_cache: dict[tuple[str, str], dict[str, Any]] = {}
    #: Paths this run already wrote through ``write_file``. In repair-policy
    #: mode a second full-file write is refused: a repair must be a bounded
    #: edit, not another 10–15 KB regeneration. ``rewrite=true`` is explicit.
    written_paths: set[str] = set()
    rewritten_paths: set[str] = set()
    #: Paths the host seeded with a SECTION-anchored scaffold this run. A
    #: scaffolded file may only change through bounded edit_file calls: the
    #: whole point of the seed is that the model never has to emit the full
    #: artifact in a single response.
    scaffolded: frozenset[str] = frozenset(scaffolded_paths)

    def ls_workspace(_: dict[str, Any]) -> dict[str, Any]:
        # Bounded at the source: a monorepo root cannot flood the chain.
        return sandbox.ls_inventory()

    def read_file(arguments: dict[str, Any]) -> dict[str, Any]:
        """Read one file, optionally a 1-based line range.

        分段读是为大文件准备的：返回的 content/sha256/bytes 都是**这个切片**
        自身（读到的就是被哈希的），另附 file_sha256 与行号范围——模型不用
        再写内联脚本去数行（真实踩过：模型为看一段代码用 python3 -c，被
        命令策略反复拒绝）。
        """
        offset = arguments.get("offset")
        limit = arguments.get("limit")
        if offset is None and limit is None:
            try:
                record = sandbox.read(
                    arguments["path"], max_bytes=MAX_READ_TOOL_BYTES,
                )
            except AgentError as error:
                if error.code == "SANDBOX_FILE_TOO_LARGE":
                    raise AgentError(
                        "READ_FILE_TOO_LARGE",
                        f"{arguments['path']!r} exceeds the {MAX_READ_TOOL_BYTES}-byte "
                        "full-read cap; read a line range with read_file(offset, limit)",
                        details=dict(getattr(error, "details", {}) or {}),
                    ) from None
                raise
            previous = read_cache.get(record["path"])
            read_cache[record["path"]] = record["sha256"]
            if previous == record["sha256"] and not bool(arguments.get("force")):
                return {
                    "path": record["path"],
                    "content": "",
                    "sha256": record["sha256"],
                    "bytes": record["bytes"],
                    "file_sha256": record["sha256"],
                    "unchanged": True,
                    "note": (
                        "content omitted: this exact file hash was already returned in "
                        "this run; pass force=true to re-read the full body"
                    ),
                }
            return record
        try:
            start = int(offset) if offset is not None else 1
            count = int(limit) if limit is not None else 200
        except (TypeError, ValueError):
            raise AgentError("READ_RANGE_INVALID", "offset/limit must be integers")
        if start < 1:
            raise AgentError("READ_RANGE_INVALID", "offset is 1-based and must be >= 1")
        if count < 1 or count > 400:
            raise AgentError("READ_RANGE_INVALID", "limit must be between 1 and 400")
        return sandbox.read_lines(
            arguments["path"], start=start, count=count,
            max_line_chars=MAX_READ_TOOL_LINE_CHARS,
        )

    def grep_workspace(arguments: dict[str, Any]) -> dict[str, Any]:
        """Regex content search across the sandbox, jailed and capped.

        Reads every file through ``sandbox.read`` (the same jail as
        ``read_file``), skips binaries and oversized files, and caps matches
        so one hot pattern cannot flood the context or the receipts.
        """
        import fnmatch
        import re as _re

        raw_pattern = str(arguments["pattern"])
        if len(raw_pattern) > 200:
            raise AgentError("GREP_PATTERN_TOO_LONG", "pattern must be at most 200 chars")
        try:
            matcher = _re.compile(raw_pattern)
        except _re.error as error:
            raise AgentError("GREP_PATTERN_INVALID", f"invalid regex: {error}") from error
        glob_filter = str(arguments.get("glob") or "").strip()
        max_results = min(int(arguments.get("max_results") or 80), 200)

        matches: list[dict[str, Any]] = []
        searched = 0
        skipped_binary = 0
        truncated = False
        scanned = sandbox.list_files_bounded(
            max_entries=MAX_SEARCH_FILES, max_seconds=MAX_SEARCH_SECONDS,
        )
        scan_truncated = bool(scanned.get("truncated"))
        for entry in scanned["entries"]:
            relative = entry["path"]
            if entry["bytes"] > 512 * 1024:
                skipped_binary += 1
                continue
            if glob_filter and not fnmatch.fnmatch(relative, glob_filter):
                continue
            try:
                record = sandbox.read(relative, max_bytes=512 * 1024)
            except AgentError:
                skipped_binary += 1
                continue
            text = record["content"]
            if "\x00" in text[:8192]:
                skipped_binary += 1
                continue
            searched += 1
            file_matches = 0
            for line_number, line in enumerate(text.splitlines(), start=1):
                if matcher.search(line):
                    matches.append({
                        "path": relative,
                        "line": line_number,
                        "text": line.strip()[:240],
                    })
                    file_matches += 1
                    if len(matches) >= max_results:
                        truncated = True
                        break
                if file_matches >= 20:
                    break  # per-file cap: one hot file cannot eat the budget
            if truncated:
                break
        result = {
            "matches": matches,
            "count": len(matches),
            "searched_files": searched,
            "skipped_binary": skipped_binary,
            "truncated": truncated or scan_truncated,
        }
        if scan_truncated:
            result["scan_truncated"] = True
            result["scan_truncated_reason"] = scanned.get("truncated_reason") or "entry_limit"
        return result

    def find_files(arguments: dict[str, Any]) -> dict[str, Any]:
        """fnmatch file listing over a bounded jailed path walk."""
        import fnmatch

        pattern = str(arguments["pattern"] or "").strip()
        if not pattern:
            raise AgentError("FIND_PATTERN_REQUIRED", "pattern is required (e.g. *.md or src/*.py)")
        matches: list[dict[str, Any]] = []
        more_matches = False
        scanned = sandbox.list_files_bounded(
            max_entries=MAX_SEARCH_FILES, max_seconds=MAX_SEARCH_SECONDS,
        )
        for entry in scanned["entries"]:
            relative = entry["path"]
            if fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(relative.split("/")[-1], pattern):
                if len(matches) < 200:
                    matches.append({"path": relative, "bytes": entry["bytes"]})
                else:
                    more_matches = True
                    break
        return {
            "paths": matches,
            "count": len(matches),
            "truncated": more_matches or bool(scanned.get("truncated")),
        }

    def git_status(_: dict[str, Any]) -> dict[str, Any]:
        return sandbox.status()

    def motion_check(arguments: dict[str, Any]) -> dict[str, Any]:
        """Check invariants and, when available, rendered foot/pedal contact.

        The text checks are always available. The browser geometry probe is
        injected by the console (it owns Playwright and the run's frame
        directory); offline tools honestly report that geometry is
        unavailable instead of inventing a pass.
        """
        path = str(arguments.get("path") or "index.html")
        try:
            record = sandbox.read(path, max_bytes=MAX_MOTION_HTML_BYTES)
        except AgentError as error:
            if error.code == "SANDBOX_FILE_TOO_LARGE":
                raise AgentError(
                    "MOTION_ARTIFACT_TOO_LARGE",
                    f"{path!r} exceeds the {MAX_MOTION_HTML_BYTES}-byte motion artifact cap",
                ) from None
            raise
        record_path = str(record.get("path") or path)
        record_sha = str(record.get("sha256") or "")
        record_bytes = int(record.get("bytes") or 0)
        # A probe-less verdict (static only) must not be reused once a rendered
        # probe is attached to the same world, and vice versa.
        probe_key = id(motion_probe) if motion_probe is not None else None
        cache_key = (record_path, record_sha, probe_key)
        if cache_key in quality_cache:
            cached = dict(quality_cache[cache_key])
            cached["cached"] = True
            cached["cache_note"] = (
                "same artifact hash as an earlier motion_check; no new browser render. "
                "Use the existing result; do not recheck unchanged content."
            )
            return cached
        result = analyze_motion(str(record.get("content") or ""))
        raw_probe = motion_probe.probe(record_path) if motion_probe is not None else None
        result = merge_quality(result, raw_probe)
        probe_sha = str(raw_probe.get("html_sha256") or "") if isinstance(raw_probe, dict) else ""
        artifact_changed = bool(isinstance(raw_probe, dict) and raw_probe.get("artifact_changed"))
        if probe_sha and probe_sha != record_sha:
            artifact_changed = True
        try:
            after = sandbox.read(record_path)
            if str(after.get("sha256") or "") != record_sha:
                artifact_changed = True
        except AgentError:
            artifact_changed = True
        # The frame names/hashes and contact-sheet path are for the host and
        # the delivery card. Sending them to the model would spend tokens on
        # data it cannot see; the geometry summary is the actionable part.
        result.pop("frames", None)
        result.pop("contact", None)
        result.setdefault("frame_count", 0)
        result.setdefault("hip_count", 0)
        result.setdefault("legs_checked", 0)
        result.setdefault("max_leg_start_to_hip_px", 0)
        result.setdefault("min_leg_length_px", 0)
        result.setdefault("max_leg_end_to_foot_px", 0)
        result.setdefault("max_foot_pedal_px", 0)
        result.setdefault("unpaired_feet", 0)
        result.setdefault("leg_wheel_overlap_px2", 0)
        result.setdefault("leg_leg_overlap_px2", 0)
        result.setdefault("geometry_status", "unverified")
        result.setdefault("coverage", {
            "required": ["text_invariants"],
            "covered": ["text_invariants"],
            "uncovered": [],
            "complete": True,
        })
        result.setdefault("required_fixes", [])
        result.setdefault("foot_pedal_details", [])
        result.setdefault("implementation", "declarative")
        result.setdefault("canvas_count", 0)
        result.setdefault("canvas_nonblank", False)
        result.setdefault("canvas_frames", 0)
        result["path"] = record_path
        result["sha256"] = record_sha
        result["bytes"] = record_bytes
        result["artifact"] = {
            "path": record_path, "sha256": record_sha, "bytes": record_bytes,
        }
        if artifact_changed:
            message = (
                "artifact changed during motion_check; re-run motion_check on the current file"
            )
            issues = list(result.get("issues") or [])
            if message not in issues:
                issues.append(message)
            fixes = list(result.get("required_fixes") or [])
            fixes.append({
                "code": "ARTIFACT_CHANGED_DURING_CHECK",
                "selector": "", "expected": "stable artifact bytes before/after the probe",
                "actual": "file changed", "message": message,
            })
            coverage = dict(result.get("coverage") or {})
            required = list(coverage.get("required") or ["artifact_stability"])
            if "artifact_stability" not in required:
                required.append("artifact_stability")
            covered = list(coverage.get("covered") or [])
            result.update({
                "status": "fail",
                "score": 0,
                "issues": issues,
                "required_fixes": fixes,
                "coverage": {
                    "required": required, "covered": covered,
                    "uncovered": [name for name in required if name not in covered],
                    "complete": False,
                },
                "artifact_changed": True,
            })
            if probe_sha:
                result["probe_sha256"] = probe_sha
        result["cached"] = False
        if not artifact_changed:
            quality_cache[cache_key] = dict(result)
        return result

    def write_file(arguments: dict[str, Any]) -> dict[str, Any]:
        _, relative = sandbox.resolve(str(arguments["path"]))
        violation = coding_path_violation(coding_contract, relative)
        if violation:
            raise AgentError(
                "CODING_CONTRACT_PATH_DENIED",
                f"{relative!r} is off-limits under this coding contract: {violation}",
            )
        rewrite = bool(arguments.get("rewrite"))
        append = bool(arguments.get("append"))
        content = str(arguments["content"])
        if rewrite and append:
            raise AgentError(
                "WRITE_MODE_CONFLICT",
                "append=true and rewrite=true are mutually exclusive",
            )
        if relative in scaffolded:
            raise AgentError(
                "WRITE_SCAFFOLDED_USE_EDIT",
                f"{relative!r} is the host-seeded scaffold for this run; whole-file "
                "writes are forbidden by design. Fill the SECTION anchors with "
                "edit_file (each new_text bounded), re-adding the anchor comment "
                "at the end of new_text when a section needs several edits",
            )
        if repair_policy and not append and len(content) > MOTION_MAX_SINGLE_WRITE_CHARS:
            raise AgentError(
                "WRITE_TOO_LARGE_USE_APPEND",
                f"{len(content)} characters exceeds the motion single-write limit "
                f"({MOTION_MAX_SINGLE_WRITE_CHARS}); write a small skeleton first, "
                "then append the rest with append=true",
            )
        if repair_policy and relative in rewritten_paths:
            raise AgentError(
                "FILE_EXISTS_USE_EDIT",
                f"{relative!r} already used its one deliberate full rewrite; "
                "use edit_file for further repairs",
            )
        if repair_policy and relative in written_paths and not rewrite and not append:
            raise AgentError(
                "FILE_EXISTS_USE_EDIT",
                f"{relative!r} was already written in this run; repair it with "
                "edit_file, append=true, or pass rewrite=true for a deliberate full replacement",
            )
        # The same rule as the approval preview (sandbox.effective_write_content):
        # append merges the existing text and refusals carry identical codes, so
        # the approved diff cannot drift from the bytes written here.
        prepared = sandbox.effective_write_content(
            str(arguments["path"]), content, append=append,
        )
        record = sandbox.write(prepared["path"], prepared["content"])
        written_paths.add(str(record.get("path") or relative))
        if rewrite:
            rewritten_paths.add(relative)
        record["computed"] = True
        return record

    def edit_file(arguments: dict[str, Any]) -> dict[str, Any]:
        _, relative = sandbox.resolve(str(arguments["path"]))
        violation = coding_path_violation(coding_contract, relative)
        if violation:
            raise AgentError(
                "CODING_CONTRACT_PATH_DENIED",
                f"{relative!r} is off-limits under this coding contract: {violation}",
            )
        new_text = arguments.get("new_text") or ""
        if repair_policy and len(str(new_text)) > MOTION_MAX_SINGLE_WRITE_CHARS:
            raise AgentError(
                "EDIT_TOO_LARGE",
                f"new_text carries {len(str(new_text))} characters, over the "
                f"motion single-edit limit ({MOTION_MAX_SINGLE_WRITE_CHARS}); "
                "fill the section in several anchored edits, re-adding the "
                "SECTION anchor comment at the end of each new_text",
            )
        # The same rule as the approval preview (sandbox.effective_edit):
        # the edit is resolved against the current file once and that exact
        # content is what gets written, with one shared precondition.
        prepared = sandbox.effective_edit(
            arguments["path"],
            arguments["old_text"],
            new_text,
        )
        record = sandbox.write(prepared["path"], prepared["content"])
        record.update({
            "lines_added": prepared["additions"],
            "lines_removed": prepared["removals"],
        })
        record["computed"] = True
        return record

    def run_command(arguments: dict[str, Any]) -> dict[str, Any]:
        command = str(arguments["command"])
        args = [str(item) for item in (arguments.get("args") or [])]
        if len(command) > 2_000:
            raise AgentError("COMMAND_ARGUMENTS_INVALID", "command exceeds 2000 characters")
        if len(args) > 32 or any(len(arg) > 1_000 for arg in args):
            raise AgentError(
                "COMMAND_ARGUMENTS_INVALID",
                "args must be at most 32 items, each no longer than 1000 characters",
            )
        return runner.run(
            command, args,
            timeout_seconds=arguments.get("timeout_seconds"),
        )

    # The persistent shell is confined wherever the host can confine it — that
    # is what makes "writes stay in the workspace" true rather than promised.
    # On a host that cannot confine a process the tool refuses before any
    # process starts, unless the host said in so many words that it accepts an
    # open shell (``terminal_jail=False``, or ``FCODE_ALLOW_UNJAILED_SHELL=1``).
    terminal_confined = jail_available() if terminal_jail is None else bool(terminal_jail)
    _terminal_shell: list = []  # 惰性创建,闭包持有

    def _shell():
        if not _terminal_shell:
            from .terminal import PersistentShell

            # Job logs live beside the workspace, never inside it: they are
            # not a deliverable and must not reach the patch.
            shell = PersistentShell(
                sandbox.root, jail=terminal_confined, log_dir=sandbox.root.parent / "terminal-jobs",
            )
            _terminal_shell.append(shell)
            if teardowns is not None and shell.close not in teardowns:
                teardowns.append(shell.close)
        return _terminal_shell[0]

    def _open_shell_allowed() -> bool:
        # Read at call time: the host may opt in while the server is running.
        return terminal_jail is False or os.environ.get("FCODE_ALLOW_UNJAILED_SHELL") == "1"

    def terminal(arguments: dict[str, Any]) -> dict[str, Any]:
        """One command in a session whose exported state persists across calls.

        cd/export carry over; each command is still its own process group with
        its own deadline, so a hang is stopped without losing the session.
        ``run_in_background`` starts a job that outlives the call and is
        inspected through ``job_control``.
        """
        if not terminal_confined and not _open_shell_allowed():
            raise AgentError(
                "TERMINAL_JAIL_UNAVAILABLE",
                "this host cannot confine a shell, so the terminal is not available here; "
                "use run_command (the host may opt in with FCODE_ALLOW_UNJAILED_SHELL=1)",
            )
        shell = _shell()
        command = str(arguments["command"])
        timeout = arguments.get("timeout_seconds")
        if arguments.get("run_in_background"):
            started = shell.run_background(command)
            return {
                "output": "",
                "exit_code": None,
                "call_count": shell.calls,
                "truncated": False,
                "duration_ms": 0,
                "jailed": started["jailed"],
                "job_id": started["job_id"],
                "log_path": started["log_path"],
            }
        return shell.execute(
            command,
            timeout=float(timeout) if timeout is not None else DEFAULT_TIMEOUT_SECONDS,
        )

    def job_control(arguments: dict[str, Any]) -> dict[str, Any]:
        if not _terminal_shell:
            raise AgentError(
                "JOB_UNKNOWN",
                "no terminal session in this run yet; start a job with terminal(run_in_background=true)",
            )
        job_id = str(arguments.get("job_id") or "")
        action = str(arguments.get("action") or "status")
        if action == "kill":
            return _terminal_shell[0].job_kill(job_id)
        return _terminal_shell[0].job_status(
            job_id, wait_seconds=float(arguments.get("wait_seconds") or 0),
        )

    def repo_map(arguments: dict[str, Any]) -> dict[str, Any]:
        """Bounded structural map: file inventory + top-level Python symbols.

        Fast-mode exploration aid: one call replaces several grep/read rounds
        without executing anything. It walks the sandbox root directly (no git
        commit, no hashing every byte) and caps both files and symbols.
        """
        import ast
        import os as _os
        from pathlib import PurePosixPath

        sandbox.ensure()
        root = sandbox.root.resolve()
        subtree = str(arguments.get("path") or "").strip().strip("/")
        if subtree:
            rel = PurePosixPath(subtree)
            if rel.is_absolute() or any(part in ("..", ".", "") for part in rel.parts):
                raise AgentError("SANDBOX_PATH_DENIED", "repo_map path must be a plain relative directory")
            base = (root / subtree).resolve()
            if base != root and root not in base.parents:
                raise AgentError("SANDBOX_PATH_DENIED", "repo_map path escapes the workspace sandbox")
            if not base.is_dir():
                raise AgentError("SANDBOX_PATH_DENIED", "repo_map path is not a directory")
        else:
            base = root
        try:
            max_files = int(arguments.get("max_files") or 200)
        except (TypeError, ValueError):
            raise AgentError("REPO_MAP_ARGUMENTS_INVALID", "max_files must be an integer")
        max_files = max(1, min(max_files, 400))
        skip = {
            ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
            ".mypy_cache", ".pytest_cache", ".ruff_cache", "work",
        }
        files: list[dict[str, Any]] = []
        symbols = 0
        truncated = False
        for dirpath, dirnames, filenames in _os.walk(base):
            dirnames[:] = sorted(
                name for name in dirnames
                if name not in skip and not name.startswith(".") and name != "work"
            )
            for name in sorted(filenames):
                path = root / Path(dirpath).relative_to(base) / name
                if path.is_symlink() or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                entry: dict[str, Any] = {"path": relative, "bytes": size}
                if name.endswith(".py") and symbols < 1_500 and size <= MAX_REPO_MAP_PY_BYTES:
                    try:
                        with path.open("rb") as handle:
                            source = handle.read(MAX_REPO_MAP_PY_BYTES + 1)
                        if len(source) > MAX_REPO_MAP_PY_BYTES:
                            source = b""
                        tree = ast.parse(source.decode("utf-8", errors="replace"))
                    except (SyntaxError, OSError, ValueError):
                        tree = None
                    names: list[str] = []
                    imports: list[str] = []
                    for node in (tree.body if tree is not None else []):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if len(names) < 40:
                                names.append(f"def {node.name[:160]}:{node.lineno}")
                        elif isinstance(node, ast.ClassDef):
                            if len(names) < 40:
                                names.append(f"class {node.name[:160]}:{node.lineno}")
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            # Local import edges: "who imports whom" is what a
                            # repair needs first — one map call replaces the
                            # grep round-trips the model used to spend.
                            if len(imports) < 12:
                                imports.append(f"{node.module[:160]}:{node.lineno}")
                        elif isinstance(node, ast.Import):
                            for alias in node.names:
                                if len(imports) >= 12:
                                    break
                                imports.append(f"{alias.name[:160]}:{node.lineno}")
                    if names:
                        entry["symbols"] = names
                        symbols += len(names)
                    if imports:
                        entry["imports"] = imports
                files.append(entry)
                if len(files) >= max_files:
                    truncated = True
                    break
            if truncated:
                break
        return {
            "path": subtree or ".",
            "files": files,
            "count": len(files),
            "symbols": symbols,
            "imports": sum(len(item.get("imports") or []) for item in files),
            "truncated": truncated,
        }

    def search_codebase(arguments: dict[str, Any]) -> dict[str, Any]:
        """BM25 retrieval over this workspace's code and text files.

        The optional ``path`` is a real sandbox directory (jailed exactly like
        every other path). ``search_codebase`` is a read: it never reads a
        secret, never follows a link, and never changes the workspace.
        """
        subtree = str(arguments.get("path") or "").strip()
        if subtree in (".", "./"):
            subtree = ""
        if subtree:
            target, relative = sandbox.resolve(subtree)
            if not target.is_dir():
                raise AgentError(
                    "SEARCH_PATH_NOT_DIRECTORY",
                    f"search path {relative!r} is not a directory",
                )
            subtree = relative
        try:
            limit = int(arguments.get("limit") or 8)
        except (TypeError, ValueError):
            limit = 8
        return code_index.search(
            str(arguments.get("query") or ""),
            limit=limit,
            subtree=subtree,
        )

    def search_knowledge(arguments: dict[str, Any]) -> dict[str, Any]:
        """BM25 retrieval over the operator's configured knowledge base.

        Read-only over host-configured roots: no workspace write, no network,
        no model-named path. Results carry source/path/headings/line range so
        the model can cite the document instead of inventing it.
        """
        if knowledge_index is None:
            raise AgentError(
                "KNOWLEDGE_UNAVAILABLE",
                "this deployment has no configured knowledge sources",
            )
        try:
            limit = int(arguments.get("limit") or 6)
        except (TypeError, ValueError):
            limit = 6
        return knowledge_index.search(
            str(arguments.get("query") or ""),
            limit=limit,
            source=str(arguments.get("source") or ""),
        )

    def fetch_url(arguments: dict[str, Any]) -> dict[str, Any]:
        url = arguments["url"].strip()
        if fetch_guard is not None:
            fetch_guard(url)
        result = fetcher.fetch(url)
        if not result["text"].strip():
            raise AgentError("FETCH_EMPTY", f"{result['host']!r} returned no readable text")
        return result

    def browser_inspect(arguments: dict[str, Any]) -> dict[str, Any]:
        """Open one loopback preview, return DOM text/elements + screenshot."""
        try:
            wait_ms = int(arguments.get("wait_ms") or 300)
        except (TypeError, ValueError):
            wait_ms = 300
        return browser.inspect(
            str(arguments.get("url") or ""),
            full_page=bool(arguments.get("full_page") or False),
            wait_ms=wait_ms,
        )

    def browser_act(arguments: dict[str, Any]) -> dict[str, Any]:
        """Perform one approved click/fill/press on a loopback preview."""
        try:
            wait_ms = int(arguments.get("wait_ms") or 300)
        except (TypeError, ValueError):
            wait_ms = 300
        return browser.act(
            str(arguments.get("url") or ""),
            action=str(arguments.get("action") or ""),
            selector=str(arguments.get("selector") or ""),
            text=str(arguments.get("text") or ""),
            key=str(arguments.get("key") or "Enter"),
            full_page=bool(arguments.get("full_page") or False),
            wait_ms=wait_ms,
        )

    def report_blocked(arguments: dict[str, Any]) -> dict[str, Any]:
        """Declare that the work cannot proceed. No world effect, no authority.

        The handler acknowledges and returns the reason; whether the run stops
        is decided by the loop, which reads this observation and finalizes the
        task as failed. A handler that could stop the run would be a tool the
        model points at a task, not a declaration to the host.
        """
        return {"acknowledged": True, "reason": str(arguments["reason"]).strip()}

    tools = [
        ToolSpec(
            name="ls_workspace",
            summarize=summaries.summarize_ls_workspace,
            summary="List files in this run's workspace sandbox with content hashes",
            effect=EFFECT_READ,
            params=(),
            handler=ls_workspace,
            outputs=(_out("entries", "array"),),
            version="1.0",
        ),
        ToolSpec(
            name="repo_map",
            summarize=summaries.summarize_repo_map,
            summary=(
                "Bounded repository map: file inventory plus top-level Python "
                "def/class names and line numbers (read-only, one call replaces "
                "several exploration rounds)"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="path",
                    kind="string",
                    required=False,
                    nullable=True,
                    description="optional subdirectory relative to the workspace root",
                ),
                Param(
                    name="max_files",
                    kind="integer",
                    required=False,
                    nullable=True,
                    minimum=1, maximum=400,
                    description="file cap (default 200, max 400)",
                ),
            ),
            handler=repo_map,
            outputs=(_out("files", "array"), _out("count", "integer"),
                     _out("symbols", "integer"), _out("imports", "integer"),
                     _out("truncated", "boolean")),
            version="1.1",
        ),
        ToolSpec(
            name="search_codebase",
            summarize=summaries.summarize_search_codebase,
            summary=(
                "Ranked code/doc retrieval over this workspace (BM25): returns "
                "file paths, line numbers and bounded snippets; use it before "
                "grep when you know the concept, not the exact string"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="query",
                    kind="string",
                    required=True,
                    max_length=400,
                    description="natural-language or identifier query, e.g. 'invoice rounding total'",
                ),
                Param(
                    name="limit",
                    kind="integer",
                    required=False,
                    nullable=True,
                    minimum=1, maximum=12,
                    description="max files returned (default 8, max 12)",
                ),
                Param(
                    name="path",
                    kind="string",
                    required=False,
                    nullable=True,
                    description="optional subdirectory relative to the workspace root",
                ),
            ),
            handler=search_codebase,
            outputs=(
                _out("query", "string"),
                _out("files", "array"),
                _out("count", "integer"),
                _out("indexed_files", "integer"),
                _out("indexed_chunks", "integer"),
                _out("truncated", "boolean"),
                _out("index_ms", "integer"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="read_file",
            summarize=summaries.summarize_read_file,
            summary=(
                "Read one file from the workspace sandbox; paths are jailed and escapes refused. "
                "A repeat of an unchanged full read returns a compact unchanged marker; "
                "pass force=true to get the body again"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="path",
                    kind="string",
                    required=True,
                    description="path relative to the workspace root (absolute and .. are refused)",
                ),
                Param(
                    name="offset",
                    kind="integer",
                    required=False,
                    minimum=1,
                    description="optional 1-based start line for a ranged read of a large file",
                ),
                Param(
                    name="limit",
                    kind="integer",
                    required=False,
                    minimum=1, maximum=400,
                    description="optional max lines for a ranged read (1-400)",
                ),
                Param(
                    name="force",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description="return the full body even if this exact hash was already read",
                ),
            ),
            handler=read_file,
            outputs=(
                _out("path", "string"),
                _out("content", "string"),
                _out("sha256", "string"),
                _out("bytes", "integer"),
                _out("file_sha256", "string", required=False, nullable=True),
                _out("start_line", "integer", required=False, nullable=True),
                _out("end_line", "integer", required=False, nullable=True),
                _out("total_lines", "integer", required=False, nullable=True),
            ),
            version="1.1",
            summary_version=2,
        ),
        ToolSpec(
            name="read_file_raw",
            summarize=summaries.summarize_read_file_raw,
            summary=(
                "Read one file/slice with up to 3,500 chars kept in context "
                "(same jail as read_file; use for code you intend to edit). "
                "Repeated unchanged full reads are compact; pass force=true for the body"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="path",
                    kind="string",
                    required=True,
                    description="path relative to the workspace root",
                ),
                Param(
                    name="offset",
                    kind="integer",
                    required=False,
                    minimum=1,
                    description="optional 1-based start line",
                ),
                Param(
                    name="limit",
                    kind="integer",
                    required=False,
                    minimum=1, maximum=400,
                    description="optional max lines (1-400)",
                ),
                Param(
                    name="force",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description="return the full body even if this exact hash was already read",
                ),
            ),
            handler=read_file,
            outputs=(
                _out("path", "string"),
                _out("content", "string"),
                _out("sha256", "string"),
                _out("bytes", "integer"),
            ),
            version="1.0",
            summary_version=2,
        ),
        ToolSpec(
            name="grep_workspace",
            summarize=summaries.summarize_grep_workspace,
            summary="Regex content search across the workspace sandbox; jailed, binaries skipped, results capped",
            effect=EFFECT_READ,
            params=(
                Param(
                    name="pattern",
                    kind="string",
                    required=True,
                    description="Python regular expression to search for",
                ),
                Param(
                    name="glob",
                    kind="string",
                    required=False,
                    description="optional file filter, e.g. *.py or src/*.md",
                ),
                Param(
                    name="max_results",
                    kind="integer",
                    required=False,
                    description="cap on returned matches (default 80, hard max 200)",
                ),
            ),
            handler=grep_workspace,
            outputs=(
                _out("matches", "array"),
                _out("count", "integer"),
                _out("searched_files", "integer"),
                _out("truncated", "boolean"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="find_files",
            summarize=summaries.summarize_find_files,
            summary="List workspace files matching a glob pattern (e.g. *.md, src/*.py)",
            effect=EFFECT_READ,
            params=(
                Param(
                    name="pattern",
                    kind="string",
                    required=True,
                    description="glob pattern matched against workspace-relative paths and basenames",
                ),
            ),
            handler=find_files,
            outputs=(
                _out("paths", "array"),
                _out("count", "integer"),
                _out("truncated", "boolean"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="git_status",
            summarize=summaries.summarize_git_status,
            summary="Read-only git query of the workspace sandbox: branch, pending changes, recent commits",
            effect=EFFECT_READ,
            params=(),
            handler=git_status,
            outputs=(
                _out("branch", "string"),
                _out("change_count", "integer"),
                _out("commit_count", "integer"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="motion_check",
            summary=(
                "Check a single-file HTML animation's motion invariants: wheel/ground speed, "
                "crank/leg period, foot/pedal contact, hip-anchored leg length/endpoints and "
                "leg/wheel overlap. Returns coverage, geometry metrics and concrete issues; "
                "missing measurements are unverified, not pass."
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="path", kind="string", required=False, nullable=True,
                    description="HTML file relative to the workspace root (default index.html)",
                ),
            ),
            handler=motion_check,
            outputs=(
                _out("status", "string"),
                _out("score", "integer"),
                _out("issues", "array"),
                _out("wheel_speed_px_s", "integer"),
                _out("background_speed_px_s", "integer"),
                _out("slip_bp", "integer"),
                _out("crank_period_ms", "integer"),
                _out("leg_period_ms", "integer"),
                _out("phase_mismatch_bp", "integer"),
                _out("foot_pedal_hooks", "boolean"),
                _out("frame_count", "integer"),
                _out("hip_count", "integer"),
                _out("legs_checked", "integer"),
                _out("max_leg_start_to_hip_px", "integer"),
                _out("min_leg_length_px", "integer"),
                _out("max_leg_end_to_foot_px", "integer"),
                _out("max_foot_pedal_px", "integer"),
                _out("unpaired_feet", "integer"),
                _out("leg_wheel_overlap_px2", "integer"),
                _out("leg_leg_overlap_px2", "integer"),
                _out("geometry_status", "string"),
                _out("coverage", "object"),
                _out("required_fixes", "array"),
                _out("foot_pedal_details", "array"),
            ),
            version="1.3",
        ),
        ToolSpec(
            name="browser_inspect",
            summarize=summaries.summarize_browser_inspect,
            summary=(
                "Open a loopback http(s) preview in headless Chromium: return "
                "title, visible text, interactive elements and a screenshot. "
                "Inspect-only; external URLs and downloads are refused"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="url",
                    kind="string",
                    required=True,
                    max_length=2_000,
                    description="loopback preview URL, e.g. http://127.0.0.1:5173/",
                ),
                Param(
                    name="full_page",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description="capture the full scrollable page (default false)",
                ),
                Param(
                    name="wait_ms",
                    kind="integer",
                    required=False,
                    nullable=True,
                    minimum=0,
                    maximum=5_000,
                    description="settle time after DOMContentLoaded (default 300ms)",
                ),
            ),
            handler=browser_inspect,
            outputs=(
                _out("available", "boolean"),
                _out("ok", "boolean"),
                _out("url", "string"),
                _out("title", "string"),
                _out("text", "string"),
                _out("elements", "array"),
                _out("console_errors", "array"),
                _out("screenshot", "object", required=False, nullable=True),
                _out("dom", "object", required=False, nullable=True),
                _out("truncated", "boolean"),
                _out("duration_ms", "integer"),
                _out("reason", "string", required=False, nullable=True),
                _out("error", "object", required=False, nullable=True),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="browser_act",
            summarize=summaries.summarize_browser_act,
            summary=(
                "Perform one click/fill/press on a loopback preview; captures "
                "before/after screenshots and the post-action DOM. "
                "Write effect: follows the run's approval mode"
            ),
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="action",
                    kind="string",
                    required=True,
                    enum=("click", "fill", "press"),
                    description="click, fill, or press",
                ),
                Param(
                    name="url",
                    kind="string",
                    required=False,
                    nullable=True,
                    max_length=2_000,
                    description="loopback preview URL; omit to act on the current browser_inspect page",
                ),
                Param(
                    name="selector",
                    kind="string",
                    required=True,
                    max_length=300,
                    description="CSS selector for the target element",
                ),
                Param(
                    name="text",
                    identity=False,
                    kind="string",
                    required=False,
                    nullable=True,
                    max_length=4_000,
                    description="text for fill",
                ),
                Param(
                    name="key",
                    identity=False,
                    kind="string",
                    required=False,
                    nullable=True,
                    max_length=40,
                    description="key for press (default Enter)",
                ),
                Param(
                    name="full_page",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description="capture full page screenshots",
                ),
                Param(
                    name="wait_ms",
                    kind="integer",
                    required=False,
                    nullable=True,
                    minimum=0,
                    maximum=5_000,
                    description="settle time after the action (default 300ms)",
                ),
            ),
            handler=browser_act,
            outputs=(
                _out("available", "boolean"),
                _out("ok", "boolean"),
                _out("url", "string"),
                _out("action", "string"),
                _out("selector", "string"),
                _out("before", "object", required=False, nullable=True),
                _out("after", "object", required=False, nullable=True),
                _out("dom", "object", required=False, nullable=True),
                _out("title", "string"),
                _out("text", "string"),
                _out("elements", "array"),
                _out("console_errors", "array"),
                _out("dom_diff", "string"),
                _out("diff", "object", required=False, nullable=True),
                _out("truncated", "boolean"),
                _out("duration_ms", "integer"),
                _out("reason", "string", required=False, nullable=True),
                _out("error", "object", required=False, nullable=True),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="write_file",
            summarize=summaries.summarize_write_file,
            summary=(
                "Write one file into the workspace sandbox; approval-gated, hashed "
                "and git-committed. Large motion artifacts may append chunks with append=true"
            ),
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="path",
                    kind="string",
                    required=True,
                    description="path relative to the workspace root (absolute and .. are refused)",
                ),
                Param(
                    name="content",
                    identity=False,
                    kind="string",
                    required=True,
                    max_length=(MOTION_MAX_SINGLE_WRITE_CHARS if repair_policy else MAX_WRITE_CHARS),
                    description=(
                        f"file content or chunk, at most "
                        f"{MOTION_MAX_SINGLE_WRITE_CHARS if repair_policy else MAX_WRITE_CHARS} "
                        "characters"
                    ),
                ),
                Param(
                    name="rewrite",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description=(
                        "set true only for a deliberate full replacement after the first "
                        "write; ordinary repairs must use edit_file"
                    ),
                ),
                Param(
                    name="append",
                    kind="boolean",
                    required=False,
                    nullable=True,
                    description=(
                        "append this chunk to the existing file; use a small skeleton "
                        "then append when the full artifact would be too large for one response"
                    ),
                ),
            ),
            handler=write_file,
            outputs=(
                _out("path", "string"),
                _out("bytes", "integer"),
                _out("sha256_before", "string", required=False, nullable=True),
                _out("sha256_after", "string"),
                _out("commit", "string", required=False, nullable=True),
                _out("changed", "boolean"),
                _out("diff", "string"),
                _out("truncated", "boolean"),
                _out("computed", "boolean"),
            ),
            version="1.2",
        ),
        ToolSpec(
            name="edit_file",
            summarize=summaries.summarize_edit_file,
            summary="Edit one file by replacing a unique anchored block; approval-gated with a real diff",
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="path",
                    kind="string",
                    required=True,
                    description="existing file inside the workspace sandbox (edits never create files)",
                ),
                Param(
                    name="old_text",
                    identity=False,
                    kind="string",
                    required=True,
                    max_length=MAX_WRITE_CHARS,
                    description="the exact block to replace; it must match exactly once",
                ),
                Param(
                    name="new_text",
                    identity=False,
                    kind="string",
                    required=False,
                    max_length=MAX_WRITE_CHARS,
                    description="the replacement block (omit or empty to delete the anchor)",
                ),
            ),
            handler=edit_file,
            outputs=(
                _out("path", "string"),
                _out("bytes", "integer"),
                _out("sha256_before", "string", required=False, nullable=True),
                _out("sha256_after", "string"),
                _out("commit", "string", required=False, nullable=True),
                _out("changed", "boolean"),
                _out("lines_added", "integer"),
                _out("lines_removed", "integer"),
                _out("diff", "string"),
                _out("truncated", "boolean"),
                _out("computed", "boolean"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="run_command",
            summarize=summaries.summarize_run_command,
            summary=(
                "Run one whitelisted command in the workspace (no shell); timeouts are unknown outcomes. "
                "python -m <module> works for the allowlisted modules (unittest, pytest, …); "
                "git covers status/diff/log/show/branch/switch/checkout/restore/stash/add/commit, never network git"
            ),
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="command",
                    kind="string",
                    required=True,
                    max_length=2_000,
                    description=(
                        "program name from the host whitelist (python/python3/node/git/ls/cat/grep/find/wc/diff/"
                        "pytest/unittest/npm/…)"
                    ),
                ),
                Param(
                    name="args",
                    kind="array",
                    required=False,
                    maximum=32,
                    description="arguments as a plain list; shell syntax (; | && > etc.) is refused",
                ),
                Param(
                    name="timeout_seconds",
                    kind="integer",
                    required=False,
                    minimum=1,
                    maximum=MAX_TIMEOUT_SECONDS,
                    description=(
                        f"deadline in seconds (default {DEFAULT_TIMEOUT_SECONDS}, at most {MAX_TIMEOUT_SECONDS}); "
                        "anything longer belongs in a background job (terminal with run_in_background=true)"
                    ),
                ),
            ),
            handler=run_command,
            outputs=(
                _out("command", "string"),
                _out("exit_code", "integer"),
                _out("duration_ms", "integer"),
                _out("output", "string"),
                _out("bytes", "integer"),
                _out("truncated", "boolean"),
                _out("readonly", "boolean"),
                _out("computed", "boolean"),
            ),
            # 1.1: the deadline ceiling rose from 120s and the retained
            # output is now head + tail.
            version="1.1",
            summary_version=2,
        ),
        ToolSpec(
            name="terminal",
            summarize=summaries.summarize_terminal,
            summary=(
                "Run a shell command in a session whose cd/export persist across calls "
                "(pipes, &&, redirection and inline scripts work; writes stay inside the workspace). "
                "run_in_background=true starts a job that outlives the call — inspect it with job_control"
            ),
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="command",
                    kind="string",
                    required=True,
                    description=(
                        "shell command to run; only exported variables (export X=1) persist across calls"
                    ),
                ),
                Param(
                    name="timeout_seconds",
                    kind="integer",
                    required=False,
                    minimum=1,
                    maximum=MAX_TIMEOUT_SECONDS,
                    description=(
                        f"per-command deadline in seconds (default {DEFAULT_TIMEOUT_SECONDS}, "
                        f"at most {MAX_TIMEOUT_SECONDS}); on timeout the command is stopped and the session stays usable"
                    ),
                ),
                Param(
                    name="run_in_background",
                    kind="boolean",
                    required=False,
                    description=(
                        "true = start the command as a background job and return at once with its job_id "
                        "(for dev servers, watchers and long test runs); the job is stopped when the run ends"
                    ),
                ),
            ),
            handler=terminal,
            outputs=(
                _out("output", "string"),
                _out("exit_code", "integer", nullable=True),
                _out("call_count", "integer"),
                _out("truncated", "boolean"),
                _out("duration_ms", "integer"),
                _out("jailed", "boolean"),
                _out("job_id", "string", nullable=True),
                _out("log_path", "string", nullable=True),
            ),
            # 2.0: one process per command with a real deadline, background
            # jobs, and the exit code taken from the process instead of a
            # marker line in the output.
            version="2.0",
            summary_version=2,
        ),
        ToolSpec(
            name="job_control",
            summarize=summaries.summarize_job_control,
            summary="Inspect, wait for or stop a background job started by terminal(run_in_background=true)",
            effect=EFFECT_WRITE,
            params=(
                Param(
                    name="job_id",
                    kind="string",
                    required=True,
                    description="the job_id returned when the job was started",
                ),
                Param(
                    name="action",
                    kind="string",
                    required=False,
                    enum=("status", "wait", "kill"),
                    description=(
                        "status = return the job's state and the tail of its log right now; "
                        "wait = block until it finishes or wait_seconds pass; kill = stop the job"
                    ),
                ),
                Param(
                    name="wait_seconds",
                    kind="integer",
                    required=False,
                    minimum=1,
                    maximum=300,
                    description="how long action=wait may block (1-300 seconds)",
                ),
            ),
            handler=job_control,
            outputs=(
                _out("job_id", "string"),
                _out("status", "string"),
                _out("finished", "boolean"),
                _out("exit_code", "integer", nullable=True),
                _out("output", "string"),
                _out("truncated", "boolean"),
                _out("running_for_ms", "integer"),
                _out("command", "string"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="fetch_url",
            summarize=summaries.summarize_fetch_url,
            summary="Fetch one http(s) URL as text; SSRF-guarded, size-capped, content marked not-verified",
            effect=EFFECT_NETWORK,
            params=(
                Param(
                    name="url",
                    kind="string",
                    required=True,
                    description="absolute http/https URL; private and loopback destinations are refused",
                ),
            ),
            handler=fetch_url,
            outputs=(
                _out("url", "string"),
                _out("host", "string"),
                _out("status", "integer"),
                _out("content_type", "string"),
                _out("sha256", "string"),
                _out("bytes", "integer"),
                _out("title", "string", required=False),
                _out("text", "string"),
                _out("content_truth", "string"),
                _out("retrieved_at", "string"),
                _out("latency_ms", "integer"),
            ),
            version="1.0",
        ),
        ToolSpec(
            name="report_blocked",
            summarize=summaries.summarize_report_blocked,
            summary="Declare why the work cannot proceed; the runtime decides whether to stop",
            effect=EFFECT_READ,
            params=(
                Param(
                    name="reason",
                    kind="string",
                    required=True,
                    max_length=MAX_BLOCK_REASON_CHARS,
                    description=(
                        "what is missing or impossible, in one bounded paragraph; "
                        "the runtime records it verbatim as the stop reason"
                    ),
                ),
            ),
            handler=report_blocked,
            outputs=(
                _out("acknowledged", "boolean"),
                _out("reason", "string"),
            ),
            version="1.0",
        ),
    ]
    if computer is not None:
        from .computer import build_computer_tools

        tools.extend(build_computer_tools(computer))
    if vision is not None:
        from .vision import build_vision_tools

        tools.extend(build_vision_tools(vision))
    if knowledge_index is not None:
        tools.append(ToolSpec(
            name="search_knowledge",
            summarize=summarize_search_knowledge,
            summary=(
                "Search the operator's configured knowledge base (BM25): returns "
                "citations with source, document title, heading path, line range "
                "and a bounded snippet; cite the document instead of guessing"
            ),
            effect=EFFECT_READ,
            params=(
                Param(
                    name="query",
                    kind="string",
                    required=True,
                    max_length=400,
                    description=(
                        "natural-language query over the knowledge base, e.g. "
                        "'refund policy approval limit' or '退款审批上限'"
                    ),
                ),
                Param(
                    name="source",
                    kind="string",
                    required=False,
                    nullable=True,
                    description="optional knowledge source name to narrow the search",
                ),
                Param(
                    name="limit",
                    kind="integer",
                    required=False,
                    nullable=True,
                    minimum=1, maximum=10,
                    description="max citations returned (default 6, max 10)",
                ),
            ),
            handler=search_knowledge,
            outputs=(
                _out("query", "string"),
                _out("results", "array"),
                _out("count", "integer"),
                _out("sources", "array"),
                _out("indexed_files", "integer"),
                _out("indexed_chunks", "integer"),
                _out("truncated", "boolean"),
                _out("index_ms", "integer"),
            ),
            version="1.1",
        ))
    return tools


#: Registration order, pinned by tests the way finance pins its catalogue.
#: 2026-11 工具广度批次：新增 grep_workspace / find_files / git_status
#: 三个只读工具（搜索与状态查询），注册顺序随之扩展。
#: 2026-12 能力补全：terminal 有了后台任务，job_control 紧随其后（能启动就要能查看和停止）。
GENERAL_TOOLS: tuple[str, ...] = (
    "ls_workspace", "repo_map", "search_codebase", "read_file", "read_file_raw", "grep_workspace", "find_files", "git_status",
    "motion_check",
    "browser_inspect", "browser_act",
    "write_file", "edit_file", "run_command", "terminal", "job_control", "fetch_url",
    "report_blocked",
)
