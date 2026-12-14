# Work execution recovery

A Work run can ask the model for a corrected proposal after a known failure.
It never replays a failed write on the operator's behalf. The next proposal
goes through the existing tool, budget, permission and approval checks.

## Decisions

| Observation | Runtime response |
| --- | --- |
| An edit has an empty, missing or ambiguous anchor, missing target or oversized diff | Keep the failed tool event and give the model a concrete correction such as reading the current file and choosing a unique block. Only the edit tool qualifies for these error codes. |
| A schema rejection or a recoverable tool error occurs | Spend one of two shared repair opportunities per task. A parallel read batch consumes at most one opportunity. A new model call is charged normally. |
| The tool outcome is unknown, or a permission decision denies the action | No automatic retry. The ordinary terminal outcome remains authoritative. |
| Two adjacent rounds repeat the same read-only tools, arguments and evidence | Add a next-round hint to reuse evidence or change the query. This leaves the model free to investigate. A cached full read is compared by file digest. Slices keep their separate result hashes. |
| The result artifact exists and model-added checklist items remain | In fast mode, check the result and any host-declared obligation before abandoning advice. A failed check leaves the items open. Strict plans keep their existing completion rules. |

## Restart and scope

The loop reconstructs the shared repair count from proposal_rejected and
tool_repair_requested records. A verification_repair_requested event carries
bounded feedback for the next proposal. Verification keeps its own limit.
Older runs cannot recover details their events never recorded.

A run without a declared verification command still establishes only the
available artifact checks. A read hint cannot guarantee a change in behavior.
The tests use scripted proposals, local files, an event store and a real
verification fixture. They establish runtime behavior under those inputs.
Live model performance and application deployment are separate checks.

## Reproduction

Run from the flowcredit directory with Python 3.12.

```sh
python3 -B -m unittest discover -s tests -p test_execution_recovery.py -v
python3 -B -m unittest discover -s tests -q
python3 -B scripts/check_docs.py
```

The graph batch recovery case directly exercises the graph nodes. Running
the complete optional scheduler also requires LangGraph.
