"""Settles one call, then SIGKILLs itself (REFORM-01B-2 crash evidence)."""
from __future__ import annotations

import os
import pathlib
import signal
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import Budget, BudgetLimits, classify_usage  # noqa: E402


def main() -> None:
    store = TaskStore(pathlib.Path(sys.argv[1]))
    budget = Budget(store, "task:x", BudgetLimits(10, 10, 100_000, 100_000))
    budget.charge_call(tokens=1000, cost_microusd=500, operation_id="c-1")
    budget.settle_usage(
        classify_usage({"total_tokens": 700, "cost_microusd": 300}),
        reserved_tokens=1000, reserved_cost_microusd=500, operation_id="s-1",
    )
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    main()
