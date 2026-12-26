"""Host-owned capability catalog + dynamic AgentSpec validation.

The governance planner may name and describe ephemeral sub-agents freely, but
it may only compose them from capabilities the host already provides. This
module is deliberately pure (no DB, no model, no clock): it validates planner
output and returns normalized specs plus a stable SHA-256 identity.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from gov_checks import GOV_CHECKS, GOV_CHECK_DEFAULTS

__all__ = [
    "CAPABILITY_CATALOG",
    "PLAN_AGENT_LIMIT",
    "PLAN_CALL_BUDGET_CAP",
    "AGENT_CALL_BUDGET_CAP",
    "AGENT_SECONDS_CAP",
    "LEGACY_CAPABILITY_FOR_AGENT",
    "LEGACY_LABELS",
    "validate_agents",
    "validate_dispatch_spec",
    "validate_envelope",
    "verify_step_spec",
]

PLAN_AGENT_LIMIT = 6
PLAN_CALL_BUDGET_CAP = 64
AGENT_CALL_BUDGET_CAP = 32
AGENT_SECONDS_CAP = 3600
ALLOWED_MODEL_LANES = ("deterministic", "local", "vendor")
ALLOWED_FAILURE_POLICIES = ("stop_plan",)
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_SCHEMA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")

#: Host-owned capability registry. P0 maps every capability onto an existing
#: deterministic governance pipeline; no arbitrary tool or model access.
CAPABILITY_CATALOG: dict[str, dict[str, Any]] = {
    "audit.target": {
        "label": "目标审计",
        "description": "对本地路径或治理化 Web 快照执行离线确定性审计，产出 findings 与证据。",
        "agent_type": "auditor",
        "requires_target": True,
        "effects": ("read",),
        "model_lane": "deterministic",
        "allowed_model_lanes": ("deterministic",),
        "default_checks": tuple(GOV_CHECK_DEFAULTS["auditor"]),
    },
    "verify.chain": {
        "label": "证据与链复核",
        "description": "独立验证审计签名链、覆盖清单与回归对比。",
        "agent_type": "verifier",
        "requires_target": False,
        "effects": ("read",),
        "model_lane": "deterministic",
        "allowed_model_lanes": ("deterministic",),
        "default_checks": tuple(GOV_CHECK_DEFAULTS["verifier"]),
    },
    "analyze.findings": {
        "label": "发现分析",
        "description": "读取已完成审计，给出跟进优先级；只提议不裁决。",
        "agent_type": "analyst",
        "requires_target": False,
        "effects": ("read",),
        "model_lane": "deterministic",
        "allowed_model_lanes": ("deterministic",),
        "default_checks": tuple(GOV_CHECK_DEFAULTS["analyst"]),
    },
}

LEGACY_CAPABILITY_FOR_AGENT = {
    "auditor": "audit.target",
    "verifier": "verify.chain",
    "analyst": "analyze.findings",
}
LEGACY_LABELS = {
    "auditor": "审计员",
    "verifier": "复核员",
    "analyst": "分析员",
}


def _clip(text: Any, limit: int) -> str:
    return str(text or "").strip()[:limit]


def _integer(value: Any, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是整数")
    number = int(value)
    if number != value or number < minimum or number > maximum:
        raise ValueError(f"{name} 必须在 {minimum}..{maximum} 之间")
    return number


def _normalize_capabilities(raw: Any, index: int) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"子代理 {index} 缺少 capabilities 列表")
    capabilities: list[str] = []
    for item in raw:
        name = str(item or "").strip()
        if name not in CAPABILITY_CATALOG:
            raise ValueError(
                f"子代理 {index} 的能力 {name!r} 不在能力目录里"
                f"（可用：{', '.join(CAPABILITY_CATALOG)}）"
            )
        if name not in capabilities:
            capabilities.append(name)
    return capabilities


def _normalize_deps(raw: Any, *, index: int) -> list[int]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"步骤 {index} 的 deps 必须是整数数组")
    deps: list[int] = []
    for dep in raw:
        try:
            dep_no = int(dep)
        except (TypeError, ValueError):
            raise ValueError(f"步骤 {index} 的 deps 必须是整数") from None
        if isinstance(dep, bool) or dep_no < 1 or dep_no >= index:
            raise ValueError(f"步骤 {index} 的依赖 {dep_no} 必须引用更早的步骤")
        if dep_no not in deps:
            deps.append(dep_no)
    return deps


def _normalize_checks(raw: Any, *, index: int, capabilities: list[str]) -> list[str]:
    if raw is None:
        checks: list[str] = []
        for capability in capabilities:
            for name in CAPABILITY_CATALOG[capability]["default_checks"]:
                if name not in checks:
                    checks.append(name)
    else:
        if not isinstance(raw, list):
            raise ValueError(f"步骤 {index} 的 checks 必须是数组")
        checks = list(raw)
    if not checks:
        raise ValueError(
            f"步骤 {index} 必须声明至少一个宿主检查（M2：完成由检查判定）"
        )
    normalized: list[str] = []
    for name in checks:
        name = str(name).strip()
        if name not in GOV_CHECKS:
            raise ValueError(
                f"步骤 {index} 的检查 {name!r} 不在宿主注册表里"
                f"（可用：{', '.join(sorted(GOV_CHECKS))}）"
            )
        if name not in normalized:
            normalized.append(name)
    return normalized


def _normalize_budget(raw: Any, *, index: int) -> dict[str, int]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"子代理 {index} 的 budget 必须是对象")
    unknown = sorted(set(raw) - {"calls", "seconds"})
    if unknown:
        raise ValueError(f"子代理 {index} 的 budget 含未知字段：{', '.join(unknown)}")
    budget: dict[str, int] = {}
    if "calls" in raw:
        budget["calls"] = _integer(
            raw["calls"], name=f"子代理 {index} 的 budget.calls",
            minimum=0, maximum=AGENT_CALL_BUDGET_CAP,
        )
    if "seconds" in raw:
        budget["seconds"] = _integer(
            raw["seconds"], name=f"子代理 {index} 的 budget.seconds",
            minimum=1, maximum=AGENT_SECONDS_CAP,
        )
    return budget


def _normalize_agent(raw: Any, *, index: int, plan_target: str,
                     from_planner: bool) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"子代理 {index} 必须是对象")
    objective = _clip(raw.get("objective") or raw.get("brief"), 300)
    if not objective:
        raise ValueError(f"步骤 {index} 缺少 objective")
    brief = _clip(raw.get("brief") or objective, 600)
    label = _clip(raw.get("label") or raw.get("name"), 80)
    if not label:
        raise ValueError(f"子代理 {index} 缺少 label")
    agent_id = _clip(raw.get("id"), 40) or f"a{index}"
    if not _ID_RE.fullmatch(agent_id):
        raise ValueError(f"子代理 {index} 的 id 非法")

    capabilities = _normalize_capabilities(raw.get("capabilities"), index)
    adapters = {CAPABILITY_CATALOG[name]["agent_type"] for name in capabilities}
    if len(adapters) != 1:
        raise ValueError(
            f"子代理 {index} 的能力组合无法映射到单一执行器："
            f"{', '.join(capabilities)}"
        )
    agent_type = adapters.pop()

    target = _clip(raw.get("target"), 400)
    if from_planner:
        if target and not plan_target:
            raise ValueError(
                f"步骤 {index} 的目标只能来自操作员输入的 target，不得虚构路径"
            )
        if target and plan_target and target != plan_target:
            raise ValueError(f"步骤 {index} 的 target 超出操作员授权范围")
    if (any(CAPABILITY_CATALOG[name]["requires_target"] for name in capabilities)
            and not (target or plan_target)):
        raise ValueError(f"步骤 {index} 需要 target 路径")

    deps = _normalize_deps(raw.get("deps"), index=index)
    checks = _normalize_checks(raw.get("checks"), index=index,
                               capabilities=capabilities)

    requested_model = raw.get("model_lane", raw.get("model"))
    allowed_lanes = set.intersection(*(
        set(CAPABILITY_CATALOG[name]["allowed_model_lanes"])
        for name in capabilities
    ))
    if requested_model in (None, ""):
        model_lane = CAPABILITY_CATALOG[capabilities[0]]["model_lane"]
        if model_lane not in allowed_lanes:
            model_lane = sorted(allowed_lanes)[0]
    else:
        model_lane = str(requested_model).strip().lower()
        if model_lane not in ALLOWED_MODEL_LANES:
            raise ValueError(
                f"步骤 {index} 请求了未知模型通道 {requested_model!r}"
                f"（可用：{', '.join(ALLOWED_MODEL_LANES)}）"
            )
        if model_lane not in allowed_lanes:
            raise ValueError(
                f"步骤 {index} 请求的模型通道 {model_lane!r} 不在当前能力允许范围内"
                f"（可用：{', '.join(sorted(allowed_lanes))}）"
            )

    failure_policy = str(raw.get("failure_policy") or "stop_plan").strip()
    if failure_policy not in ALLOWED_FAILURE_POLICIES:
        raise ValueError(
            f"步骤 {index} 的 failure_policy {failure_policy!r} 不受支持"
            f"（可用：{', '.join(ALLOWED_FAILURE_POLICIES)}）"
        )

    output_schema = _clip(raw.get("output_schema") or "fcode.agent-result/v1", 100)
    if not _SCHEMA_RE.fullmatch(output_schema):
        raise ValueError(f"步骤 {index} 的 output_schema 非法")

    budget = _normalize_budget(raw.get("budget"), index=index)
    done_when = _clip(raw.get("done_when"), 200)
    definition = {
        "id": agent_id,
        "label": label,
        "brief": brief,
        "capabilities": capabilities,
        "agent_type": agent_type,
        "objective": objective,
        "target": target,
        "deps": deps,
        "checks": checks,
        "done_when": done_when,
        "output_schema": output_schema,
        "model_lane": model_lane,
        "budget": budget,
        "failure_policy": failure_policy,
    }
    definition_json = json.dumps(
        definition, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return {
        "seq": index,
        **definition,
        "definition_json": definition_json,
        "spec_sha256": hashlib.sha256(definition_json.encode("utf-8")).hexdigest(),
    }


def validate_agents(raw_agents: Any, *, plan_target: str,
                    from_planner: bool = False) -> list[dict[str, Any]]:
    """Validate dynamic AgentSpecs. Planner output is untrusted data."""
    if not isinstance(raw_agents, list) or not raw_agents:
        raise ValueError("计划至少需要 1 个子代理")
    if len(raw_agents) > PLAN_AGENT_LIMIT:
        raise ValueError(f"计划最多 {PLAN_AGENT_LIMIT} 步")
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_agents, start=1):
        spec = _normalize_agent(
            raw, index=index, plan_target=plan_target, from_planner=from_planner,
        )
        if spec["id"] in seen_ids:
            raise ValueError(f"子代理 id {spec['id']!r} 重复")
        seen_ids.add(spec["id"])
        normalized.append(spec)
    return normalized


def _adapters_of(capabilities: list[str]) -> set[str]:
    return {
        CAPABILITY_CATALOG[name]["agent_type"]
        for name in capabilities
        if name in CAPABILITY_CATALOG
    }


def verify_step_spec(step: dict[str, Any]) -> tuple[bool, str]:
    """Re-check one stored step right before dispatch.

    Approval pins the proposal; this guards the window between approval and
    dispatch where the plan rows could be edited in SQLite.
    """
    raw_definition = str(step.get("definition_json") or "")
    spec_sha256 = str(step.get("spec_sha256") or "")
    capabilities = [str(item) for item in (step.get("capabilities") or [])]
    agent_type = str(step.get("agent_type") or "")
    if not raw_definition:
        # Legacy plan rows predate dynamic specs; only the capability mapping
        # is checkable.
        expected = LEGACY_CAPABILITY_FOR_AGENT.get(agent_type)
        if capabilities and expected and capabilities != [expected]:
            return False, "legacy capabilities do not match the executor"
        return True, ""
    if not spec_sha256:
        return False, "spec definition is missing its hash"
    digest = hashlib.sha256(raw_definition.encode("utf-8")).hexdigest()
    if digest != spec_sha256:
        return False, "spec definition hash mismatch"
    try:
        definition = json.loads(raw_definition)
    except ValueError:
        return False, "spec definition is not valid JSON"
    if not isinstance(definition, dict):
        return False, "spec definition must be an object"
    if list(definition.get("capabilities") or []) != capabilities:
        return False, "stored capabilities differ from the approved definition"
    if str(definition.get("label") or "") != str(step.get("label") or ""):
        return False, "stored label differs from the approved definition"
    if str(definition.get("agent_type") or "") != agent_type:
        return False, "stored executor differs from the approved definition"
    adapters = _adapters_of(capabilities)
    if not capabilities or len(adapters) != 1 or agent_type not in adapters:
        return False, "capabilities cannot map to a single executor"
    return True, ""


def validate_dispatch_spec(spec: dict[str, Any], *, bot_id: str,
                           target: str) -> dict[str, Any]:
    """Validate a dynamic spec at the bot-service boundary (defence in depth).

    Returns the fields worth persisting on the run row.
    """
    if not isinstance(spec, dict):
        raise ValueError("dynamic spec must be an object")
    capabilities = [str(item) for item in (spec.get("capabilities") or [])]
    if not capabilities:
        raise ValueError("dynamic run requires capabilities")
    unknown = [name for name in capabilities if name not in CAPABILITY_CATALOG]
    if unknown:
        raise ValueError(f"unknown capability: {unknown[0]!r}")
    adapters = _adapters_of(capabilities)
    if adapters != {bot_id}:
        raise ValueError(
            f"capabilities {', '.join(capabilities)} do not map to executor {bot_id!r}"
        )
    if str(spec.get("agent_type") or bot_id) != bot_id:
        raise ValueError("spec executor differs from the dispatched bot")
    spec_target = str(spec.get("target") or "").strip()
    resolved = str(target or "").strip()
    if spec_target and spec_target != resolved:
        raise ValueError("spec target differs from the dispatched target")
    if (any(CAPABILITY_CATALOG[name]["requires_target"] for name in capabilities)
            and not resolved):
        raise ValueError("audit capability needs a target path")
    return {
        "label": str(spec.get("label") or "")[:80],
        "brief": str(spec.get("brief") or "")[:600],
        "capabilities": capabilities,
        "spec_sha256": str(spec.get("spec_sha256") or "")[:64],
        "definition_json": json.dumps(
            {key: value for key, value in spec.items()
             if key not in ("definition_json", "spec_sha256", "ephemeral")},
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ),
    }


def validate_envelope(raw: Any, *, agent_specs: list[dict[str, Any]]) -> dict[str, int]:
    """Validate the plan envelope against fixed host caps and the agents' budget."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("envelope 必须是对象")
    unknown = sorted(set(raw) - {"max_agents", "max_total_calls"})
    if unknown:
        raise ValueError(f"envelope 含未知字段：{', '.join(unknown)}")
    max_agents = _integer(
        raw.get("max_agents", PLAN_AGENT_LIMIT),
        name="envelope.max_agents", minimum=1, maximum=PLAN_AGENT_LIMIT,
    )
    max_total_calls = _integer(
        raw.get("max_total_calls", PLAN_CALL_BUDGET_CAP),
        name="envelope.max_total_calls", minimum=0, maximum=PLAN_CALL_BUDGET_CAP,
    )
    if len(agent_specs) > max_agents:
        raise ValueError(
            f"子代理数量 {len(agent_specs)} 超过 envelope.max_agents={max_agents}"
        )
    declared_calls = sum(int((spec.get("budget") or {}).get("calls") or 0)
                         for spec in agent_specs)
    if declared_calls > max_total_calls:
        raise ValueError(
            f"声明预算合计 {declared_calls} 超过 envelope.max_total_calls={max_total_calls}"
        )
    return {"max_agents": max_agents, "max_total_calls": max_total_calls}
