"""Unified, derived delivery view for one run (``fcode.delivery/v1``).

The runtime already stores the facts in several places: the event chain and
trace (writes, goal verdict, result), ``project.json`` (project changes), the
workspace (live bytes), and delivery receipts (apply/revert/publish). This
module adds *no* new store: it projects those facts into one item list so every
surface (Work, Chat mirror, rail, artifact workspace, Governance) can agree on
what exists, what was verified, and by whom.

Truth labels are deliberately narrow:

* ``verified`` — the host verified the requested deliverable (goal probe, or
  capability quality pass), or the runtime recomputed the file state of a
  general run's result.
* ``changed`` / ``deleted`` — a project diff (or an explicit ``check=True``
  freshness check) found the file changed or gone.
* ``written`` — a write receipt exists, but no independent acceptance.
* ``unverified`` / ``missing`` / ``delegated`` — copied from the goal verdict.

``check=True`` re-probes the live workspace and returns the observation in the
response; it never rewrites ``trace.json`` or the chain.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .tools.general.artifact_probe import CLASSIFY_EXTENSIONS, _inside, probe_artifact
from .tools.general.video_probe import MAX_VIDEO_BYTES

__all__ = [
    "DELIVERY_VERSION",
    "build_delivery",
    "classify_path",
    "preview_media",
]

DELIVERY_VERSION = "fcode.delivery/v1"

_ROLE_RANK = {"supporting": 0, "report": 1, "changed": 2, "deliverable": 3}
_MEDIA = {
    "html": ("html", "htm", "svg"),
    "image": ("png", "jpg", "jpeg", "webp", "bmp", "gif"),
    "video": ("mp4", "webm", "mov", "m4v", "mkv", "avi"),
    "audio": ("mp3", "wav", "ogg", "m4a", "flac", "aac"),
}
_TEXT_EXT = (
    "md", "markdown", "txt", "py", "js", "ts", "tsx", "jsx", "css", "json",
    "csv", "tsv", "yaml", "yml", "toml", "xml", "sh", "sql", "patch", "diff",
    "pdf", "docx", "xlsx", "xls", "rtf", "log", "ini",
)
_WRITE_TOOLS = ("write_file", "edit_file")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def classify_path(path: Any) -> str:
    """One extension → kind classifier shared by the projector and probes."""
    text = str(path or "")
    if "." not in text:
        return "file"
    ext = text.rsplit(".", 1)[-1].lower()
    return CLASSIFY_EXTENSIONS.get(ext, "file")


def preview_media(path: Any) -> str:
    text = str(path or "")
    ext = text.rsplit(".", 1)[-1].lower() if "." in text else ""
    for media, extensions in _MEDIA.items():
        if ext in extensions:
            return media
    if ext in _TEXT_EXT:
        return "text"
    return "none"


def _legacy_video(row: dict[str, Any]) -> bool:
    """A verified video row without frame sampling is a legacy header claim."""
    if str(row.get("status") or "") != "verified":
        return False
    evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
    kind = row.get("kind") or evidence.get("kind")
    if kind != "video":
        return False
    video = evidence.get("video") if isinstance(evidence.get("video"), dict) else {}
    return not (evidence.get("probe") == "host-video-frames"
                and int(video.get("sampledFrames") or 0) >= 2)


_RECOMPUTED_VERIFICATIONS = {
    "file-state-recomputed", "git-history-recomputed", "command-result-recomputed",
}


def _result_verified(result: dict[str, Any], status: str) -> bool:
    """Whether the stored result carries a host recomputation pass.

    Multi-result traces carry top-level ``verified: true``; single-result
    traces copy the verified result dict into ``result`` and only carry
    ``verification`` / ``file_state`` = ``*-recomputed``. An explicit boolean
    False is always respected (it marks a conflicting/failed verification).
    """
    if status != "succeeded":
        return False
    flag = result.get("verified")
    if isinstance(flag, bool):
        return flag
    marker = str(result.get("verification") or result.get("file_state") or "")
    return marker in _RECOMPUTED_VERIFICATIONS


def _verification(kind: str = "none", verifier: str = "none", *,
                  verified_at: str = "", event_sequence: int | None = None,
                  reason: str = "", source: str = "") -> dict[str, Any]:
    return {
        "kind": kind,
        "verifier": verifier,
        "verifiedAt": verified_at,
        "eventSequence": event_sequence,
        "reason": reason,
        "source": source,
    }


def _digest(value: Any) -> str:
    text = str(value or "").lower()
    return text if re.fullmatch(r"[0-9a-f]{64}", text) else ""


def _expected(sha256: Any = None, bytes_: Any = None, fmt: Any = None,
              commit: Any = None, source: str = "") -> dict[str, Any]:
    size = int(bytes_) if isinstance(bytes_, (int, float)) and not isinstance(bytes_, bool) else None
    return {
        "sha256": _digest(sha256),
        "bytes": size,
        "format": str(fmt or ""),
        "commit": str(commit or ""),
        "source": source,
    }


def _latest_receipt(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    """An array position is not a receipt sequence, including within a batch."""
    if len(records) < 2:
        return records[0] if records else None
    for key in ("eventSequence", "round"):
        if all(r.get(key) and r[key] > 0 for r in records):
            last = max(r[key] for r in records)
            candidates = [r for r in records if r[key] == last]
            return candidates[0] if len(candidates) == 1 else None
    return None


def _resolve_expected(base: dict[str, Any], entries: list[dict[str, Any]],
                      records: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind one identity before looking at live bytes. Never splice two versions."""
    if base["source"] == "conflict":
        return base
    latest = _latest_receipt(records)
    results = {e["sha256"] for e in entries if e["sha256"]}
    receipts = {_digest(r.get("sha256")) for r in records}
    receipt = _digest(latest.get("sha256")) if latest else ""
    digest = base["sha256"]
    source = base["source"]
    if not digest:
        versions = results | (receipts - {""})
        if versions and "" in receipts and not receipt:
            # An older digest says nothing about a later write with no digest.
            return _expected(source="conflict")
        if len(versions) > 1:
            if not receipt or (results and receipt not in results):
                return _expected(source="conflict")
            digest, source = receipt, "write-receipt"
        elif versions:
            digest, = versions
            source = "result" if results else "write-receipt"
        elif latest:
            return _expected(bytes_=latest.get("bytes"), fmt=base["format"],
                             commit=latest.get("commit"), source="write-receipt")
        elif not entries:
            return base

    matching = [e for e in entries if e["sha256"] == digest]
    bound = base["sha256"] == digest and bool(digest)
    exact = latest if latest and receipt == digest else {}

    def metadata(key: str, empty: Any) -> Any:
        if bound and base[key] not in (None, ""):
            return base[key]
        if exact.get(key) not in (None, ""):
            return exact[key]
        values = {e[key] for e in matching if e[key] not in (None, "")}
        return values.pop() if len(values) == 1 else empty

    return _expected(digest, metadata("bytes", None), base["format"],
                     metadata("commit", ""), source or ("result" if entries else "write-receipt"))


