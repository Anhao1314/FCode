"""Issues a receipt, then SIGKILLs itself before settling the budget.

REFORM-01B-2R: this reproduces the real gap between Receipt (written by the
provider on return) and settlement (written by the budget afterwards).
"""
from __future__ import annotations

import json
import os
import pathlib
import signal
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.runtime.budget import Budget, BudgetLimits  # noqa: E402

RESERVE_TOKENS = 1000
RESERVE_COST = 500


def main() -> None:
    db = pathlib.Path(sys.argv[1])
    store = TaskStore(db)
    receipts = ReceiptStore(store)
    budget = Budget(store, "task:t", BudgetLimits(10, 10, 100_000, 100_000))
    budget.charge_call(tokens=RESERVE_TOKENS, cost_microusd=RESERVE_COST,
                       model_call_id="mc-1")
    # The provider returns and signs its receipt...
    ref = receipts.issue(
        intent={"task_id": "task-1", "round": 1, "model_call_id": "mc-1"},
        plan={"version": "flowagent.plan/v1", "steps": []},
        usage={"provider": "fake", "model": "m", "tokens": 700,
               "cost_microusd": 300, "external_billing": "not-verified"},
    )
    (db.parent / "ref.json").write_text(json.dumps({"ref": ref}), encoding="utf-8")
    # ...and the process dies before the budget settles it.
    os.kill(os.getpid(), signal.SIGKILL)


if __name__ == "__main__":
    main()
