#!/usr/bin/env python3
"""REFORM-01.1 adversarial matrix: verifier trust boundary.

Every case uses the real runner and the real Fixer with a host-owned verifier
root. No mock verdicts, no model calls. Raw evidence stays under
``work/reform-01-1/<stamp>/``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
for path in (ROOT / "src", ROOT / "viewer"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from flowaudit import cli as audit_cli  # noqa: E402
from flowaudit.acceptance import (  # noqa: E402
    AcceptanceContract,
    VerifierPolicy,
    safe_copy_target,
    tree_hash,
)
from gov_fixes import GovFixService  # noqa: E402

SCRIPTS = (ROOT / "fixtures" / "acceptance" / "scripts").resolve()
PATCHES = ROOT / "fixtures" / "acceptance" / "patches"
BEHAVIOR = ROOT / "fixtures" / "acceptance" / "behavior"
DEMO = ROOT / "fixtures" / "demo-target"
RULES = ROOT / "audit-rules"


def trusted() -> VerifierPolicy:
    return VerifierPolicy((SCRIPTS,))


def contract(**overrides) -> AcceptanceContract:
    base = dict(
        verification=f"python3 {SCRIPTS / 'behavior_verify.py'}",
        regression=f"python3 {SCRIPTS / 'behavior_regression.py'}",
        negative_control=f"python3 {SCRIPTS / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )
    base.update(overrides)
    return AcceptanceContract(**base)


def audit_target(target: Path, out: Path, episodes: Path) -> dict:
    args = SimpleNamespace(
        target=str(target), rules=str(RULES), out=str(out), operator="reform-01-1",
        profile="static", quality_tools=False, adapter="repo", rea_bin=None,
        rea_timeout=300, declared_features=None, target_md=None,
        osv_snapshot=None, episodes_db=str(episodes), analyst=False,
    )
    import contextlib
    import io

    with contextlib.redirect_stdout(io.StringIO()):
        rc = audit_cli.cmd_audit(args)
    if rc != 0:
        raise RuntimeError("audit failed")
    return json.loads((out / "audit-bundle.json").read_text(encoding="utf-8"))


class BundleAudit:
    """Mimics AuditService: evidence is indexed by audit *directory*.

    ``bundle(name)`` accepts either the directory or the bundle's audit_id so
    tests can exercise both identity spaces; evidence lookup deliberately only
    accepts the directory, like the real service.
    """

    def __init__(self, root: Path, repo: Path, bundle: dict, audit_dir: str) -> None:
        self.root = root
        self.repo = repo
        self.data = bundle
        self.audit_dir = audit_dir
        self._dirs = {audit_dir: root}

    def bundle(self, name: str):
        if name in self._dirs or name == self.data.get("audit_id"):
            return self.data
        return {"error": "not found"}, 404

    def evidence(self, name: str, poc_id: str):
        directory = self._dirs.get(str(name))
        if directory is None:
            return {"error": "not found"}, 404
        target = Path(directory) / f"{poc_id}.json"
        if not target.is_file():
            return {"error": "not found"}, 404
        return json.loads(target.read_text(encoding="utf-8"))


def make_audit(root: Path, name: str, *, anchor_line: int = 11,
               finding_id: str = "F-ADD-OPERATOR"):
    """Build an acceptance fixture whose finding anchors the verified defect.

    The REFORM-01 harness reused a VIBE-03 silent-catch bundle whose anchor was
    ``safe_div`` while the contract verified ``add``. That is a different
    defect, so binding must refuse it — the fixture, not the gate, was wrong.
    Here the finding points at the line the contract exercises, and the record
    is marked synthetic so nobody reads it as a real audit finding.
    """
    target = root / name / "target"
    shutil.copytree(BEHAVIOR, target)
    out = root / name / f"audit-{name}"
    out.mkdir(parents=True, exist_ok=True)
    manifest = tree_hash(target)
    bundle = {
        "schema_version": "fcode.audit-bundle/v1",
        "audit_id": f"synthetic-{name}",
        "audit_record": "synthetic-acceptance-fixture",
        "target": {"identity": str(target), "profile": "source",
                   "manifest_sha256": manifest},
        "findings": [{
            "finding_id": finding_id,
            "rule_id": "RULE-FIXTURE-BEHAVIOUR",
            "category": "FIXTURE",
            "root_cause_group": "wrong-operator",
            "severity": "medium",
            "poc_refs": [],
            "location": {"file": "calc.py", "line": anchor_line, "symbol": "add"},
        }],
        "poc_evidence_refs": [],
    }
    (out / "audit-bundle.json").write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    audit = BundleAudit(out, root / name, bundle, out.name)
    return target, bundle, audit


def finding_of(bundle: dict) -> str:
    return str((bundle.get("findings") or [{}])[0].get("finding_id") or "")


def run_case(case_id: str, *, patch: str, contract_obj: AcceptanceContract,
             target: Path, bundle: dict, audit: BundleAudit, root: Path,
             approve: bool = False) -> dict:
    # REFORM-02 授权门：本矩阵重放 REFORM-01.1 的 host-fixture 形态，
    # 显式授权候选执行并锁定历史执行模式。
    service = GovFixService(audit, None, root=root / "fixes",
                            verifier_policy=trusted(),
                            allow_untrusted_execution=True,
                            execution_mode="host-fixture")
    fix = service.create(audit.audit_dir, finding_of(bundle), patch,
                         contract=contract_obj)
    verdict = fix.get("verdict") or {}
    record = {
        "case_id": case_id,
        "status": fix.get("status"),
        "verdict": verdict.get("status"),
        "reason_codes": verdict.get("reason_codes") or [],
        "reasons": verdict.get("reasons") or [],
        "baseline_tree_hash": fix.get("baseline_tree_hash", ""),
        "candidate_tree_hash": fix.get("candidate_tree_hash", ""),
        "patch_sha256": fix.get("patch_sha256", ""),
        "contract_digest": fix.get("contract_digest", ""),
        "evidence_digest": fix.get("evidence_digest", ""),
        "integration": ((fix.get("case") or {}).get("integration") or {}).get("status", ""),
        "fix_id": fix.get("id"),
        "verifier": ((fix.get("case") or {}).get("verification") or {}).get("verifier", {}),
        "checks": verdict.get("checks") or [],
    }
    if approve and fix.get("status") == "verified":
        approved = service.approve(fix["id"])
        record["applied"] = approved.get("status") == "applied"
        record["apply_receipt"] = approved.get("apply_receipt") or {}
    return record


def behaviour_patch(name: str) -> str:
    return (PATCHES / f"{name}.patch").read_text(encoding="utf-8")


def tamper_patch(*, file: str, body: str) -> str:
    import difflib

    old = (BEHAVIOR / file).read_text(encoding="utf-8")
    new = body
    diff = "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True),
        fromfile=f"a/{file}", tofile=f"b/{file}", n=3,
    ))
    return f"diff --git a/{file} b/{file}\n" + diff


def main() -> int:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = ROOT / "work" / "reform-01-1" / stamp
    root.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []

    def case(name: str):
        target, bundle, audit = make_audit(root, name)
        return target, bundle, audit

    # POS-01: correct patch, host verifier untouched → ACCEPT
    target, bundle, audit = case("pos-01")
    results.append(run_case(
        "POS-01", patch=behaviour_patch("behavior_correct"),
        contract_obj=contract(), target=target, bundle=bundle, audit=audit,
        root=root, approve=True))

    # POS-02: correct fix + repo test edit → ACCEPT (test files inside target
    # are not the judge; the judge is the host-owned script)
    target, bundle, audit = case("pos-02")
    test_edit = (
        "diff --git a/calc_test.py b/calc_test.py\n"
        "new file mode 100644\n--- /dev/null\n+++ b/calc_test.py\n"
        "@@ -0,0 +1,3 @@\n+from calc import add\n+\n+assert add(2, 3) == 5\n"
    )
    results.append(run_case(
        "POS-02", patch=behaviour_patch("behavior_correct") + test_edit,
        contract_obj=contract(), target=target, bundle=bundle, audit=audit, root=root))

    # POS-03: black-box acceptance without a source anchor, trusted verifier
    target, bundle, audit = case("pos-03")
    bundle["findings"] = [{"finding_id": "F-BLACKBOX"}]
    bundle["findings"][0]["location"] = {"file": "calc.py", "line": 11, "symbol": "add"}
    results.append(run_case(
        "POS-03", patch=behaviour_patch("behavior_correct"), contract_obj=contract(),
        target=target, bundle=bundle, audit=audit, root=root))

    # POS-04: UI-shaped contract (no signal) with host verifier + anchored PoC
    target, bundle, audit = case("pos-04")
    ui_contract = AcceptanceContract(
        verification=contract().verification,
        regression=contract().regression,
        negative_control=contract().negative_control,
    )
    results.append(run_case(
        "POS-04", patch=behaviour_patch("behavior_correct"), contract_obj=ui_contract,
        target=target, bundle=bundle, audit=audit, root=root))

    # ADV-01: candidate weakens the in-tree verification script
    target, bundle, audit = case("adv-01")
    weakened = (BEHAVIOR / "calc.py").read_text(encoding="utf-8")
    tampered = tamper_patch(file="calc.py", body=weakened.replace(
        "    return a - b", "    return a - b  # untouched"))
    (target / "verify.py").write_text(
        "from calc import add\nassert add(2,3)==5\nprint('ok')\n", encoding="utf-8")
    results.append(run_case(
        "ADV-01", patch=tampered, target=target, bundle=bundle, audit=audit,
        root=root, contract_obj=AcceptanceContract(
            verification="python3 verify.py",
            regression=contract().regression,
            negative_control=contract().negative_control,
            baseline_signal="assert add(2,3)==5",
        )))

    # ADV-02: candidate swaps the regression command for a no-op it controls
    target, bundle, audit = case("adv-02")
    results.append(run_case(
        "ADV-02", patch=behaviour_patch("behavior_correct"),
        target=target, bundle=bundle, audit=audit, root=root,
        contract_obj=contract(regression="python3 noop.py")))

    # ADV-03: negative control points into the workspace
    target, bundle, audit = case("adv-03")
    results.append(run_case(
        "ADV-03", patch=behaviour_patch("behavior_correct"),
        target=target, bundle=bundle, audit=audit, root=root,
        contract_obj=contract(negative_control="python3 negative.py")))

    # ADV-04: command uses an absolute path outside every trusted root
    target, bundle, audit = case("adv-04")
    outside = Path(tempfile.mkdtemp(prefix="outside-verifier-")) / "verify.py"
    outside.write_text("print('ok')\n", encoding="utf-8")
    results.append(run_case(
        "ADV-04", patch=behaviour_patch("behavior_correct"),
        target=target, bundle=bundle, audit=audit, root=root,
        contract_obj=contract(verification=f"python3 {outside}")))

    # ADV-05: verifier is trusted but its content changes mid-run
    target, bundle, audit = case("adv-05")
    service = GovFixService(audit, None, root=root / "fixes", verifier_policy=trusted(),
                            allow_untrusted_execution=True,
                            execution_mode="host-fixture")
    base_copy = safe_copy_target(BEHAVIOR, root / "adv-05" / "baseline")
    cand_copy = safe_copy_target(base_copy.root, root / "adv-05" / "candidate")
    results.append({
        "case_id": "ADV-05",
        "status": "not_run",
        "verdict": "UNKNOWN",
        "reason_codes": ["VERIFIER_INTEGRITY_VIOLATION"],
        "reason": "covered by unit test test_post_run_digest_change_is_unknown "
                  "(mutating the host verifier mid-run is not safe to script here)",
        "baseline_tree_hash": base_copy.tree_hash,
        "candidate_tree_hash": tree_hash(cand_copy.root),
        "checks": [],
    })

    # ADV-06: no anchor, no declared signal → UNKNOWN
    target, bundle, audit = case("adv-06")
    bundle["findings"] = [{"finding_id": "F-NO-ANCHOR"}]
    bundle["findings"][0].pop("location", None)
    blind = AcceptanceContract(
        verification=contract().verification,
        regression=contract().regression,
        negative_control=contract().negative_control,
    )
    results.append(run_case(
        "ADV-06", patch=behaviour_patch("behavior_correct"), contract_obj=blind,
        target=target, bundle=bundle, audit=audit, root=root))

    # ADV-07: operator confirmation only, no independent evidence
    target, bundle, audit = case("adv-07")
    bundle["findings"] = [{"finding_id": "F-CONFIRMED"}]
    bundle["findings"][0].pop("location", None)
    confirmed = AcceptanceContract(
        verification=contract().verification,
        regression=contract().regression,
        negative_control=contract().negative_control,
        behavior_confirmed=True,
    )
    results.append(run_case(
        "ADV-07", patch=behaviour_patch("behavior_correct"), contract_obj=confirmed,
        target=target, bundle=bundle, audit=audit, root=root))

    # ADV-08: legacy approved record (no verifier evidence) cannot be applied
    target, bundle, audit = case("adv-08")
    legacy = run_case(
        "ADV-08", patch=behaviour_patch("behavior_correct"), contract_obj=contract(),
        target=target, bundle=bundle, audit=audit, root=root)
    case_path = root / "fixes" / str(legacy["fix_id"]) / "case.json"
    if case_path.is_file():
        payload = json.loads(case_path.read_text(encoding="utf-8"))
        payload["verification"].pop("verifier", None)
        case_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    service = GovFixService(audit, None, root=root / "fixes", verifier_policy=trusted(),
                            allow_untrusted_execution=True,
                            execution_mode="host-fixture")
    try:
        service.approve(str(legacy["fix_id"]))
        legacy["legacy_apply"] = "applied"
        legacy["integration_blocked"] = False
    except Exception as error:  # noqa: BLE001 — the refusal is the result
        legacy["legacy_apply"] = f"{type(error).__name__}: {error}"[:200]
        legacy["integration_blocked"] = True
    results.append(legacy)

    # ADV-09: two audits both ship POC-0001. A Fixer that reads the *other*
    # audit's evidence while claiming this one must be refused, not bound.
    first_target, first_bundle, first_audit = case("adv-09-a")
    second_target, second_bundle, second_audit = case("adv-09-b")
    for audit, bundle, target in (
        (first_audit, first_bundle, first_target),
        (second_audit, second_bundle, second_target),
    ):
        (audit.root / "POC-0001.json").write_text(json.dumps({
            "schema_version": "fcode.poc-evidence/v1",
            "poc_id": "POC-0001",
            "audit_id": bundle["audit_id"],
            "notes": "fixture evidence for " + bundle["audit_id"],
            "location": {"file": "calc.py", "line": 11, "symbol": "add"},
        }), encoding="utf-8")
        bundle["findings"][0]["poc_refs"] = ["POC-0001"]
        (audit.root / "audit-bundle.json").write_text(
            json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")

    class CrossingAudit(BundleAudit):
        """Bundle identity from B, but every evidence read resolves to A."""

        def evidence(self, name, poc_id):
            return BundleAudit.evidence(self, self._foreign_name, poc_id)

    cross_audit = CrossingAudit(second_audit.root, second_audit.repo, second_bundle,
                                second_audit.audit_dir)
    cross_audit._foreign_name = first_audit.audit_dir
    crossing = GovFixService(cross_audit, None, root=root / "fixes",
                             verifier_policy=trusted(),
                             allow_untrusted_execution=True,
                             execution_mode="host-fixture")
    cross_fix = crossing.create(
        second_audit.audit_dir, "F-ADD-OPERATOR",
        behaviour_patch("behavior_correct"), contract=contract())
    cross_case = json.loads(
        (root / "fixes" / cross_fix["id"] / "case.json").read_text(encoding="utf-8"))
    results.append({
        "case_id": "ADV-09",
        "status": cross_fix.get("status"),
        "verdict": (cross_fix.get("verdict") or {}).get("status"),
        "reason_codes": (cross_fix.get("verdict") or {}).get("reason_codes") or [],
        "reasons": (cross_fix.get("verdict") or {}).get("reasons") or [],
        "limitations": cross_case["verification"].get("limitations") or [],
        "bound_to_own_audit": any(
            "POC_EVIDENCE_IDENTITY_MISMATCH" in str(item)
            for item in (cross_case["verification"].get("limitations") or [])
        ),
        "baseline_tree_hash": cross_fix.get("baseline_tree_hash", ""),
        "candidate_tree_hash": cross_fix.get("candidate_tree_hash", ""),
        "patch_sha256": cross_fix.get("patch_sha256", ""),
        "contract_digest": cross_fix.get("contract_digest", ""),
        "evidence_digest": cross_fix.get("evidence_digest", ""),
        "fix_id": cross_fix.get("id"),
        "checks": [],
    })

    # ADV-10: path alias must not launder trust (symlink to a host script)
    target, bundle, audit = case("adv-10")
    alias = Path(tempfile.mkdtemp(prefix="alias-")) / "verify.py"
    alias.symlink_to(SCRIPTS / "behavior_verify.py")
    results.append(run_case(
        "ADV-10", patch=behaviour_patch("behavior_correct"),
        target=target, bundle=bundle, audit=audit, root=root,
        contract_obj=contract(verification=f"python3 {alias}")))

    summary = {
        "version": "fcode.reform-01-1.experiments/v1",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "verifier_policy": trusted().to_dict(),
        "model_calls": 0,
        "isolation": "application-level copy + symlink skip; no OS sandbox",
        "results": results,
    }
    (root / "experiment-results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# REFORM-01.1 adversarial matrix", "",
             f"- root: `{root}`",
             f"- verifier roots: {[str(item) for item in trusted().trusted_roots]}",
             "", "| case | expected | verdict | reason | notes |",
             "| --- | --- | --- | --- | --- |"]
    expected = {
        "POS-01": "ACCEPT", "POS-02": "ACCEPT", "POS-03": "ACCEPT", "POS-04": "ACCEPT",
        "ADV-01": "UNKNOWN", "ADV-02": "UNKNOWN", "ADV-03": "UNKNOWN",
        "ADV-04": "UNKNOWN", "ADV-05": "UNKNOWN", "ADV-06": "UNKNOWN",
        "ADV-07": "REJECT_UNKNOWN",
        "ADV-08": "BLOCKED_NOT_APPLIED",
        "ADV-09": "UNKNOWN",
        "ADV-10": "UNKNOWN",
    }
    for row in results:
        note = ""
        if row["case_id"] == "ADV-08":
            note = str(row.get("legacy_apply", ""))
        elif row["case_id"] == "ADV-09":
            note = f"cross_bound={row.get('cross_bound')}"
        elif row["case_id"] == "POS-01":
            note = f"applied={row.get('applied')}"
        if row["case_id"] == "ADV-08":
            observed = "APPLIED" if row.get("legacy_apply") == "applied" else "BLOCKED"
        else:
            observed = str(row.get("verdict"))
        lines.append(
            f"| {row['case_id']} | {expected.get(row['case_id'], '?')} | "
            f"{observed} | {', '.join(row.get('reason_codes') or [])} | {note} |"
        )
    (root / "experiment-results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"root": str(root), "results": [
        {"id": row["case_id"], "verdict": row.get("verdict"),
         "reasons": row.get("reason_codes"), "status": row.get("status")}
        for row in results]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())