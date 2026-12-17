"""Canonical execution contract for a task objective.

Every admission entry (Work clarifier, Chat confirmation, direct API, scheduled
fire) must describe the same objective with the same execution capabilities.
This module owns that decision once; entry points call it instead of carrying
their own keyword rules or dropping profile fields.

The classification is deliberately narrow: only single-file HTML/Canvas/SVG/CSS
motion deliverables receive a motion profile. Repository projects, scripts and
research contracts keep their own specs untouched.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from .goal_contract import (
    goal_contract_for,
    normalize_goal_contract,
    origin_user_goal,
)

__all__ = [
    "GENERAL_TEMPLATE",
    "MOTION_CANVAS_PROFILE",
    "MOTION_DECLARATIVE_PROFILE",
    "MOTION_PROFILES",
    "MOTION_TOOLSET",
    "motion_implementation",
    "resolve_task_contract",
    "validate_contract_fields",
]

GENERAL_TEMPLATE = "general-research"

#: Six tools cover the whole narrow motion loop: inspect the seeded/written
#: file, write/edit it, run the local verifier and run the deterministic
#: motion check. ``submit_plan`` is supplied by the prompt profile.
MOTION_TOOLSET = (
    "ls_workspace", "read_file_raw", "write_file", "edit_file", "run_command",
    "motion_check",
)

MOTION_DECLARATIVE_PROFILE = "motion-render"
MOTION_CANVAS_PROFILE = "motion-canvas"
MOTION_PROFILES = (MOTION_DECLARATIVE_PROFILE, MOTION_CANVAS_PROFILE)

_ANIMATION_INTENT = re.compile(
    r"动画|动效|循环播放|animation|animate|keyframes|requestAnimationFrame|\braf\b",
    re.IGNORECASE,
)
_NO_ANIMATION = re.compile(
    r"(?:不要|不需要|无需|禁止|不含|无|不用|去掉|取消|禁用)\s*(?:任何|使用|添加|做|播放)?\s*(?:动画|动效)"
    r"|(?:\bno\b|\bwithout\b|do not|don't)\s+(?:any\s+)?(?:animat\w*|motion)"
    r"|\bnon[- ]animated\b",
    re.IGNORECASE,
)
_CANVAS_INTENT = re.compile(
    r"(?:(?a:\bcanvas\b)|requestAnimationFrame|\bra[fF]\b|getContext\s*\(\s*['\"]2d)",
    re.IGNORECASE,
)
_DECLARATIVE_INTENT = re.compile(
    r"(?a:\b(?:svg|css|keyframes)\b)|@keyframes|(?:单文件|single[- ]file).{0,24}html",
    re.IGNORECASE,
)


def motion_implementation(objective: str) -> str | None:
    """Return ``"canvas"``, ``"declarative"`` or ``None`` for an objective.

    ``canvas`` wins when the goal explicitly asks for Canvas/requestAnimationFrame
    even if it also allows SVG: the implementation may still end up SVG at
    validation time (the discriminator reads the artifact), but the execution
    contract must not force a CSS/SVG-only scaffold onto a Canvas request.
    """
    text = str(objective or "")
    # A canvas or a self-contained HTML page is not itself a motion goal.
    if _NO_ANIMATION.search(text) or not _ANIMATION_INTENT.search(text):
        return None
    if _CANVAS_INTENT.search(text):
        return "canvas"
    if _DECLARATIVE_INTENT.search(text):
        return "declarative"
    return None


def _has_explicit_other_contract(spec: dict[str, Any]) -> bool:
    """Project, script, or coding-contract tasks keep their explicit contract."""
    return any(
        spec.get(key)
        for key in (
            "project", "project_id", "verification", "scriptPath", "codingContract",
        )
    ) or spec.get("mode") in ("subagent",)


def resolve_task_contract(
    template: str,
    objective: str,
    spec: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return the canonical spec for this objective; never mutates the input.

    ``None`` remains ``None`` when nothing was requested and nothing is derived,
    so callers that intentionally omitted a spec keep their historical shape.
    """
    if spec is not None and not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    base = dict(spec or {})
    if template != GENERAL_TEMPLATE:
        return base if spec is not None else None
    # Reject malformed overrides before inference can erase the evidence.
    validate_contract_fields(base)
    if _has_explicit_other_contract(base):
        return base if spec is not None else None
    # The original user turn (when a Chat proposal is confirmed) is
    # authoritative for the requested outcome. An explicit confirmation-card
    # edit (``userGoal``, host/operator supplied) is the newer instruction.
    explicit_goal = base.get("userGoal")
    user_goal = (explicit_goal.strip() if isinstance(explicit_goal, str) and explicit_goal.strip()
                 else origin_user_goal(base.get("origin_thread")))
    contract = goal_contract_for(user_goal=user_goal, objective=objective)
    if contract is not None:
        base["goalContract"] = contract
    else:
        base.pop("goalContract", None)
    kind = motion_implementation(objective)
    if kind is None:
        return base if (spec is not None or base) else None
    profile = MOTION_CANVAS_PROFILE if kind == "canvas" else MOTION_DECLARATIVE_PROFILE
    if base.get("fastProfile", profile) != profile:
        raise ValueError("fastProfile conflicts with the requested animation")
    # Both profiles require a write for report.md. Never add a missing
    # capability to an explicit scope, even on the second admission pass.
    requested = base.get("toolset", MOTION_TOOLSET)
    if "write_file" not in requested or not set(requested).issubset(MOTION_TOOLSET):
        raise ValueError("toolset conflicts with the motion profile")
    base["mode"] = "open"
    base["fastProfile"] = profile
    base["toolset"] = list(requested)
    return base


