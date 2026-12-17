# Acceptance fixtures

These are deliberately broken, trusted fixtures for REFORM-01. They are not
production code and are never used as audit targets unless a test copies them
into an isolated workspace.

- `behavior/calc.py`: `add` returns subtraction (behavior defect); `safe_div`
  contains a silent catch so a real audit has a VIBE-03 finding. `multiply`
  and `safe_div` are the regression surface.
- `scripts/`: host-held verification scripts. They live outside the candidate
  target so a patch cannot modify the judge. `behavior_verify.py` fails on the
  baseline and must pass on the correct candidate; `behavior_regression.py`
  must pass on both; `behavior_negative.py` rejects a catch-and-return masking
  patch.
- `patches/`: correct, wrong, masking, regression, and test-edit candidates.
- `demo_agent_correct.patch`: AGI-02 approval-memory scope fix for the existing
  `fixtures/demo-target`; it is the permission/state case.

The experiment runner copies a fixture to a temporary target, runs a real
FlowAudit bundle, and drives the same `GovFixService` used by the console.
