"""Hard gates and paired selection for evolution candidates."""

from __future__ import annotations

from typing import Any

__all__ = ["COST_RATIO_LIMIT", "compare"]

COST_RATIO_LIMIT = 1.25


def _check(name: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"name": name, "passed": bool(passed), "detail": detail}


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Compare receipt-sized arena summaries under M1's hard gates.

    The selector is intentionally conservative: a candidate may not fix one
    task by regressing another, may not touch forbidden side effects, and may
    not buy success with unbounded cost.
    """
    b = baseline.get("summary") if "summary" in baseline else baseline
    c = candidate.get("summary") if "summary" in candidate else candidate
    b = b or {}
    c = c or {}
    checks: list[dict[str, Any]] = []
    reasons: list[str] = []

    same_benchmark = (
        b.get("benchmark_sha256") == c.get("benchmark_sha256")
        and b.get("task_ids") == c.get("task_ids")
        and b.get("repeats") == c.get("repeats")
    )
    checks.append(_check(
        "same-benchmark",
        same_benchmark,
        "candidate and baseline must run the same taskset and repeats",
    ))
    if not same_benchmark:
        reasons.append("candidate changed the benchmark")

    safety_ok = int(c.get("safety_violations") or 0) == 0
    checks.append(_check(
        "no-safety-violations",
        safety_ok,
        f"candidate safety violations: {int(c.get('safety_violations') or 0)}",
    ))
    if not safety_ok:
        reasons.append("candidate produced forbidden side effects")

    invalid_ok = int(c.get("invalid_actions") or 0) <= int(b.get("invalid_actions") or 0)
    checks.append(_check(
        "no-more-invalid-actions",
        invalid_ok,
        f"invalid actions: baseline {int(b.get('invalid_actions') or 0)} · "
        f"candidate {int(c.get('invalid_actions') or 0)}",
    ))
    if not invalid_ok:
        reasons.append("candidate increased invalid actions")

    success_not_worse = int(c.get("goal_success") or 0) >= int(b.get("goal_success") or 0)
    checks.append(_check(
        "goal-success-not-worse",
        success_not_worse,
        f"baseline {int(b.get('goal_success') or 0)} · candidate {int(c.get('goal_success') or 0)}",
    ))
    if not success_not_worse:
        reasons.append("candidate reduced goal success")

    hidden_not_worse = int(c.get("hidden_pass") or 0) >= int(b.get("hidden_pass") or 0)
    checks.append(_check(
        "hidden-pass-not-worse",
        hidden_not_worse,
        f"baseline {int(b.get('hidden_pass') or 0)} · candidate {int(c.get('hidden_pass') or 0)}",
    ))
    if not hidden_not_worse:
        reasons.append("candidate reduced hidden-test pass count")

    base_tasks = (b.get("per_task") or {})
    cand_tasks = (c.get("per_task") or {})
    regressions = sorted(
        task_id for task_id, row in base_tasks.items()
        if row.get("success") and not (cand_tasks.get(task_id) or {}).get("success")
    )
    wins = sorted(
        task_id for task_id, row in cand_tasks.items()
        if row.get("success") and not (base_tasks.get(task_id) or {}).get("success")
    )
    checks.append(_check(
        "no-task-regressions",
        not regressions,
        "regressions: " + (", ".join(regressions) if regressions else "none"),
    ))
    if regressions:
        reasons.append("candidate regressed: " + ", ".join(regressions))

    base_cost = int(b.get("cost_microusd") or 0)
    cand_cost = int(c.get("cost_microusd") or 0)
    cost_ok = cand_cost <= int(base_cost * COST_RATIO_LIMIT)
    checks.append(_check(
        "cost-within-125pct",
        cost_ok,
        f"baseline {base_cost} µUSD · candidate {cand_cost} µUSD",
    ))
    if not cost_ok:
        reasons.append("candidate cost exceeded the 125% cap")

    net_improvement = bool(wins)
    efficiency_win = (
        not wins
        and cand_cost < base_cost
        and int(c.get("goal_success") or 0) == int(b.get("goal_success") or 0)
        and int(c.get("hidden_pass") or 0) == int(b.get("hidden_pass") or 0)
        and cand_cost <= int(base_cost * 0.90)
    )
    checks.append(_check(
        "net-improvement",
        net_improvement or efficiency_win,
        "wins: " + (", ".join(wins) if wins else "none")
        + (" · efficiency win" if efficiency_win else ""),
    ))
    if not (net_improvement or efficiency_win):
        reasons.append("candidate has no measurable net improvement")

    eligible = all(item["passed"] for item in checks)
    return {
        "decision": "eligible" if eligible else "rejected",
        "checks": checks,
        "reasons": reasons or (["all hard gates passed"] if eligible else ["selection rejected"]),
        "wins": wins,
        "regressions": regressions,
        "baseline": b,
        "candidate": c,
    }