def _terminal_time(trace: dict[str, Any]) -> tuple[str, int | None]:
    terminal = trace.get("terminal") if isinstance(trace.get("terminal"), dict) else {}
    sequence = terminal.get("sequence")
    seq = int(sequence) if isinstance(sequence, (int, float)) else None
    events = trace.get("events") if isinstance(trace.get("events"), list) else []
    for event in reversed(events):
        if not isinstance(event, dict):
            continue
        if seq is not None and int(event.get("sequence") or 0) > seq:
            continue
        if str(event.get("type") or "").startswith("task_") or event.get("type") in (
                "verification_result", "verification_failed"):
            return str(event.get("at") or ""), seq
    return "", seq


def _history_from_events(trace: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    history: dict[str, list[dict[str, Any]]] = {}
    for event in trace.get("events") or []:
        if not isinstance(event, dict) or event.get("type") != "tool_succeeded":
            continue
        detail = (event.get("payload") or {}).get("detail") or {}
        if not isinstance(detail, dict):
            continue
        tool = str(detail.get("tool") or "")
        if tool not in _WRITE_TOOLS:
            continue
        result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
        if result.get("changed") is False:
            continue
        args = detail.get("arguments") if isinstance(detail.get("arguments"), dict) else {}
        path = _normalize_path(result.get("path") or args.get("path"))
        if not path:
            continue
        history.setdefault(path, []).append({
            "round": int(detail.get("round") or 0),
            "tool": tool,
            "eventSequence": int(event.get("sequence") or 0),
            "sha256": str(result.get("sha256_after") or result.get("sha256") or ""),
            "bytes": int(result["bytes"]) if isinstance(result.get("bytes"), (int, float)) else None,
            "commit": str(result.get("commit") or ""),
        })
    return history


def _history_from_rounds(trace: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    history: dict[str, list[dict[str, Any]]] = {}
    rounds = trace.get("rounds") if isinstance(trace.get("rounds"), list) else []
    for round_ in rounds:
        if not isinstance(round_, dict):
            continue
        batch = round_.get("observations")
        observations = batch if isinstance(batch, list) and len(batch) > 0 else [round_.get("observation")]
        for observation in observations:
            if not isinstance(observation, dict):
                continue
            tool = str(observation.get("tool") or "")
            if tool not in _WRITE_TOOLS:
                continue
            result = observation.get("result") if isinstance(observation.get("result"), dict) else {}
            if result.get("changed") is False:
                continue
            args = observation.get("arguments") if isinstance(observation.get("arguments"), dict) else {}
            path = _normalize_path(result.get("path") or args.get("path"))
            if not path:
                continue
            history.setdefault(path, []).append({
                "round": int(round_.get("index") or 0),
                "tool": tool,
                "eventSequence": None,
                "sha256": str(result.get("sha256_after") or result.get("sha256") or ""),
                "bytes": int(result["bytes"]) if isinstance(result.get("bytes"), (int, float)) else None,
                "commit": str(result.get("commit") or ""),
            })
    return history


def _project_delivery_state(run_dir: Path) -> dict[str, Any]:
    apply_receipt = _read_json(run_dir / "apply.json")
    revert_receipt = _read_json(run_dir / "revert.json")
    publish_receipt = _read_json(run_dir / "publish.json")
    applied = bool(apply_receipt.get("applied_at"))
    reverted = bool(revert_receipt.get("reverted_at"))
    if not applied:
        stage = "not-applied"
    elif reverted:
        stage = "reverted"
    elif publish_receipt.get("pr_created"):
        stage = "pull-request"
    elif publish_receipt.get("pushed_at"):
        stage = "pushed"
    elif (apply_receipt.get("mode") or "") == "branch":
        stage = "branch"
    else:
        stage = "applied"
    return {
        "stage": stage,
        "applied": applied,
        "reverted": reverted,
        "mode": apply_receipt.get("mode"),
        "branch": apply_receipt.get("branch"),
        "commit": apply_receipt.get("commit"),
        "pushed": bool(publish_receipt.get("pushed_at")),
        "pullRequest": publish_receipt.get("pr_url") or "",
        "compareUrl": publish_receipt.get("compare_url") or "",
    }


def delivery_result(trace: dict[str, Any]) -> dict[str, Any]:
    """Read a terminal result or a chained, non-authoritative partial record."""
    terminal = trace.get("terminal")
    if not isinstance(terminal, dict):
        return {}
    if isinstance(terminal.get("result"), dict):
        return terminal["result"]
    events = trace.get("events")
    if (terminal.get("status") not in ("failed", "denied", "recovery_required")
            or not isinstance(events, list) or not events):
        return {}
    last = events[-1]
    if (not isinstance(last, dict) or last.get("type") != "capability_partial"
            or last.get("sequence") != len(events) or terminal.get("sequence") != len(events)
            or not isinstance(last.get("payload"), dict)):
        return {}
    detail = last["payload"].get("detail")
    return detail if isinstance(detail, dict) and detail.get("verified") is False else {}


def build_delivery(run_dir: str | Path, trace: dict[str, Any] | None = None, *,
                   check: bool = False) -> dict[str, Any]:
    """Project one run into the ``fcode.delivery/v1`` view.

    Pure derivation from ``trace.json`` + ``project.json`` + workspace +
    receipts. ``check=True`` adds a live ``observed`` probe per item and
    downgrades mismatched ``verified`` items to ``changed``/``deleted``.
    """
    run_dir = Path(run_dir)
    if trace is None:
        trace = _read_json(run_dir / "trace.json")
    if not isinstance(trace, dict):
        trace = {}
    project_doc = _read_json(run_dir / "project.json")
    project = trace.get("project") if isinstance(trace.get("project"), dict) else {}
    if not project:
        project = project_doc
    task = trace.get("task") if isinstance(trace.get("task"), dict) else {}
    spec = ((task.get("binding") or {}).get("spec")
            if isinstance(task.get("binding"), dict) else {}) or {}
    if not isinstance(spec, dict):
        spec = {}
    terminal = trace.get("terminal") if isinstance(trace.get("terminal"), dict) else {}
    status = str(terminal.get("status") or task.get("status") or "")
    result = delivery_result(trace)
    failure = terminal.get("failure") if isinstance(terminal.get("failure"), dict) else {}
    contract = spec.get("goalContract") if isinstance(spec.get("goalContract"), dict) else None
    verdict = result.get("goal") if isinstance(result.get("goal"), dict) else (
        failure.get("goal") if isinstance(failure.get("goal"), dict) else None)
    verdict_source = "succeeded" if isinstance(result.get("goal"), dict) else (
        "failure" if isinstance(failure.get("goal"), dict) else "none")

    is_project = bool(trace.get("project") or project_doc or spec.get("project"))
    quality = result.get("quality") if isinstance(result.get("quality"), dict) else (
        project.get("quality") if isinstance(project.get("quality"), dict) else None)
    if quality is None and isinstance(project_doc.get("quality"), dict):
        quality = project_doc.get("quality")
    motion = result.get("motion_verification") if isinstance(result.get("motion_verification"), dict) else None
    if is_project:
        authority = "project"
    elif quality is not None or motion is not None or isinstance(result.get("artifact"), dict):
        authority = "capability"
    else:
        authority = "general"

    verified_at, terminal_seq = _terminal_time(trace)
    history_map = _history_from_events(trace)
    if not history_map:
        history_map = _history_from_rounds(trace)

    preview_notes = _read_json(run_dir / "media-previews" / "notes.json")
    items: dict[str, dict[str, Any]] = {}
    ranks: dict[str, int] = {}

    def touch(path: str, role: str = "supporting") -> dict[str, Any]:
        path = _normalize_path(path)
        item = items.get(path)
        if item is None:
            note = preview_notes.get(path) if isinstance(preview_notes.get(path), dict) else {}
            item = {
                "path": path,
                "kind": classify_path(path),
                "role": role,
                "required": False,
                "deliverableId": "",
                "state": "written",
                "verification": _verification(),
                "file_state": None,
                "evidence": [],
                "expected": _expected(),
                "observed": None,
                "history": [],
                "preview": {
                    "media": preview_media(path),
                    "derivedNote": str(note.get("note") or "") or None,
                },
            }
            items[path] = item
            ranks[path] = 5
        elif _ROLE_RANK.get(role, 0) > _ROLE_RANK.get(item.get("role"), 0):
            item["role"] = role
        return item

    def set_primary(item: dict[str, Any], state: str, verification: dict[str, Any],
                    rank: int) -> None:
        """Keep the highest-authority verdict; lower layers stay in evidence."""
        path = item["path"]
        if rank >= ranks.get(path, 0):
            item["state"] = state
            item["verification"] = verification
            ranks[path] = rank

    def add_evidence(item: dict[str, Any], source: str, state: str,
                     verification: dict[str, Any], identity: dict[str, Any] | None = None) -> None:
        item["evidence"].append({
            **(identity or {}),
            "source": source,
            "state": state,
            "verification": dict(verification),
        })

    # 1. Goal verdict rows (the only place a "required deliverable" exists).
    required_rows: list[dict[str, Any]] = []
    if isinstance(verdict, dict):
        required_rows = [row for row in (verdict.get("required") or []) if isinstance(row, dict)]
    for row in required_rows:
        evidence = row.get("evidence") if isinstance(row.get("evidence"), dict) else {}
        row_status = str(row.get("status") or "missing")
        path = _normalize_path(evidence.get("path") or row.get("path"))
        if not path:
            continue
        item = touch(path, "deliverable")
        item["required"] = bool(row.get("required", True))
        item["deliverableId"] = str(row.get("id") or "")
        if row_status == "verified":
            if _legacy_video(row):
                state = "unverified"
                verification = _verification(
                    "legacy-video-header", "artifact_probe", verified_at=verified_at,
                    event_sequence=terminal_seq,
                    reason="历史记录只有容器头信息，缺少抽帧证据", source="goal",
                )
            else:
                state = "verified"
                video = evidence.get("video") if isinstance(evidence.get("video"), dict) else {}
                kind = ("host-probe-video-frames"
                        if evidence.get("probe") == "host-video-frames"
                        else "host-header")
                verification = _verification(
                    kind, "artifact_probe", verified_at=verified_at,
                    event_sequence=terminal_seq, reason="", source="goal",
                )
                goal = _expected(evidence.get("sha256"), evidence.get("bytes"),
                                 evidence.get("format"), source="goal-probe")
                prior = item["expected"]
                if prior["sha256"] and goal["sha256"] and prior["sha256"] != goal["sha256"]:
                    item["expected"] = _expected(source="conflict")
                elif not prior["sha256"] and prior["source"] != "conflict":
                    item["expected"] = goal
                if video.get("sampledFrames"):
                    verification["sampledFrames"] = int(video["sampledFrames"])
        elif row_status == "delegated":
            state = "delegated"
            verification = _verification(
                "delegated", "artifact_probe", verified_at=verified_at,
                event_sequence=terminal_seq, reason=str(row.get("reason") or ""),
                source="goal",
            )
        elif row_status == "unverified":
            state = "unverified"
            verification = _verification(
                "none", "artifact_probe", verified_at=verified_at,
                event_sequence=terminal_seq, reason=str(row.get("reason") or ""),
                source="goal",
            )
        else:  # missing
            state = "missing"
            verification = _verification(
                "none", "artifact_probe", verified_at=verified_at,
                event_sequence=terminal_seq, reason=str(row.get("reason") or ""),
                source="goal",
            )
        set_primary(item, state, verification, 100)
        add_evidence(item, "goal", state, verification,
                     _expected(evidence.get("sha256"), evidence.get("bytes"), evidence.get("format")))

    # 2. Workspace inventory from the goal probe (supporting files only).
    if isinstance(verdict, dict):
        for entry in verdict.get("artifacts") or []:
            if not isinstance(entry, dict):
                continue
            path = _normalize_path(entry.get("path"))
            if not path or path in items:
                continue
            item = touch(path, "supporting")
            state = "written"
            verification = _verification(
                "none", "none", verified_at=verified_at, event_sequence=terminal_seq,
                reason="未作为最终交付物验收", source="goal-inventory",
            )
            set_primary(item, state, verification, 20)
            add_evidence(item, "goal-inventory", state, verification)
            item["expected"] = _expected(bytes_=entry.get("bytes"), fmt=entry.get("kind"),
                                         source="goal-inventory")

    # 3. Project diff: every changed file, deletions included.
    if is_project and isinstance(project.get("filesChanged"), list):
        report_name = str(project.get("reportExcluded") or "FCODE_RESULT.md")
        for entry in project.get("filesChanged") or []:
            if not isinstance(entry, dict):
                continue
            path = _normalize_path(entry.get("path"))
            if not path:
                continue
            deleted = str(entry.get("status") or "").upper().startswith("D")
            role = "report" if path == report_name else "changed"
            item = touch(path, role)
            state = "deleted" if deleted else "changed"
            verification = _verification(
                "none", "project-diff", verified_at=verified_at,
                event_sequence=terminal_seq,
                reason="项目隔离副本差异（status %s）；是否完成由独立验证命令决定"
                       % str(entry.get("status") or ""),
                source="project-diff",
            )
            set_primary(item, state, verification, 80)
            add_evidence(item, "project-diff", state, verification)

    # 4. Result entries: file-state recomputation (general) or capability host quality.
    by_path: dict[str, list[dict[str, Any]]] = {}
    rows = result.get("results") if isinstance(result.get("results"), list) else [result]
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        path = _normalize_path(row.get("path"))
        if path:
            identity = _expected(row.get("sha256"), row.get("bytes"), commit=row.get("commit"),
                                 source="result")
            by_path.setdefault(path, []).append(dict(identity, index=index))
    artifact = result.get("artifact") if isinstance(result.get("artifact"), dict) else None
    report_name = str(project.get("reportExcluded") or "FCODE_RESULT.md")
    quality_status = str((quality or {}).get("status") or "")
    primary_path = _normalize_path((artifact or {}).get("path"))
    if not primary_path and motion and isinstance(motion.get("artifacts"), list):
        for entry in motion["artifacts"]:
            if isinstance(entry, dict) and entry.get("path"):
                primary_path = _normalize_path(entry.get("path"))
                break
    quality_passed = (quality_status == "pass" if quality is not None
                      else _result_verified(result, status))
    artifact_identity = None
    if artifact and _normalize_path(artifact.get("path")):
        by_path.setdefault(primary_path, [])
        artifact_identity = _expected(artifact.get("sha256"), artifact.get("bytes"),
                                      (quality or {}).get("format"), artifact.get("commit"), "capability")
    for path, entries in by_path.items():
        is_report = path == report_name or path == "FCODE_RESULT.md"
        role = "report" if is_report else ("changed" if is_project else "deliverable")
        item = touch(path, role)
        base = item["expected"]
        primary = path == primary_path
        accepted = status == "succeeded" and primary and not is_report and quality_passed
        if (primary and artifact_identity and not base["sha256"] and base["source"] != "conflict"
                and (accepted or not entries)):
            base = artifact_identity
        entry = _resolve_expected(base, entries, history_map.get(path, []))
        item["expected"] = entry
        conflict = entry["source"] == "conflict"
        for row in entries:
            row["selected"] = bool(entry["sha256"] and row["sha256"] == entry["sha256"])
        if is_project or authority == "capability":
            # Result records alone cannot confer command or quality acceptance.
            for row in entries:
                add_evidence(item, "result", "written", _verification(source="result"), row)
        if is_project:
            continue
        if authority == "capability":
            if accepted and not conflict:
                state = "verified"
                verification = _verification(
                    "motion-quality" if quality is not None else "file-state-recomputed",
                    "capability", verified_at=verified_at, event_sequence=terminal_seq,
                    reason="", source="capability",
                )
            elif status != "succeeded":
                state = "written"
                verification = _verification(
                    "tool-receipt", "write_file", verified_at=verified_at,
                    event_sequence=terminal_seq,
                    reason="运行未完成；仅记录写入收据", source="capability",
                )
            elif is_report:
                state = "written"
                verification = _verification(
                    "none", "capability", verified_at=verified_at,
                    event_sequence=terminal_seq, reason="交付说明，不是独立验收对象",
                    source="capability",
                )
            elif path == primary_path:
                issues = (quality or {}).get("issues")
                state = "unverified"
                verification = _verification(
                    "motion-quality" if quality is not None else "none",
                    "capability", verified_at=verified_at, event_sequence=terminal_seq,
                    reason=("交付版本存在冲突" if conflict else
                            "; ".join(str(x) for x in issues[:3]) if isinstance(issues, list)
                            else "质量检查未通过"), source="capability",
                )
            else:
                state = "written"
                verification = _verification(
                    "none", "capability", verified_at=verified_at,
                    event_sequence=terminal_seq, reason="辅助产物，未单独验收",
                    source="capability",
                )
            set_primary(item, state, verification, 90)
            add_evidence(item, "capability", state, verification,
                         artifact_identity if primary else None)
            continue
        # General authority: the stored result is file consistency evidence,
        # never a content/goal acceptance. Keep it in its own layer so a
        # lower-level hash recompute cannot overwrite a goal verdict.
        compatible = not entry["sha256"] or any(row["selected"] for row in entries)
        verified_result = (_result_verified(result, status)
                           and not is_report and not conflict and compatible)
        kind = str(result.get("verification") or result.get("file_state")
                   or "file-state-recomputed")
        reason = "" if verified_result else (
            "运行未完成或文件状态未复核" if status != "succeeded" else "仅记录写入收据")
        if conflict:
            reason = "同一路径存在多个版本，无法确定最终交付摘要"
        elif not compatible:
            reason = "文件复核记录与选定版本不一致"
        verification = _verification(
            kind, "world.verify_observation", verified_at=verified_at,
            event_sequence=terminal_seq, reason=reason, source="result",
        )
        item["file_state"] = {
            "kind": kind,
            "verifier": "world.verify_observation",
            "verified": bool(verified_result),
            "sha256": entry["sha256"] if compatible else "",
            "bytes": entry["bytes"] if compatible else None,
            "commit": entry["commit"] if compatible else "",
            "verifiedAt": verified_at,
            "eventSequence": terminal_seq,
            "reason": reason,
        }
        result_state = ("verified" if verified_result
                        else ("unverified" if status == "succeeded" else "written"))
        set_primary(item, result_state, verification, 50)
        for row in entries:
            row_state = result_state if row["selected"] or not entry["sha256"] else "unverified"
            add_evidence(item, "result", row_state, verification, row)

    # 5. Attach write history and fill the expected identity from receipts.
    # A failed/legacy run with no store verdict still keeps observable writes.
    if not is_project:
        for path in history_map:
            if path in items:
                continue
            item = touch(path, "supporting")
            verification = _verification(
                "none", "write_file", verified_at=verified_at, event_sequence=terminal_seq,
                reason="仅记录写入收据，未作为最终交付物验收", source="write-receipt",
            )
            set_primary(item, "written", verification, 10)
    for path, item in items.items():
        records = history_map.get(path) or []
        item["history"] = records
        if path not in by_path and records:
            item["expected"] = _resolve_expected(item["expected"], [], records)

    # 6. Project block + operator receipts.
    project_block: dict[str, Any] | None = None
    if is_project:
        project_block = {
            "name": str(project.get("name") or ""),
            "source": str(project.get("source") or ""),
            "filesChanged": [
                {"status": str(entry.get("status") or ""), "path": _normalize_path(entry.get("path"))}
                for entry in (project.get("filesChanged") or []) if isinstance(entry, dict)
            ],
            "stat": str(project.get("stat") or ""),
            "patchBytes": int(project.get("patchBytes") or 0),
            "patchAvailable": (run_dir / "changes.patch").is_file(),
            "reportExcluded": report_name,
            "quality": project.get("quality") if isinstance(project.get("quality"), dict) else None,
            "delivery": _project_delivery_state(run_dir),
            "verification": {
                "kind": "command-result-recomputed"
                        if result.get("obligations") or result.get("result_truth") == "runtime-recomputed-command-result"
                        else "none",
                "obligations": result.get("obligations") if isinstance(result.get("obligations"), list) else [],
                "resultTruth": str(result.get("result_truth") or ""),
            },
        }

    # 7. Optional live freshness check (never persisted into trace.json).
    # `observed` is the current-world layer; it never rewrites stored
    # verification. Only a true mismatch/missing file downgrades state; an
    # unreadable/oversized file or an unavailable workspace keeps history and
    # says why it could not be observed.
    now = _now()
    workspace = run_dir / "workspace"
    if check:
        try:
            workspace_ready = workspace.is_dir() and not workspace.is_symlink()
        except OSError:
            workspace_ready = False
        for item in items.values():
            path = item["path"]
            if not path:
                continue
            expected = item["expected"]
            expected_sha = str(expected.get("sha256") or "")
            expected_bytes = expected.get("bytes")
            prior_state = item["state"]
            observed = {
                "checkedAt": now,
                "status": "",
                "exists": None,
                "sha256": "",
                "bytes": 0,
                "matches": None,
                "format": "",
                "probe": "",
                "verified": False,
                "reason": "",
                "historicalState": prior_state,
            }
            if not workspace_ready:
                observed.update(
                    status="workspace_unavailable", exists=None, matches=None,
                    reason="工作区不存在或不可读（无法观测当前文件）",
                )
                item["observed"] = observed
                continue
            target = _inside(workspace, path)
            if target is None:
                observed.update(
                    status="unreadable", exists=None, matches=None,
                    reason="路径不在工作区内或无法解析",
                )
                item["observed"] = observed
                continue
            try:
                present = target.exists()
                is_link = target.is_symlink()
                is_file = present and target.is_file() and not is_link
            except OSError:
                present, is_link, is_file = False, False, False
            if not present and not is_link:
                observed.update(
                    status="missing", exists=False,
                    matches=False if expected_sha else None,
                    reason="文件不存在",
                )
                item["observed"] = observed
                if expected_sha or expected_bytes is not None:
                    if prior_state not in ("missing", "delegated"):
                        item["state"] = "deleted"
                continue
            try:
                size = target.stat().st_size if is_file else 0
            except OSError:
                size = 0
            kind = item.get("kind") or classify_path(path)
            if is_file and kind == "video" and size > MAX_VIDEO_BYTES:
                observed.update(
                    status="too_large", exists=True, bytes=int(size), matches=None,
                    reason="原视频超过 512 MiB 验收上限（文件存在，未读取/未摘要）",
                )
                item["observed"] = observed
                continue
            if not is_file:
                observed.update(
                    status="unreadable", exists=True, matches=None,
                    reason="目标存在但不是可读的普通文件",
                )
                item["observed"] = observed
                continue
            probe = probe_artifact(workspace, path)
            actual = str(probe.get("sha256") or "")
            if not actual:
                observed.update(
                    status="unreadable", exists=True, bytes=int(size), matches=None,
                    format=str(probe.get("format") or ""),
                    probe=str(probe.get("probe") or ""),
                    reason=str(probe.get("reason") or "存在但无法读取或计算摘要"),
                )
                item["observed"] = observed
                continue
            matches = bool(actual == expected_sha) if expected_sha else None
            observed_status = "present" if matches is None else ("match" if matches else "mismatch")
            observed.update(
                status=observed_status, exists=True, sha256=actual,
                bytes=int(probe.get("bytes") or size), matches=matches,
                format=str(probe.get("format") or ""),
                probe=str(probe.get("probe") or ""),
                verified=bool(probe.get("verified")),
                reason=str(probe.get("reason") or ""),
            )
            item["observed"] = observed
            if observed_status == "mismatch":
                item["state"] = "changed"

    required = [row for row in required_rows]
    goal_block = None
    if contract is not None or verdict is not None:
        goal_block = {
            "contract": contract,
            "satisfied": (bool(verdict.get("satisfied")) if isinstance(verdict, dict) else None),
            "required": required,
            "summary": str(verdict.get("summary") or "") if isinstance(verdict, dict) else "",
            "verdictSource": verdict_source,
        }

    run_name = run_dir.name
    sources = {
        "trace": f"runs/{run_name}/trace.json" if (run_dir / "trace.json").is_file() else "",
        "task": f"runs/{run_name}/task.sqlite" if (run_dir / "task.sqlite").is_file() else "",
        "workspace": f"runs/{run_name}/workspace" if workspace.is_dir() else "",
        "project": f"runs/{run_name}/project.json" if (run_dir / "project.json").is_file() else "",
        "patch": f"runs/{run_name}/changes.patch" if (run_dir / "changes.patch").is_file() else "",
        "receipts": [name for name in
                     ("apply.json", "revert.json", "publish.json", "apply-backup/manifest.json")
                     if (run_dir / name).exists()],
    }
    return {
        "version": DELIVERY_VERSION,
        "runId": run_name,
        "generatedAt": now,
        "status": status,
        "authority": authority,
        "goal": goal_block,
        "items": list(items.values()),
        "project": project_block,
        "quality": quality,
        "sources": sources,
    }
