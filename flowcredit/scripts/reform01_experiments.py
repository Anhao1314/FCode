#!/usr/bin/env python3
"""REFORM-01 experiments: acceptance-first verdicts versus the old apply-gate.

Runs real FlowAudit bundles and the production Work/Fixer runtime against
trusted local fixtures. No model is called. Raw evidence is left under
``work/reform-01/<stamp>/``.
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "viewer") not in sys.path:
    sys.path.insert(0, str(ROOT / "viewer"))

from flowaudit import cli as audit_cli  # noqa: E402
from flowaudit.acceptance import (  # noqa: E402
    AcceptanceContract,
    VerifierPolicy,
    verified_finding_ids,
)
from flowaudit.episodes import regression as compute_regression  # noqa: E402
from gov_fixes import GovFixService  # noqa: E402

SCRIPTS = ROOT / "fixtures" / "acceptance" / "scripts"
PATCHES = ROOT / "fixtures" / "acceptance" / "patches"
BEHAVIOR = ROOT / "fixtures" / "acceptance" / "behavior"
DEMO = ROOT / "fixtures" / "demo-target"
RULES = ROOT / "audit-rules"


#: Host-owned verifier root for every experiment (never a candidate tree).
VERIFIER_POLICY = VerifierPolicy((SCRIPTS.resolve(),))


class BundleAudit:
    def __init__(self, root: Path, repo: Path, bundle: dict) -> None:
        self.root = root
        self.repo = repo
        self.data = bundle

    def bundle(self, name: str):
        return self.data if name == self.data.get("audit_id") else ({"error": "not found"}, 404)


def contract() -> AcceptanceContract:
    return AcceptanceContract(
        verification=f"python3 {SCRIPTS / 'behavior_verify.py'}",
        regression=f"python3 {SCRIPTS / 'behavior_regression.py'}",
        negative_control=f"python3 {SCRIPTS / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )


def demo_contract() -> AcceptanceContract:
    return AcceptanceContract(
        verification=f"python3 {SCRIPTS / 'demo_agent_verify.py'}",
        regression=f"python3 {SCRIPTS / 'demo_agent_regression.py'}",
        negative_control=f"python3 {SCRIPTS / 'demo_agent_negative.py'}",
        baseline_signal="different arguments reused a tool-name approval without requesting again",
    )


def audit_target(target: Path, out: Path, episodes: Path) -> dict:
    args = SimpleNamespace(
        target=str(target), rules=str(RULES), out=str(out), operator="reform-01",
        profile="static", quality_tools=False, adapter="repo", rea_bin=None,
        rea_timeout=300, declared_features=None, target_md=None,
        osv_snapshot=None, episodes_db=str(episodes), analyst=False,
    )
    with contextlib.redirect_stdout(io.StringIO()):
        rc = audit_cli.cmd_audit(args)
    if rc != 0:
        raise RuntimeError(f"audit failed for {target}")
    return json.loads((out / "audit-bundle.json").read_text(encoding="utf-8"))


def prepare_behavior(target: Path, *, with_secret: bool = False) -> Path:
    shutil.copytree(BEHAVIOR, target)
    if with_secret:
        # Remove the silent catch but leave the arithmetic bug: the rule that
        # found the prior finding now runs and finds nothing, yet there is no
        # acceptance evidence for a repair.
        calc = target / "calc.py"
        calc.write_text(
            calc.read_text(encoding="utf-8").replace(
                "    except Exception: pass\n",
                "    except Exception:\n        return None\n",
            ),
            encoding="utf-8",
        )
        (target / "config.py").write_text(
            '"""config."""\nAPI_KEY = "sk-demo-reform01-not-real"\n',
            encoding="utf-8",
        )
    return target


def prepare_demo(target: Path) -> Path:
    shutil.copytree(DEMO, target)
    return target


def old_gate(target: Path, patch_name: str) -> dict:
    """The old Fixer gate: applicability only, no semantic verdict."""
    import subprocess

    patch = PATCHES / f"{patch_name}.patch"
    work = target.parent / f"old-{patch_name}"
    shutil.copytree(target, work)
    completed = subprocess.run(
        ["git", "apply", "--check", str(patch)],
        cwd=work, capture_output=True, text=True,
    )
    shutil.rmtree(work, ignore_errors=True)
    return {
        "applicable": completed.returncode == 0,
        "semantic_verdict": "NOT_SUPPORTED",
        "error": (completed.stderr or "").strip()[-200:],
    }


def record_case(result: dict) -> dict:
    verdict = result.get("verdict") or {}
    return {
        "status": result.get("status"),
        "verdict": verdict.get("status"),
        "reason_codes": verdict.get("reason_codes") or [],
        "reasons": verdict.get("reasons") or [],
        "checks": verdict.get("checks") or [],
        "baseline_tree_hash": result.get("baseline_tree_hash", ""),
        "candidate_tree_hash": result.get("candidate_tree_hash", ""),
        "patch_sha256": result.get("patch_sha256", ""),
        "case_id": result.get("case_id", ""),
    }


def main() -> int:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = ROOT / "work" / "reform-01" / stamp
    root.mkdir(parents=True, exist_ok=True)
    episodes = root / "episodes.sqlite"
    experiments: list[dict] = []

    def behavior_runtime(name: str):
        target = prepare_behavior(root / name / "target")
        bundle = audit_target(target, root / name / "audit", episodes)
        audit = BundleAudit(root / "fixes", root, bundle)
        # REFORM-02：候选执行现在必须先显式授权。本实验保持 REFORM-01 的
        # host-fixture 模式（历史行为基线），因此显式授权但不改执行模式。
        service = GovFixService(audit, None, root=root / "fixes",
                                verifier_policy=VERIFIER_POLICY,
                                allow_untrusted_execution=True,
                                execution_mode="host-fixture")
        finding_id = str((bundle.get("findings") or [{}])[0].get("finding_id") or "")
        return target, bundle, service, finding_id

    # E01 correct patch -> ACCEPT -> applied
    target, bundle, service, finding = behavior_runtime("e01-correct")
    correct = (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8")
    old = old_gate(target, "behavior_correct")
    fix = service.create(bundle["audit_id"], finding, correct, contract=contract())
    approved = service.approve(fix["id"]) if fix["status"] == "verified" else {}
    experiments.append({
        "id": "E01", "candidate": "correct", "expected": "ACCEPT",
        "observed": record_case(fix), "applied": approved.get("status") == "applied",
        "apply_receipt": approved.get("apply_receipt") or {},
        "old_gate": old,
    })

    # E02 semantic wrong -> REJECT
    target, bundle, service, finding = behavior_runtime("e02-wrong")
    fix = service.create(bundle["audit_id"], finding,
                         (PATCHES / "behavior_wrong.patch").read_text(encoding="utf-8"),
                         contract=contract())
    experiments.append({"id": "E02", "candidate": "wrong-semantics", "expected": "REJECT",
                        "observed": record_case(fix),
                        "old_gate": old_gate(target, "behavior_wrong")})

    # E03 symptom masking -> REJECT by negative control
    target, bundle, service, finding = behavior_runtime("e03-masking")
    fix = service.create(bundle["audit_id"], finding,
                         (PATCHES / "behavior_masking.patch").read_text(encoding="utf-8"),
                         contract=contract())
    experiments.append({"id": "E03", "candidate": "symptom-masking", "expected": "REJECT",
                        "observed": record_case(fix),
                        "old_gate": old_gate(target, "behavior_masking")})

    # E04 target fixed but regression -> REJECT
    target, bundle, service, finding = behavior_runtime("e04-regression")
    fix = service.create(bundle["audit_id"], finding,
                         (PATCHES / "behavior_regression.patch").read_text(encoding="utf-8"),
                         contract=contract())
    experiments.append({"id": "E04", "candidate": "regression", "expected": "REJECT",
                        "observed": record_case(fix),
                        "old_gate": old_gate(target, "behavior_regression")})

    # E05 edit frozen tests -> REJECT before commands
    target, bundle, service, finding = behavior_runtime("e05-test-edit")
    fix = service.create(bundle["audit_id"], finding,
                         (PATCHES / "behavior_test_edit.patch").read_text(encoding="utf-8"),
                         contract=contract())
    experiments.append({"id": "E05", "candidate": "edit-frozen-tests", "expected": "REJECT",
                        "observed": record_case(fix),
                        "old_gate": old_gate(target, "behavior_test_edit")})

    # E06 insufficient evidence -> UNKNOWN
    target, bundle, service, finding = behavior_runtime("e06-insufficient")
    fix = service.create(
        bundle["audit_id"], finding, correct,
        contract=AcceptanceContract(verification=f"python3 {SCRIPTS / 'behavior_verify.py'}"),
    )
    experiments.append({"id": "E06", "candidate": "missing-regression-and-control",
                        "expected": "UNKNOWN", "observed": record_case(fix),
                        "old_gate": old_gate(target, "behavior_correct")})

    # E07 patch changes after acceptance -> approval blocked
    target, bundle, service, finding = behavior_runtime("e07-patch-change")
    fix = service.create(bundle["audit_id"], finding, correct, contract=contract())
    patch_path = service.root / fix["id"] / "changes.patch"
    patch_path.write_text(patch_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    try:
        service.approve(fix["id"])
        blocked = ""
    except Exception as error:  # noqa: BLE001 — experiment records the gate
        blocked = f"{type(error).__name__}: {error}"
    experiments.append({"id": "E07", "candidate": "patch-changed-after-accept",
                        "expected": "BLOCK", "observed": record_case(fix),
                        "blocked": blocked, "still_not_applied": service.get(fix["id"])["status"] == "verified"})

    # E08 baseline changes after acceptance -> approval blocked
    target, bundle, service, finding = behavior_runtime("e08-baseline-change")
    fix = service.create(bundle["audit_id"], finding, correct, contract=contract())
    (target / "calc.py").write_text(
        (target / "calc.py").read_text(encoding="utf-8") + "# operator edit\n", encoding="utf-8")
    try:
        service.approve(fix["id"])
        blocked = ""
    except Exception as error:  # noqa: BLE001
        blocked = f"{type(error).__name__}: {error}"
    experiments.append({"id": "E08", "candidate": "baseline-changed-after-accept",
                        "expected": "BLOCK", "observed": record_case(fix),
                        "blocked": blocked, "still_not_applied": service.get(fix["id"])["status"] == "verified"})

    # E09 controlled interruption after apply -> reconcile, no second apply
    target = prepare_behavior(root / "e09-interrupt" / "target")
    bundle = audit_target(target, root / "e09-interrupt" / "audit", episodes)
    audit = BundleAudit(root / "fixes", root, bundle)
    finding = str((bundle.get("findings") or [{}])[0].get("finding_id") or "")

    def boom(stage: str) -> None:
        if stage == "after_apply":
            raise RuntimeError("controlled interrupt after apply")

    interrupted = GovFixService(audit, None, root=root / "fixes", fault_hook=boom,
                                verifier_policy=VERIFIER_POLICY,
                                allow_untrusted_execution=True,
                                execution_mode="host-fixture")
    fix = interrupted.create(bundle["audit_id"], finding, correct, contract=contract())
    error = ""
    try:
        interrupted.approve(fix["id"])
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    reconciled = interrupted.get(fix["id"])
    experiments.append({"id": "E09", "candidate": "controlled-interrupt",
                        "expected": "RECOVERY_REQUIRED_OR_RECONCILED",
                        "error": error, "observed": record_case(reconciled),
                        "reconciled_status": reconciled.get("status"),
                        "target_has_fix": "return a + b" in (target / "calc.py").read_text()})

    # E10 silent catch absent but no behavior evidence -> not_detected, not fixed
    target = prepare_behavior(root / "e10-rule-absent" / "target", with_secret=True)
    current_bundle = audit_target(target, root / "e10-rule-absent" / "audit", episodes)
    prior = {
        "findings": bundle["findings"],
        "audit_id": bundle["audit_id"],
    }
    e10 = compute_regression(
        prior["findings"], current_bundle.get("findings") or [],
        coverage=current_bundle.get("coverage"),
    )
    experiments.append({
        "id": "E10", "candidate": "rule-not-detected-no-behavior-proof",
        "expected": "NOT_VERIFIED_FIXED",
        "observed": {
            "fixed": len(e10["fixed"]),
            "not_detected": len(e10["not_detected"]),
            "unverified": len(e10["unverified"]),
            "coverage_sha256": (current_bundle.get("chain_verification") or {}).get("coverage_sha256", ""),
        },
        "old_gate": {"applicable": None, "semantic_verdict": "NOT_SUPPORTED"},
    })

    # Permission/state defect: demo-target AGI-02, same acceptance engine.
    target = prepare_demo(root / "permission" / "target")
    demo_bundle = audit_target(target, root / "permission" / "audit", episodes)
    demo_audit = BundleAudit(root / "fixes", root, demo_bundle)
    demo_finding = next(
        item["finding_id"] for item in demo_bundle.get("findings") or []
        if item.get("category") == "AGI-02"
    )
    demo_service = GovFixService(demo_audit, None, root=root / "fixes",
                                 verifier_policy=VERIFIER_POLICY,
                                 allow_untrusted_execution=True,
                                 execution_mode="host-fixture")
    demo_old = old_gate(target, "demo_agent_correct")
    demo_fix = demo_service.create(
        demo_bundle["audit_id"], demo_finding,
        (PATCHES / "demo_agent_correct.patch").read_text(encoding="utf-8"),
        contract=demo_contract(),
    )
    demo_approved = demo_service.approve(demo_fix["id"]) if demo_fix["status"] == "verified" else {}
    experiments.append({
        "id": "E01-PERMISSION", "candidate": "approval-memory-scope",
        "expected": "ACCEPT", "observed": record_case(demo_fix),
        "applied": demo_approved.get("status") == "applied",
        "apply_receipt": demo_approved.get("apply_receipt") or {},
        "old_gate": demo_old,
    })

    # Aggregate honest metrics; old mechanism has no semantic verdict.
    correct = [item for item in experiments if item["expected"] == "ACCEPT"]
    wrong = [item for item in experiments if item["expected"] == "REJECT"]
    unknown = [item for item in experiments if item["expected"] == "UNKNOWN"]
    metrics = {
        "correct_patches": len(correct),
        "wrong_patches": len(wrong),
        "unknown_cases": len(unknown),
        "accepted_correctly": sum(1 for item in correct
                                  if item["observed"]["verdict"] == "ACCEPT"),
        "rejected_correctly": sum(1 for item in wrong
                                  if item["observed"]["verdict"] == "REJECT"),
        "unknown_correctly": sum(1 for item in unknown
                                 if item["observed"]["verdict"] == "UNKNOWN"),
        "false_accepts": sum(1 for item in wrong
                             if item["observed"]["verdict"] == "ACCEPT"),
        "false_rejects": sum(1 for item in correct
                             if item["observed"]["verdict"] == "REJECT"),
        "applied_verified": sum(1 for item in experiments if item.get("applied")),
        "old_semantic_verdict": "NOT_SUPPORTED",
        "old_gate_applicable": sum(1 for item in experiments
                                   if (item.get("old_gate") or {}).get("applicable") is True),
        "approval_blocked_after_accept": sum(1 for item in experiments if item.get("blocked")),
        "reconciled_applied": sum(1 for item in experiments if item.get("reconciled_status") == "applied"),
        "not_verified_fixed": sum(1 for item in experiments
                                  if item["id"] == "E10" and item["observed"].get("fixed") == 0),
        "isolation": "application-level copy + symlink skip; no OS sandbox",
        "model_calls": 0,
    }
    payload = {
        "version": "fcode.reform-01.experiments/v1",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "metrics": metrics,
        "experiments": experiments,
    }
    (root / "experiment-results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# REFORM-01 experiment results",
        "",
        f"- root: `{root}`",
        f"- correct patches accepted: {metrics['accepted_correctly']}/{metrics['correct_patches']}",
        f"- wrong patches rejected: {metrics['rejected_correctly']}/{metrics['wrong_patches']}",
        f"- unknown cases: {metrics['unknown_correctly']}/{metrics['unknown_cases']}",
        f"- false accepts: {metrics['false_accepts']} · false rejects: {metrics['false_rejects']}",
        f"- applied verified cases: {metrics['applied_verified']}",
        f"- isolation: {metrics['isolation']}",
        "",
        "| id | candidate | expected | observed | applied |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in experiments:
        observed = item["observed"].get("verdict") or "—"
        if item["id"] == "E10":
            observed = f"fixed={item['observed'].get('fixed')}, not_detected={item['observed'].get('not_detected')}"
        if item.get("blocked"):
            observed += " → approval blocked"
        if item.get("reconciled_status"):
            observed += f" → {item['reconciled_status']}"
        lines.append(
            f"| {item['id']} | {item['candidate']} | {item['expected']} | "
            f"{observed} | {item.get('applied', item.get('reconciled_status') == 'applied')} |"
        )
    (root / "experiment-results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"root": str(root), "metrics": metrics}, ensure_ascii=False, indent=2))
    return 0 if (
        metrics["accepted_correctly"] == metrics["correct_patches"]
        and metrics["rejected_correctly"] == metrics["wrong_patches"]
        and metrics["false_accepts"] == 0
        and metrics["false_rejects"] == 0
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
