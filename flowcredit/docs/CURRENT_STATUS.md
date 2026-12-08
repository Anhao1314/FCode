# Current repository status

2026-12-09 organization snapshot, reviewed remote baseline `d7fe576b78972bb125006252e9b6423f95788469`. This is not a new runtime evaluation.

- Public brand: FCode (formerly defect-fix-acceptance-agent / FixAccept; old FCode-FlowCredit links are historical).
- Runnable source: `flowcredit/`; package identifiers `flowagent` and `flowaudit` unchanged. Separate from the standalone FlowCredit finance repository.
- Remote baseline includes the vision inspector PR #28. Later local or unpushed reform work is not assumed present.
- [Runtime benchmark](runtime-benchmark.md) has committed historical OFFLINE_SCRIPTED evidence, not live-model success. [General](general-benchmark.md) and [coding](work-coding-benchmark.md) have distinct tasks and denominators.
- Baseline [Python runtime CI](https://github.com/Anhao1314/FCode/actions/runs/46437657750) failed its aggregate gate: three matrix legs passed, macOS Python 3.11 was cancelled. Cancellation reason not established; this does not prove a test assertion failed. [Desktop CI](https://github.com/Anhao1314/FCode/actions/runs/46437657651) succeeded. Current CI must be checked against the new commit.
- No production multi-agent claim, OS-level sandbox guarantee, universal independent verifier or arbitrary external rollback claim.

## Maintenance priorities

1. Restore and verify the full CI matrix, retaining actual failure/cancellation evidence.
2. Measure live-model utility versus baseline under fixed tasks, permissions and budgets, not merely scripted self-checks.
3. Keep evidence, authorization, verification and failure recovery separate from model proposals.
4. Review the two desktop implementations before convergence; do not mechanically delete either.
5. If physical package/directory renaming becomes necessary, use a separate migration with import, packaging, desktop, CI, data and compatibility tests.

[Historical architecture map](architecture-map.md) · [Repository entry](../../README.md)
