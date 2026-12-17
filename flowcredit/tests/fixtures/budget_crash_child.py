"""Killed from outside while holding a budget reservation (REFORM-01B-1).

argv: <db> <charges|settled>. The charge (and optionally the settlement) is
committed, then the process SIGKILLs itself: no finally, no flush, no cleanup.
The parent reopens the same database and checks what survived.
"""
from __future__ import annotations

import os
import pathlib
import signal
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import Budget, BudgetLimits  # noqa: E402


def main() -> None:
    db = pathlib.Path(sys.argv[1])
    mode = sys.argv[2]
    store = TaskStore(db)
    budget = Budget(store, "task:x", BudgetLimits(10, 10, 100_000, 100_000))
    budget.charge_call(tokens=1000, cost_microusd=500, operation_id="c-1")
    if mode == "settled":
        budget.settle_call(
            reserved_tokens=1000, reserved_cost_microusd=500,
            actual_tokens=800, actual_cost_microusd=400, operation_id="s-1",
        )
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    main()