def validate_contract_fields(spec: dict[str, Any] | None, scenario: Any = None) -> None:
    """Fail closed on malformed execution-profile fields at admission."""
    if not isinstance(spec, dict):
        return
    if "mode" in spec and spec["mode"] not in ("research", "script", "open", "subagent"):
        raise ValueError("mode must be research, script or open")
    profile = spec.get("fastProfile")
    if "fastProfile" in spec:
        if not isinstance(profile, str) or profile not in MOTION_PROFILES:
            raise ValueError(f"unknown fastProfile {profile!r}")
    for key in ("artifactPath", "deliverablePath"):
        if key not in spec or spec.get(key) is None:
            continue
        raw = spec.get(key)
        if not isinstance(raw, str) or not raw.strip() or "\\" in raw or "\x00" in raw:
            raise ValueError(f"{key} must be a relative .html/.htm path")
        text = raw.strip()
        while text.startswith("./"):
            text = text[2:]
        path = PurePosixPath(text)
        if (path.is_absolute() or not path.parts or text.startswith("~")
                or any(part in ("", ".", "..") for part in path.parts)
                or path.suffix.lower() not in (".html", ".htm")):
            raise ValueError(f"{key} must be a relative .html/.htm path")
    if "goalContract" in spec:
        try:
            normalize_goal_contract(spec.get("goalContract"))
        except ValueError as error:
            raise ValueError(f"goalContract: {error}") from error
    if "userGoal" in spec:
        goal_text = spec.get("userGoal")
        if not isinstance(goal_text, str) or not goal_text.strip() or len(goal_text) > 2_000:
            raise ValueError("userGoal must be a non-empty string of at most 2000 characters")
    toolset = spec.get("toolset")
    if "toolset" in spec:
        if not isinstance(toolset, list) or not toolset or not all(
            isinstance(name, str) and name.strip() for name in toolset
        ):
            raise ValueError("toolset must be a non-empty list of tool names")
        if scenario is None:
            return
        allowed = set(getattr(scenario, "allowed_tools", ()) or ())
        unknown = [name for name in toolset if name not in allowed]
        if unknown:
            raise ValueError(f"toolset contains unknown tools: {', '.join(unknown)}")
