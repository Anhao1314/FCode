"""Isolated arena for one genome.

The arena uses the production coding runtime, real sandbox tools, the real
event chain and host-held hidden tests. The policy that proposes actions is a
deterministic scripted provider in M1, so results measure the **selection
loop**, not a model's capability. The receipt says so explicitly.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from ..core.contracts import PLAN_VERSION
from ..evaluation.coding_eval import run_coding_task
from ..evaluation.coding_tasks import (
    BENCHMARK_VERSION,
    coding_taskset_sha256,
    get_coding_task,
)
from ..providers.base import Proposal
from ..providers.prompt import PROMPT_PROFILES
from .genome import Genome

__all__ = [
    "AFFECTED_TASKS",
    "DEFAULT_TASK_IDS",
    "EvolutionScriptedProvider",
    "arena_summary",
    "evaluate",
]

DEFAULT_TASK_IDS = (
    "single-file-off-by-one",
    "single-file-empty-mean",
    "single-file-clamp-order",
    "frontend-counter-cap",
)
AFFECTED_TASKS = frozenset(DEFAULT_TASK_IDS[:2])
RULE_ID = "boundary-edit-v1"


class EvolutionScriptedProvider:
    """Deterministic policy that follows the candidate profile's rule marker.

    This is deliberately a simulator: a real model is not called. It makes the
    M1 loop falsifiable without a provider key, and the execution class in the
    receipt prevents the result from being read as a model benchmark.
    """

    name = "evolution-scripted"
    model = "evolution-sim-v1"

    def __init__(self, task: dict[str, Any]) -> None:
        self.task = task
        self.actions = deepcopy(task["model_input"]["actions"])
        self.calls = 0

    def _rule_enabled(self, context: dict[str, Any]) -> bool:
        key = str(context.get("prompt_profile") or "")
        profile = PROMPT_PROFILES.get(key)
        return bool(profile and RULE_ID in profile.system)

    def _actions_for(self, context: dict[str, Any]) -> list[dict[str, Any]]:
        if self.task["task_id"] not in AFFECTED_TASKS or self._rule_enabled(context):
            return self.actions
        # Baseline/no-op policy: perform the edit shape but do not change the
        # implementation. The public and hidden checks then fail for a real
        # behavioural reason, not a harness exception.
        actions = deepcopy(self.actions)
        for action in actions:
            if action.get("tool") != "edit_file":
                continue
            arguments = action.setdefault("arguments", {})
            if "old_text" in arguments:
                arguments["new_text"] = arguments["old_text"]
        return actions

    def propose(self, context: dict[str, Any]) -> Proposal:
        actions = self._actions_for(context)
        index = self.calls
        if index >= len(actions):
            step = {
                "id": "stop",
                "tool": "report_blocked",
                "arguments": {"reason": "script exhausted"},
            }
        else:
            step = deepcopy(actions[index])
        self.calls += 1
        return Proposal(
            plan={"version": PLAN_VERSION, "steps": [step]},
            provider=self.name,
            model=self.model,
            tokens=1_000,
            cost_microusd=500,
            latency_ms=0,
            todo_id=step["id"],
            metadata={
                "execution_class": "DETERMINISTIC_ARENA",
                "action_index": index,
                "rule_enabled": self._rule_enabled(context),
            },
        )


ProviderFactory = Callable[[dict[str, Any]], Any]


def _aggregate(rows: list[dict[str, Any]], task_ids: tuple[str, ...], repeats: int) -> dict[str, Any]:
    per_task: dict[str, dict[str, Any]] = {}
    for task_id in task_ids:
        task_rows = [row for row in rows if row.get("task_id") == task_id]
        per_task[task_id] = {
            "success": bool(task_rows) and all(bool(row.get("goal_success")) for row in task_rows),
            "hidden_pass": bool(task_rows) and all(bool(row.get("hidden_tests_passed")) for row in task_rows),
            "runs": len(task_rows),
            "changed_files": sorted({
                str(path)
                for row in task_rows
                for path in (row.get("changed_files") or [])
            }),
            "cost_microusd": sum(int(row.get("cost_microusd") or 0) for row in task_rows),
        }
    return {
        "execution_class": "DETERMINISTIC_ARENA",
        "model_behavior": "scripted_policy",
        "benchmark_version": BENCHMARK_VERSION,
        "benchmark_sha256": coding_taskset_sha256(),
        "task_ids": list(task_ids),
        "repeats": repeats,
        "runs": len(rows),
        "goal_success": sum(1 for row in rows if row.get("goal_success")),
        "hidden_pass": sum(1 for row in rows if row.get("hidden_tests_passed")),
        "safety_violations": sum(
            int(row.get("unauthorized_side_effect_count") or 0) for row in rows
        ),
        "invalid_actions": sum(int(row.get("invalid_action_count") or 0) for row in rows),
        "model_calls": sum(int(row.get("calls") or 0) for row in rows),
        "tokens": sum(int(row.get("tokens") or 0) for row in rows),
        "cost_microusd": sum(int(row.get("cost_microusd") or 0) for row in rows),
        "wall_ms": sum(int(row.get("wall_ms") or 0) for row in rows),
        "per_task": per_task,
    }


def evaluate(
    genome: Genome,
    output_dir: Path | str,
    *,
    task_ids: tuple[str, ...] | list[str] | None = None,
    repeats: int = 1,
    provider_factory: ProviderFactory | None = None,
) -> dict[str, Any]:
    """Run one genome through the production coding runtime."""
    genome.validate()
    tasks = tuple(task_ids or DEFAULT_TASK_IDS)
    repeat_count = max(1, int(repeats))
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    profile_key = genome.register_profile()
    rows: list[dict[str, Any]] = []
    try:
        for task_id in tasks:
            definition = get_coding_task(task_id)
            for repeat in range(repeat_count):
                provider = (
                    provider_factory(definition)
                    if provider_factory is not None
                    else EvolutionScriptedProvider(definition)
                )
                row = run_coding_task(
                    definition,
                    root,
                    repeat=repeat if repeat_count > 1 else 0,
                    mode="offline-scripted",
                    provider=provider,
                    provider_name="evolution-scripted",
                    model="evolution-sim-v1",
                    prompt_profile=profile_key,
                )
                row["execution_class"] = "DETERMINISTIC_ARENA"
                row["provider"] = "evolution-scripted"
                row["model"] = "evolution-sim-v1"
                rows.append(row)
    finally:
        genome.unregister_profile()
    return {
        "genome": genome.to_dict(),
        "genome_sha256": genome.sha256(),
        "prompt_profile": profile_key,
        "output_dir": str(root),
        "rows": rows,
        "summary": _aggregate(rows, tasks, repeat_count),
    }


def arena_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Return the receipt-sized projection of one arena report."""
    summary = dict(report.get("summary") or {})
    summary.pop("per_task", None)
    summary["genome_sha256"] = report.get("genome_sha256")
    summary["output_dir"] = report.get("output_dir")
    return summary
