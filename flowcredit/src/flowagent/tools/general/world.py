"""The general world: a workspace sandbox plus the delegation's sources.

The finance world holds documents and recomputes margins. The general world
holds the file sandbox and recomputes *file state*: the verifier re-reads the
file from disk and re-derives its sha256, refusing to accept a write
observation whose recorded hash the disk no longer matches. That is the
generalisation of independent recomputation — recompute the accounts that
exist (file hashes, budgets, the chain), and label what does not (web
content truth) as not-verified instead of pretending.

File state is not the whole of it, though. A delegation may declare an
engineering-result obligation (``spec["verification"]``), and then the
runtime re-executes that declared command itself and this module judges the
result. Two things make that safe: the declaration is the *host's* and is
frozen in the task binding, and the command runs against a **snapshot** of the
workspace rather than the workspace itself — so the run that decides success
cannot disturb the artifact it is verifying. A command result recorded during
normal task execution is evidence; it is never the proof.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from ...core.contracts import AgentError
from ...goal_contract import normalize_goal_contract
from dataclasses import replace

from ...core.verification import (
    VERIFICATION_SOURCE_SPEC,
    VERIFICATION_TOOL,
    VerificationObligation,
    build_obligation,
)
from ..base import Observation, ToolSpec
from .ask import build_ask_tool
from .artifact_probe import evaluate_goal_deliverables
from .commands import CommandRunner, load_command_config
from .planner import GENERAL_MODES, OPEN_REPORT_PATH
from .summaries import summarize_ask_operator
from .fetch import UrlFetcher
from .recall import build_recall_tool
from .sandbox import WorkspaceSandbox
from .tools import build_general_tools

__all__ = ["GeneralWorld", "MAX_VERIFICATION_SNAPSHOT_BYTES"]

#: A verification snapshot is a bounded copy, not an archive. The cap exists so
#: an unbounded workspace fails closed with a clear reason instead of quietly
#: spending the host's disk — an unverifiable task must never look verified.
MAX_VERIFICATION_SNAPSHOT_BYTES = 32 * 1024 * 1024

#: Where the frozen copy goes, as a sibling of the jail. Outside the jail on
#: purpose: the model's own tools must not be able to read or write the state
#: that is being used to judge it.
_SNAPSHOT_DIRNAME = "verify-snapshot"


def _allow_hosts_from_env() -> tuple[str, ...]:
    raw = os.environ.get("FCODE_FETCH_ALLOW_HOSTS", "")
    return tuple(host.strip() for host in raw.split(",") if host.strip())


_MOTION_HTML_SUFFIXES = (".html", ".htm")
_MOTION_PATH_SKIP = {
    ".git", ".shell-home", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}
_TARGET_VERB = re.compile(
    r"(?:新建|创建|生成|写入|写到|输出|产出|保存为?|交付|主产物(?:为|是)?|产物(?:为|是)"
    r"|create|write|generate|build|output|save(?:\s+as)?)",
    re.IGNORECASE,
)
_HTML_TOKEN = re.compile(r"[A-Za-z0-9_.\-/]+\.html?", re.IGNORECASE)


def normalize_motion_artifact_path(raw: Any) -> str | None:
    """Validate a relative HTML artifact path, or return None."""
    text = str(raw or "").strip()
    if not text or "\x00" in text or "\\" in text:
        return None
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or text.startswith("~"):
        return None
    path = PurePosixPath(text)
    if path.is_absolute() or not path.parts:
        return None
    if any(part in ("", ".", "..") for part in path.parts):
        return None
    if any(part in _MOTION_PATH_SKIP for part in path.parts):
        return None
    if path.suffix.lower() not in _MOTION_HTML_SUFFIXES:
        return None
    return path.as_posix()


def objective_motion_targets(objective: str) -> list[str]:
    """Extract explicitly requested HTML deliverables from the goal text.

    Only paths following a creation/write verb are considered, so a reference
    input like "参考 template.html 创建 index.html" names one deliverable.
    """
    text = str(objective or "")
    targets: list[str] = []
    for match in _TARGET_VERB.finditer(text):
        tail = text[match.end(): match.end() + 260]
        # Stop at an obvious sentence boundary; list punctuation is kept so
        # "创建 a.html 与 b.html" names both deliverables.
        tail = re.split(r"[。！？\n]", tail, maxsplit=1)[0]
        for token in _HTML_TOKEN.findall(tail):
            normalized = normalize_motion_artifact_path(token)
            if normalized and normalized not in targets:
                targets.append(normalized)
    return targets


def motion_observation_index(observations: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Collect produced/checked HTML paths and motion_check verdict evidence."""
    produced: list[str] = []
    checked: list[str] = []
    checks: list[dict[str, Any]] = []
    for item in observations or ():
        if not isinstance(item, dict):
            continue
        tool = str(item.get("tool") or "")
        arguments = item.get("arguments") if isinstance(item.get("arguments"), dict) else {}
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        if tool in ("write_file", "edit_file"):
            if result.get("changed") is False:
                continue
            path = normalize_motion_artifact_path(result.get("path") or arguments.get("path"))
            if path and path not in produced:
                produced.append(path)
        elif tool == "motion_check":
            artifact = result.get("artifact") if isinstance(result.get("artifact"), dict) else {}
            raw_path = (
                artifact.get("path") or result.get("path")
                or arguments.get("path") or "index.html"
            )
            path = normalize_motion_artifact_path(raw_path)
            if path and path not in checked:
                checked.append(path)
            coverage = result.get("coverage") if isinstance(result.get("coverage"), dict) else {}
            checks.append({
                "path": path or "",
                "sha256": str(artifact.get("sha256") or result.get("sha256") or ""),
                "status": str(result.get("status") or ""),
                "coverage_complete": bool(coverage.get("complete")),
                "result_hash": str(item.get("result_hash") or ""),
            })
    return {"produced": produced, "checked": checked, "checks": checks}


