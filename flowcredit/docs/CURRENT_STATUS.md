# Current repository status

## FCode development · 2026-12-27

Develop on `main`. The [BASE-04 release](CHANGELOG.md) is `v1.0.0`. The preceding public main commit was `f288a25`. See [baseline checks](development-baseline.md) for the difference between a release, a checkout and a running build.

- [Chat](chat.md) binds decisions to pending approvals. A stop request is acknowledged separately from the final turn status. File writes and edits in Chat and Work recheck the approved target before execution.
- [Work](work-mode.md) keeps run status, acceptance evidence and current file observations separate. The delivery view groups versions by path and reports unresolved conflicts. HTML previews support relative resources and retain the live document while collapsed.
- These entries describe the checkout. Verify the running build separately with the [baseline checks](development-baseline.md) before testing a long-lived service.
- Governance uses the Chat model picker without resetting the Work model. System One suggestions are optional and off by default.
- The [Work budget policy](work-mode.md) allows the last admitted call of an eligible top-level task to exceed a cost or token threshold. Child grants remain bounded.
- Hosts without shell confinement reject terminal requests by default. The cross-platform tests exercise both the denial and an explicit opt-in in a temporary workspace.

Start the local workspace with `python3 scripts/start_fcode.py` from `flowcredit/`. The default address is `http://127.0.0.1:8683/`. A new checkout keeps local state under `work/local-state/`.

- [Chat](chat.md) follows streamed output, provider-supplied reasoning and tool events in order. Older records without offsets retain their original text. A write receipt confirms the tool action. Independent verification is a separate step.
- [Work](work-mode.md) tracks [task context](task-context.md), [delivery](goal-delivery.md) and [recovery](execution-recovery.md). Governance can review the recorded output and evidence.
- The [evolution lab](evolution.md) uses offline evaluation. This source update does not publish model weights, runtime data or a production deployment.

## Historical baseline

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