def _frames_digest(probe: dict[str, Any] | None) -> str:
    frames = probe.get("frames") if isinstance(probe, dict) else None
    if not isinstance(frames, list) or not frames:
        return ""
    bounded = [
        {"time_ms": item.get("time_ms"), "sha256": str(item.get("sha256") or "")}
        for item in frames if isinstance(item, dict)
    ]
    if not bounded:
        return ""
    return hashlib.sha256(
        json.dumps(bounded, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _quality_summary(verdict: dict[str, Any]) -> dict[str, Any]:
    summary = dict(verdict)
    for key in ("frames", "contact", "foot_pedal_details"):
        summary.pop(key, None)
    for key in ("issues", "required_fixes"):
        if isinstance(summary.get(key), list):
            summary[key] = list(summary[key][:20])
    return summary


class GeneralWorld:
    """Domain state for one general delegation.

    Two delegation modes, both operator-decided in the spec:

    * ``research`` (default): fetch the listed sources, write ``research.md``;
    * ``script``: the agent writes a script into the workspace, runs it
      under the restricted terminal, fixes what it got wrong with an
      anchored edit, re-runs, and files the outputs in ``results.md``.
    """

    def __init__(
        self,
        spec: dict[str, Any] | None = None,
        *,
        sandbox: WorkspaceSandbox | None = None,
        fetcher: UrlFetcher | None = None,
        command_runner: CommandRunner | None = None,
        command_config: str | None = None,
        ask_operator: Any = None,
        subagent_channel: Any = None,
        budget_channel: Any = None,
        motion_probe: Any = None,
        computer: Any = None,
        vision: Any = None,
        knowledge_sources: list[Any] | tuple[Any, ...] = (),
        coding_contract: Any = None,
    ) -> None:
        self.spec = dict(spec or {})
        # Host-derived required deliverables. Admission freezes the contract in
        # spec; direct/offline worlds may omit it and derive from objective at
        # verification time. Full user words stay in goalContract.statement.
        self.goal_contract = normalize_goal_contract(self.spec.get("goalContract"))
        # An unrecognised mode falls back to research, which is what a
        # delegation that named none has always got. ``open`` is the mode whose
        # plan the model may extend (see the planner), and it is never inferred:
        # a blueprint delegation must not silently become an open one.
        requested_mode = str(self.spec.get("mode") or "").strip()
        self.mode = requested_mode if requested_mode in GENERAL_MODES else "research"
        # Chat-to-work bridge: the conversation this delegation came from, so
        # temporal/place references ("周三", "当天", "到了后") in the objective
        # resolve against what the user actually said. Sanitised upstream by
        # the console (role/text pairs, capped); kept verbatim here so the
        # chain carries exactly what the planner saw.
        origin = self.spec.get("origin_thread")
        self.origin_thread: dict[str, Any] | None = origin if isinstance(origin, dict) else None
        self.sources: list[str] = [
            str(url) for url in (self.spec.get("sources") or []) if str(url).strip()
        ]
        self.script_path = str(self.spec.get("scriptPath") or "script.py")
        # Where the artifact of this mode goes. An open delegation's only
        # host-authored obligation is that this file ends up written and
        # verified, so the operator may name it (E1's SUMMARY.md, say).
        default_report = {"script": "results.md", "open": OPEN_REPORT_PATH}.get(
            self.mode, "research.md"
        )
        # If the user explicitly named a document deliverable, the open-mode
        # result obligation should land on that path instead of a generic
        # report.md (otherwise a user asking for durable.txt never gets it).
        contract_report = next(
            (
                str(item.get("path"))
                for item in (self.goal_contract or {}).get("deliverables", [])
                if item.get("kind") == "document" and item.get("path")
            ),
            "",
        )
        self.report_path = str(
            self.spec.get("reportPath") or contract_report or default_report
        )
        self.sandbox = sandbox or WorkspaceSandbox(Path.cwd() / "workspace-general")
        self.fetcher = fetcher or UrlFetcher(allow_hosts=_allow_hosts_from_env())
        #: The restricted terminal's policy: the host's commands.json (same
        #: directory as mcp.json — the console injects the path) extends the
        #: code default whitelist; never replaces it.
        self.command_runner = command_runner
        self.command_config = command_config or os.environ.get("FCODE_COMMANDS_CONFIG") or None
        #: The operator channel (see the class attribute below). Wired by the
        #: console once the run's control exists; assignments after construction
        #: also work, because the tool resolves it when a question is asked.
        self.ask_operator = ask_operator
        #: 子代理编排通道（console 的 SubagentChannel：spawn/status/read）。
        #: None = 本部署不提供编排，编排工具诚实地不注册。
        self.subagent_channel = subagent_channel
        #: 预算延展通道（console 的 BudgetChannel）。None = 不注册延展工具
        #: （chat/子代理/离线单测都没有"运行预算"可延）。
        self.budget_channel = budget_channel
        #: Deterministic browser probe for motion deliverables. Injected by the
        #: console (it owns Playwright and the run's frame directory); None in
        #: offline deployments, where motion_check still runs its text checks.
        self.motion_probe = motion_probe
        #: Session-scoped computer use (desktop/external browser). None means
        #: this run did not opt in, so the tools are not registered at all.
        self.computer = computer
        #: Run-scoped visual inspection. None means the operator did not enable
        #: vision for this run (or no endpoint is configured), so neither the
        #: tool nor its instruction is advertised.
        self.vision = vision
        #: Host-configured knowledge roots (policy docs, runbooks, specs).
        #: Empty means the `search_knowledge` tool is not registered at all.
        self.knowledge_sources = list(knowledge_sources or [])
        #: Explicit coding contract, if any. Parsed here so an invalid shape is
        #: refused when the world is built, and every file tool sees the same
        #: normalized policy.
        from .coding_contract import contract_path_state, normalize_coding_contract

        self.coding_contract = normalize_coding_contract(coding_contract)
        #: The forbidden surface at world-build time — the workspace is already
        #: seeded, the model has not run. At completion the loop re-hashes these
        #: paths; any drift proves a bypass (terminal writes included), which is
        #: exactly what the file-tool denials alone cannot catch.
        self.contract_baseline: dict[str, str] = (
            contract_path_state(self.sandbox.root, self.coding_contract)
            if self.coding_contract else {}
        )
        #: The declared engineering-result obligation, or None. Validated here —
        #: the one place both the CLI and the console build a world — so a bad
        #: declaration is refused before any work happens.
        self.verification: VerificationObligation | None = build_obligation(
            self.spec.get("verification"), source=VERIFICATION_SOURCE_SPEC,
        )
        #: True only while the runtime's own verification run is in flight. The
        #: verifier requires it, which is what keeps a command result recorded
        #: during ordinary task execution from ever being mistaken for proof.
        self._verifying = False
        #: The sandbox the command runner was pointed at before verification
        #: redirected it at a snapshot.
        self._verification_restore: Any = None
        #: Callables that stop whatever the toolset started and that outlives
        #: a tool call — the persistent shell's background jobs. Filled while
        #: the tools are built; the owner of the run calls :meth:`teardown`
        #: when the run ends.
        self.teardowns: list[Callable[[], None]] = []

    def teardown(self) -> None:
        """Stop everything the toolset left running. Idempotent, best effort."""
        pending, self.teardowns = self.teardowns, []
        for call in pending:
            try:
                call()
            except Exception:  # noqa: BLE001 — teardown must never mask a result
                pass

    #: Optional provider of this run's compressed observation records; set by
    #: the assembly so ``recall_observation`` reads exactly what working memory
    #: holds — never another run, never the raw store.
    memory_records_provider: Any = None
    #: The loop publishes the live WorkingMemory here each run; the provider
    #: closes over it. An assembly may also leave both unset to skip the tool.
    recall_holder: Any = None
    #: The operator channel this run can ask through: ``ask(question=…, why=…)
    #: -> {"answered": bool, …}``. The console wires it to the run's control
    #: (where approvals wait); CLI and offline deployments leave it unset and
    #: the tool answers "no operator channel" instead of hanging.
    ask_operator: Any = None

    def completion_gate(self) -> list[str]:
        """Contract violations at completion time, for the loop's success gate."""
        return self.verify_completion()["violations"]

    def goal_contract_for(self, objective: str = "") -> dict[str, Any] | None:
        """The admission-frozen contract only.

        Derivation happens once at task creation (``resolve_task_contract``),
        where the original user turn and host spec are available. Re-deriving
        from a mutable objective late in a run would make acceptance depend on
        prompt/objective text rather than the frozen delegation contract.
        """
        return self.goal_contract

    def goal_status(
        self,
        objective: str = "",
        *,
        ignore_kinds: tuple[str, ...] = (),
    ) -> dict[str, Any] | None:
        """Live required-deliverable verdicts against the workspace on disk.

        Scans the current workspace (not just file-tool observations), so a
        script-generated video/image is found whether it was written through
        write_file or created by run_command. The result is the same object the
        completion gate and the model's per-round ``goal_status`` use.
        """
        contract = self.goal_contract_for(objective)
        if contract is None:
            return None
        return evaluate_goal_deliverables(
            self.sandbox.root, contract, ignore_kinds=ignore_kinds,
        )

    def resolve_motion_targets(
        self,
        objective: str = "",
        observations: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Bind the motion deliverable to goal, observations or explicit spec.

        Precedence: explicit spec.artifactPath/deliverablePath, targeted path(s)
        named by the objective, then the model's observed write/edit or
        motion_check paths. Untouched/preexisting HTML files are ignored. When
        observations alone name multiple HTML files, the task is ambiguous and
        fails closed instead of guessing or verifying every HTML in the tree.
        """
        index = motion_observation_index(observations)
        index["observed"] = list(dict.fromkeys([*index["checked"], *index["produced"]]))
        spec = self.spec or {}
        for key in ("artifactPath", "deliverablePath"):
            if key in spec and spec.get(key) not in (None, ""):
                normalized = normalize_motion_artifact_path(spec.get(key))
                if normalized is None:
                    return {
                        **index, "targets": [], "reason": "invalid-spec",
                        "detail": f"spec.{key} must be a relative .html/.htm path",
                    }
                return {**index, "targets": [normalized], "reason": "spec"}
        named = objective_motion_targets(objective)
        if named:
            return {**index, "targets": named, "reason": "objective"}
        observed = index["observed"]
        if len(observed) == 1:
            return {**index, "targets": observed, "reason": "observed"}
        if len(observed) > 1:
            return {**index, "targets": [], "reason": "ambiguous"}
        return {**index, "targets": [], "reason": "missing"}

    def motion_verification_target(
        self,
        objective: str = "",
        observations: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """The {path, sha256} a declared verification snapshot must describe."""
        if (self.spec or {}).get("fastProfile") != "motion-canvas":
            return None
        resolution = self.resolve_motion_targets(objective, observations)
        targets = resolution.get("targets") or []
        if not targets:
            return None
        try:
            record = self.sandbox.read(targets[0])
        except AgentError:
            return None
        return {"path": record["path"], "sha256": record["sha256"]}

    def _probe_motion(self, path: str) -> dict[str, Any] | None:
        if self.motion_probe is None:
            return None
        times = getattr(self.motion_probe, "host_verify_times_ms", None)
        try:
            probe = getattr(self.motion_probe, "probe", None)
            if callable(probe):
                if times is not None:
                    try:
                        return probe(path, times=times)
                    except TypeError:
                        pass
                return probe(path)
            if callable(self.motion_probe):
                return self.motion_probe(path)
        except Exception as error:  # noqa: BLE001 — unavailable probe is a verdict fact
            return {"ok": False, "error": str(error)[:300]}
        return None

    def _verify_motion_completion(
        self,
        objective: str,
        observations: list[dict[str, Any]] | None,
    ) -> tuple[list[str], dict[str, Any]]:
        from .motion_quality import analyze_motion, merge_quality

        resolution = self.resolve_motion_targets(objective, observations)
        targets = resolution.get("targets") or []
        checks = resolution.get("checks") or []
        violations: list[str] = []
        artifacts: list[dict[str, Any]] = []
        reason = str(resolution.get("reason") or "")
        if reason == "invalid-spec":
            violations.append(f"motion quality: {resolution.get('detail') or 'invalid artifact path'}")
        elif not targets:
            if reason == "ambiguous":
                observed = ", ".join(resolution.get("observed") or [])[:220]
                violations.append(f"motion quality: ambiguous HTML deliverables: {observed}")
            else:
                violations.append("motion quality: no HTML artifact found in the workspace")
        for target in targets:
            try:
                record = self.sandbox.read(target)
            except AgentError as error:
                violations.append(
                    f"motion quality: {target} is missing or unreadable ({error.code})"
                )
                artifacts.append({"path": target, "status": "missing"})
                continue
            sha = str(record.get("sha256") or "")
            bytes_count = int(record.get("bytes") or 0)
            probe = self._probe_motion(target)
            probe_sha = (
                str(probe.get("html_sha256") or "") if isinstance(probe, dict) else ""
            )
            if isinstance(probe, dict) and (
                probe.get("artifact_changed")
                or (probe_sha and probe_sha != sha)
            ):
                violations.append(
                    "motion quality: "
                    f"{target}: artifact changed or probe verified different content "
                    f"(probe {probe_sha[:12] or 'unknown'}, current {sha[:12]})"
                )
                artifacts.append({
                    "path": target, "sha256": sha, "bytes": bytes_count,
                    "status": "changed_during_probe",
                })
                continue
            try:
                after = self.sandbox.read(target)
            except AgentError as error:
                violations.append(
                    f"motion quality: {target} became unreadable during verification ({error.code})"
                )
                artifacts.append({
                    "path": target, "sha256": sha, "bytes": bytes_count,
                    "status": "changed_during_verification",
                })
                continue
            if str(after.get("sha256") or "") != sha:
                violations.append(
                    "motion quality: "
                    f"{target}: artifact changed during verification "
                    f"({sha[:12]} -> {str(after.get('sha256') or '')[:12]})"
                )
                artifacts.append({
                    "path": target, "sha256": sha, "bytes": bytes_count,
                    "status": "changed_during_verification",
                })
                continue
            static = analyze_motion(str(record.get("content") or ""))
            verdict = merge_quality(static, probe)
            coverage = verdict.get("coverage") or {}
            status = str(verdict.get("status") or "")
            related = [check for check in checks if check.get("path") == target]
            matched = [
                check for check in related
                if check.get("sha256") == sha and check.get("status") == "pass"
                and check.get("coverage_complete")
            ]
            stale = [
                check for check in related
                if check.get("sha256") and check.get("sha256") != sha
            ]
            unbound = [check for check in related if not check.get("sha256")]
            evidence = {
                "checked_sha256": sha,
                "checked_after_probe": True,
                "probe_html_sha256": probe_sha or sha,
                "frames_digest": _frames_digest(probe),
                "motion_check": {
                    "matched": bool(matched),
                    "matched_result_hash": (
                        str(matched[-1].get("result_hash") or "") if matched else ""
                    ),
                    "stale_sha256": list(dict.fromkeys(
                        str(check.get("sha256")) for check in stale
                    ))[:5],
                    "unbound_count": len(unbound),
                },
            }
            artifact_entry = {
                "path": target,
                "sha256": sha,
                "bytes": bytes_count,
                "status": status or "unknown",
                "quality": _quality_summary(verdict),
                "evidence": evidence,
            }
            artifacts.append(artifact_entry)
            if status != "pass" or not coverage.get("complete"):
                issues = "; ".join(
                    str(issue) for issue in (verdict.get("issues") or [])[:3]
                )
                violations.append(
                    "motion quality: "
                    f"{target}: status={status or 'unknown'}, "
                    f"coverage_complete={bool(coverage.get('complete'))}"
                    + (f" — {issues}" if issues else "")
                )
        motion = {
            "status": "pass" if targets and not violations else "fail",
            "target_reason": reason,
            "artifacts": artifacts,
            "violations": list(violations),
        }
        return violations, motion

    def verify_completion(
        self,
        *,
        objective: str = "",
        observations: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Run contract and motion gates, returning bound verdict evidence."""
        violations: list[str] = []
        if self.coding_contract:
            from .coding_contract import coding_contract_violations

            violations.extend(coding_contract_violations(
                self.sandbox.root, self.coding_contract,
                baseline=self.contract_baseline,
            ))
        motion: dict[str, Any] | None = None
        if (self.spec or {}).get("fastProfile") == "motion-canvas":
            motion_violations, motion = self._verify_motion_completion(
                objective, observations or [],
            )
            violations.extend(motion_violations)
        # The motion capability has its own artifact+quality gate for HTML;
        # other requested deliverables (e.g. a real video file) remain the host
        # goal gate's job. Never let an HTML preview pass as a requested video.
        goal = self.goal_status(
            objective,
            ignore_kinds=("web",) if motion is not None else (),
        )
        if goal is not None:
            for item in goal.get("missing") or []:
                violations.append(
                    f"goal deliverable: {item.get('message') or item.get('label')}"
                )
        return {"violations": violations, "motion": motion, "goal": goal}

    def build_tools(self) -> list[ToolSpec]:
        runner = self.command_runner
        if runner is None:
            runner = CommandRunner(self.sandbox, load_command_config(self.command_config), track_outputs=True)
            self.command_runner = runner
        if self.verification is not None:
            # Refuse a declaration the host's own command policy would refuse.
            # The policy is the authority on which programs may run and how their
            # arguments are shaped; asking it here means an operator who declares
            # an unwhitelisted check hears about it when the run is assembled,
            # not after the work is finished and cannot be verified. The runtime
            # still re-resolves at dispatch — this is early, not instead.
            policy = getattr(runner, "policy", None)
            if policy is not None:
                try:
                    policy.resolve(
                        str(self.verification.arguments["command"]),
                        list(self.verification.arguments.get("args") or []),
                        self.sandbox,
                    )
                except AgentError as error:
                    raise AgentError(
                        "VERIFICATION_DECLARATION_INVALID",
                        f"the declared verification command cannot run under this host's "
                        f"command policy: {error.code}: {error.message}",
                    ) from error
        repair = bool(self.spec.get("fastProfile") == "motion-render")
        scaffolded: tuple[str, ...] = ()
        if repair:
            # Host-seeded scaffold: the model fills SECTION anchors with
            # bounded edits instead of emitting the artifact in one response.
            from .motion_scaffold import ensure_motion_scaffold

            scaffolded = ensure_motion_scaffold(self.sandbox)
        tools = build_general_tools(
            self.sandbox, self.fetcher, command_runner=runner,
            # The persistent shell follows the host: confined wherever it can
            # be confined. It used to be confined in fast runs only, while the
            # prompt promised every run that writes stay in the workspace.
            teardowns=self.teardowns,
            motion_probe=self.motion_probe,
            # Motion repairs are diff-shaped: after the first write, a second
            # full regeneration spends output tokens and tends to reintroduce
            # regressions. Other domains keep the historical write semantics.
            repair_policy=repair,
            scaffolded_paths=scaffolded,
            computer=self.computer,
            vision=self.vision,
            knowledge_sources=self.knowledge_sources,
            coding_contract=self.coding_contract,
        )
        # The tool is always registered; the *channel* is resolved when a
        # question is actually asked. Assemblies wire it after the world exists
        # (the console's control needs the harness, which needs the world), and
        # a deployment with no operator gets the honest answer instead of a
        # tool the gate would refuse as unregistered.
        def channel(**kwargs: Any) -> dict[str, Any]:
            current = self.ask_operator
            if current is None:
                return {"answered": False, "reason": "this deployment has no operator channel"}
            return current(**kwargs)

        tools.append(replace(build_ask_tool(channel), summarize=summarize_ask_operator))
        if self.memory_records_provider is not None:
            tools.append(build_recall_tool(self.memory_records_provider))
        if self.subagent_channel is not None:
            from .subagents import (
                build_spawn_tool,
                build_subagent_join_tool,
                build_subagent_read_tool,
                build_subagent_status_tool,
            )

            tools.append(build_spawn_tool(self.subagent_channel.spawn))
            tools.append(build_subagent_status_tool(self.subagent_channel.status))
            tools.append(build_subagent_read_tool(self.subagent_channel.read))
            # A non-blocking fan-out needs a way to collect it across rounds.
            tools.append(build_subagent_join_tool(self.subagent_channel.join))
            # 写子代理的落地点:显式应用(冲突检测在通道里)。只读部署也注册
            # 无害(没有写子代理就没有可应用的东西,通道会拒绝)。
            from .apply_changes import build_apply_child_changes_tool

            tools.append(build_apply_child_changes_tool(self.subagent_channel.apply_changes))
        if self.budget_channel is not None:
            from .budget import build_budget_extension_tool

            tools.append(build_budget_extension_tool(self.budget_channel.request, channel=self.budget_channel))
        return tools

    def apply_state(self, state: dict[str, Any]) -> None:
        """Resume hook. The sandbox *is* the durable state (files on disk);
        the in-memory world has nothing to re-derive from the event log."""

    # ------------------------------------------------------------ verification

    def verification_scope(self) -> "GeneralVerificationScope | None":
        """The scope the runtime uses to re-run the declared obligation."""
        if self.verification is None:
            return None
        return GeneralVerificationScope(self)

    def _snapshot_root(self) -> Path:
        return self.sandbox.root.parent / _SNAPSHOT_DIRNAME

    @staticmethod
    def _tree_measure(root: Path) -> tuple[int, int]:
        """(files, bytes) without following symlinks — a stat pass, not a read."""
        files = 0
        total = 0
        for entry in root.rglob("*"):
            if entry.is_symlink() or not entry.is_file():
                continue
            files += 1
            total += entry.stat().st_size
        return files, total

    @staticmethod
    def _tree_digest(root: Path) -> str:
        """A deterministic identity for the frozen tree: sorted (path, sha256).

        This is the answer to "which workspace state was tested?" — the copy's
        identity, derived after copying, so it describes what actually ran.
        """
        digest = hashlib.sha256()
        for entry in sorted(root.rglob("*")):
            if entry.is_symlink() or not entry.is_file():
                continue
            relative = entry.relative_to(root).as_posix()
            body = hashlib.sha256(entry.read_bytes()).hexdigest()
            digest.update(f"{relative}\0{body}\n".encode("utf-8"))
        return digest.hexdigest()

    def _freeze_workspace(self, artifact: Any) -> dict[str, Any]:
        """Copy the workspace to a snapshot and point the runner at it.

        Fail-closed throughout: if the copy cannot be made, is too large, or the
        artifact inside it does not match what the artifact verifier just
        accepted, the runtime must not report success — the honest outcome is
        "independent verification was unavailable", never a pass.
        """
        source = self.sandbox.root
        if not source.exists():
            raise AgentError("VERIFICATION_UNAVAILABLE", f"{source} does not exist")
        files, total = self._tree_measure(source)
        if total > MAX_VERIFICATION_SNAPSHOT_BYTES:
            raise AgentError(
                "VERIFICATION_UNAVAILABLE",
                f"the workspace holds {total} bytes, above the {MAX_VERIFICATION_SNAPSHOT_BYTES}-byte "
                "verification snapshot cap; independent verification was not performed",
            )
        snapshot = self._snapshot_root()
        try:
            if snapshot.exists():
                shutil.rmtree(snapshot)
            shutil.copytree(source, snapshot, symlinks=True)
        except OSError as error:
            raise AgentError(
                "VERIFICATION_UNAVAILABLE", f"cannot freeze the workspace for verification: {error}",
            ) from error

        artifact_check: dict[str, Any] = {"path": None, "sha256": None, "matched": None}
        path = str((artifact or {}).get("path") or "")
        expected = str((artifact or {}).get("sha256") or "")
        if path and expected:
            frozen = snapshot / path
            try:
                body = frozen.read_bytes()
            except OSError as error:
                raise AgentError(
                    "VERIFICATION_UNAVAILABLE",
                    f"verified artifact {path!r} is not readable inside the snapshot: {error}",
                ) from error
            actual = hashlib.sha256(body).hexdigest()
            artifact_check = {"path": path, "sha256": actual, "matched": actual == expected}
            if actual != expected:
                raise AgentError(
                    "VERIFICATION_UNAVAILABLE",
                    f"the snapshot's {path!r} hashes {actual[:12]}… but the verified artifact was "
                    f"{expected[:12]}… and the verification was refused rather than run against "
                    "a state it does not describe",
                )

        runner = self.command_runner
        if runner is None:
            raise AgentError("VERIFICATION_UNAVAILABLE", "this run has no command runner")
        if not hasattr(runner, "sandbox"):
            # A runner that cannot be pointed at the snapshot cannot give the
            # isolation the verification promise rests on, so refuse rather
            # than run the check against the live workspace.
            raise AgentError(
                "VERIFICATION_UNAVAILABLE",
                "this run's command runner cannot be redirected to a verification snapshot",
            )
        self._verification_restore = runner.sandbox
        runner.sandbox = WorkspaceSandbox(snapshot)
        self._verifying = True
        return {
            "files": files,
            "bytes": total,
            "sha256": self._tree_digest(snapshot),
            "artifact": artifact_check,
        }

    def _thaw_workspace(self) -> None:
        """Put the runner back and end the verification window."""
        self._verifying = False
        if self._verification_restore is not None and self.command_runner is not None:
            self.command_runner.sandbox = self._verification_restore
        self._verification_restore = None

    def _verify_declared_command(self, observation: Observation) -> dict[str, Any]:
        """Judge the runtime's own re-run of the declared obligation.

        Four conditions, all required, and each one rules out a way this could
        be faked: the run happened inside the verification window (not during
        ordinary task execution); the command is exactly the declared one; the
        exit code is known (a timeout is not a pass); and it equals the
        declared expectation.
        """
        obligation = self.verification
        if obligation is None:
            raise AgentError(
                "RESULT_INCOMPLETE",
                "no verification obligation was declared for this delegation",
            )
        if not self._verifying:
            # The distinction that matters: a command result recorded while the
            # task was executing is evidence, not verification.
            raise AgentError(
                "RESULT_INCOMPLETE",
                "a command result recorded during task execution is not a verification result",
            )
        declared = dict(obligation.arguments)
        actual = {key: value for key, value in dict(observation.arguments).items() if key != "timeout_seconds"}
        if actual != {key: value for key, value in declared.items() if key != "timeout_seconds"}:
            raise AgentError(
                "RESULT_INCOMPLETE",
                f"the observation is for {actual!r}, but the declared obligation is {declared!r}",
            )
        result = observation.result
        exit_code = result.get("exit_code")
        if exit_code is None:
            raise AgentError(
                "RESULT_VERIFICATION_FAILED",
                f"the verification command {obligation.name!r} produced no exit code "
                "(timeout or unknown outcome) and cannot be a pass",
            )
        expected = int(obligation.expect.get("exit_code", 0))
        if int(exit_code) != expected:
            raise AgentError(
                "RESULT_VERIFICATION_FAILED",
                f"the declared obligation {obligation.name!r} failed: exit code {exit_code}, "
                f"expected {expected}",
            )
        return {
            "verified": True,
            "verification": "command-result-recomputed",
            "result": {
                "name": obligation.name,
                "tool": observation.tool,
                "arguments": dict(observation.arguments),
                "exit_code": int(exit_code),
                "expect_exit_code": expected,
                "duration_ms": result.get("duration_ms"),
                "output_bytes": result.get("bytes"),
                "output_truncated": result.get("truncated"),
                "result_hash": observation.result_hash,
                "source": obligation.source,
                "content_truth": "runtime-observed-command-result",
            },
        }

    def verify_observation(self, observation: Observation) -> dict[str, Any]:
        """Judge one claimed result: a written file, or the runtime's own re-run.

        Two kinds of result are accepted, and they are deliberately different
        claims:

        * ``write_file`` — the *artifact* obligation. The recompute is the
          receipt's own currency: sha256 over the bytes on disk compared with
          the recorded after-hash. A file that was *legitimately edited later*
          (edit_file is a first-class capability) no longer matches its earlier
          write on disk, so the fallback re-derives the historical state from
          the git commit the receipt names. What this establishes is file state
          — never that the file's contents are true.
        * the declared command obligation, re-executed by the runtime inside a
          frozen snapshot (see :meth:`_verify_declared_command`). This one
          establishes a *result*: the declared check exits as declared.

        Anything else fails closed. In particular a command result recorded
        while the task was executing reaches neither branch with a pass — it is
        evidence on the chain, not a verification.
        """
        if observation.tool == VERIFICATION_TOOL:
            return self._verify_declared_command(observation)
        if observation.tool != "write_file":
            raise AgentError("RESULT_INCOMPLETE", f"{observation.tool!r} is not a result tool here")
        result = observation.result
        if not result.get("computed"):
            raise AgentError("RESULT_INCOMPLETE", "the write did not compute")
        relative = str(result.get("path") or observation.arguments.get("path") or "")
        record = self.sandbox.read(relative)
        if record["sha256"] == result.get("sha256_after"):
            return self._verified(record, "file-state-recomputed", result)
        commit = str(result.get("commit") or "")
        if commit:
            import hashlib
            import subprocess

            try:
                blob = subprocess.run(
                    ["git", "show", f"{commit}:{relative}"],
                    cwd=str(self.sandbox.root),
                    capture_output=True,
                    timeout=15,
                    check=True,
                ).stdout
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
                blob = None
            if blob is not None and hashlib.sha256(blob).hexdigest() == result.get("sha256_after"):
                return self._verified(record, "git-history-recomputed", result)
        raise AgentError(
            "RESULT_VERIFICATION_FAILED",
            f"{relative!r} on disk hashes {record['sha256'][:12]}… but the "
            f"observation recorded {str(result.get('sha256_after'))[:12]}… "
            "and no git state matches that hash",
        )

    @staticmethod
    def _verified(record: dict[str, Any], verification: str, result: dict[str, Any]) -> dict[str, Any]:
        return {
            "verified": True,
            "verification": verification,
            "result": {
                "path": record["path"],
                "sha256": record["sha256"],
                "bytes": record["bytes"],
                "commit": result.get("commit", ""),
                # Says exactly what was recomputed. It is not a claim that the
                # file's contents are accurate — see the evidence labels the
                # loop attaches to the terminal result.
                "content_truth": "runtime-verified-file-state",
            },
        }


class GeneralVerificationScope:
    """The workspace-freezing half of a declared obligation.

    A thin adapter: it owns no state of its own beyond the world it belongs to,
    so there is exactly one place that knows how this domain freezes a
    workspace, and the kernel never learns what a sandbox is.
    """

    def __init__(self, world: GeneralWorld) -> None:
        if world.verification is None:  # pragma: no cover - guarded by the caller
            raise AgentError("RESULT_INCOMPLETE", "no verification obligation was declared")
        self.world = world
        self.obligation = world.verification
        self.evidence: dict[str, Any] = {}

    def prepare(self, artifact: dict[str, Any] | None) -> dict[str, Any]:
        self.evidence = self.world._freeze_workspace(artifact)
        return dict(self.evidence)

    def release(self) -> None:
        self.world._thaw_workspace()
