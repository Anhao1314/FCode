"""REFORM-01.1: verifier admission, evidence identity, behaviour binding gates."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowaudit.acceptance import (  # noqa: E402
    ACCEPT,
    REJECT,
    UNKNOWN,
    AcceptanceContract,
    VerifierPolicy,
    admit_verifier,
    evaluate_acceptance,
    safe_copy_target,
    tree_hash,
)
from flowaudit.acceptance.model import (  # noqa: E402
    AcceptanceContract as Contract,
)
from gov_fixes import GovFixService  # noqa: E402

SCRIPTS = (ROOT / "fixtures" / "acceptance" / "scripts").resolve()
BEHAVIOR = ROOT / "fixtures" / "acceptance" / "behavior"
PATCHES = ROOT / "fixtures" / "acceptance" / "patches"


def trusted() -> VerifierPolicy:
    return VerifierPolicy((SCRIPTS,))


def contract() -> Contract:
    return Contract(
        verification=f"python3 {SCRIPTS / 'behavior_verify.py'}",
        regression=f"python3 {SCRIPTS / 'behavior_regression.py'}",
        negative_control=f"python3 {SCRIPTS / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )


class AdmissionTest(unittest.TestCase):
    def test_workspace_relative_entry_is_untrusted(self):
        admission = admit_verifier(
            "python3 verify.py", workspace=Path("/tmp/candidate"), policy=trusted())
        self.assertFalse(admission.admitted)
        self.assertEqual(admission.reason_code, "VERIFIER_UNTRUSTED")

    def test_missing_policy_is_untrusted(self):
        admission = admit_verifier(
            f"python3 {SCRIPTS / 'behavior_verify.py'}",
            workspace=Path("/tmp/candidate"), policy=VerifierPolicy(()))
        self.assertFalse(admission.admitted)
        self.assertIn("no host verifier root", admission.reason)

    def test_entry_inside_candidate_is_refused_even_if_root_matches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            candidate = root / "candidate"
            candidate.mkdir()
            script = candidate / "verify.py"
            script.write_text("print('ok')\n", encoding="utf-8")
            admission = admit_verifier(
                f"python3 {script}", workspace=candidate,
                policy=VerifierPolicy((script.parent,)),
                protected_roots=(candidate,),
            )
            self.assertFalse(admission.admitted)

    def test_symlink_alias_does_not_launder_trust(self):
        with tempfile.TemporaryDirectory() as tmp:
            alias = pathlib.Path(tmp) / "verify.py"
            alias.symlink_to(SCRIPTS / "behavior_verify.py")
            admission = admit_verifier(
                f"python3 {alias}", workspace=Path("/tmp/candidate"), policy=trusted())
            self.assertFalse(admission.admitted)
            self.assertIn("symlink", admission.reason)

    def test_unsupported_interpreter_is_explicit(self):
        admission = admit_verifier(
            "bash /host/verify.sh", workspace=Path("/tmp/candidate"), policy=trusted())
        self.assertFalse(admission.admitted)
        self.assertEqual(admission.reason_code, "VERIFIER_COMMAND_UNSUPPORTED")

    def test_trusted_entry_is_admitted_with_digest(self):
        admission = admit_verifier(
            f"python3 {SCRIPTS / 'behavior_verify.py'}",
            workspace=Path("/tmp/candidate"), policy=trusted())
        self.assertTrue(admission.admitted)
        self.assertEqual(len(admission.entry_digest), 64)


class RunnerGateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.baseline = safe_copy_target(BEHAVIOR, self.base / "baseline")
        self.candidate = safe_copy_target(BEHAVIOR, self.base / "candidate")

    def _apply(self, name: str):
        import subprocess

        patch = self.base / "patch.diff"
        patch.write_text((PATCHES / name).read_text(encoding="utf-8"), encoding="utf-8")
        completed = subprocess.run(["git", "apply", str(patch)],
                                   cwd=self.candidate.root, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def _evaluate(self, *, frozen=None, policy=None, finding=None, paths=("calc.py",)):
        return evaluate_acceptance(
            self.baseline.root, self.candidate.root,
            baseline_tree_hash=self.baseline.tree_hash,
            candidate_tree_hash=tree_hash(self.candidate.root),
            patch_sha256="a" * 64,
            contract=frozen or contract(),
            patch_paths=paths,
            finding=finding or {"finding_id": "F-1",
                                "location": {"file": "calc.py", "line": 11, "symbol": "add"}},
            verifier_policy=policy or trusted(),
        )

    def test_workspace_verifier_yields_unknown_and_runs_nothing(self):
        self._apply("behavior_correct.patch")
        verdict, evidence = self._evaluate(frozen=Contract(
            verification="python3 verify.py",
            regression=contract().regression,
            negative_control=contract().negative_control,
        ))
        self.assertEqual(verdict.status, UNKNOWN)
        self.assertIn("VERIFIER_UNTRUSTED", verdict.reason_codes)
        self.assertEqual(evidence["checks"], [])

    def test_untrusted_regression_only_is_enough_to_block(self):
        self._apply("behavior_correct.patch")
        verdict, _ = self._evaluate(frozen=Contract(
            verification=contract().verification,
            regression="python3 noop.py",
            negative_control=contract().negative_control,
        ))
        self.assertEqual(verdict.status, UNKNOWN)
        self.assertIn("VERIFIER_UNTRUSTED", verdict.reason_codes)

    def test_trusted_verifier_accepts_correct_patch(self):
        self._apply("behavior_correct.patch")
        verdict, evidence = self._evaluate()
        self.assertEqual(verdict.status, ACCEPT)
        self.assertEqual(evidence["verifier"]["execution_trust_mode"],
                         "host-owned-verifier")

    def test_mid_run_verifier_rewrite_is_unknown(self):
        """A verifier that rewrites itself mid-run must not produce ACCEPT."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            verifiers = root / "verifiers"
            shutil.copytree(SCRIPTS, verifiers)
            entry = verifiers / "behavior_verify.py"
            entry.write_text(
                "import pathlib\n"
                "from calc import add\n"
                "pathlib.Path(__file__).write_text('# rewritten\\n')\n"
                "assert add(2, 3) == 5\n",
                encoding="utf-8",
            )
            candidate = safe_copy_target(BEHAVIOR, root / "candidate")
            baseline = safe_copy_target(BEHAVIOR, root / "baseline")
            import subprocess

            patch = root / "p.diff"
            patch.write_text(
                (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            subprocess.run(["git", "apply", str(patch)], cwd=candidate.root, check=True)
            verdict, evidence = evaluate_acceptance(
                baseline.root, candidate.root,
                baseline_tree_hash=baseline.tree_hash,
                candidate_tree_hash=tree_hash(candidate.root),
                patch_sha256="a" * 64,
                contract=Contract(
                    verification=f"python3 {entry}",
                    regression=f"python3 {verifiers / 'behavior_regression.py'}",
                    negative_control=f"python3 {verifiers / 'behavior_negative.py'}",
                    baseline_signal="add(2, 3) = -1",
                ),
                patch_paths=("calc.py",),
                finding={"finding_id": "F-1",
                         "location": {"file": "calc.py", "line": 11, "symbol": "add"}},
                verifier_policy=VerifierPolicy((verifiers,)),
            )
            self.assertEqual(verdict.status, UNKNOWN)
            self.assertIn("VERIFIER_INTEGRITY_VIOLATION", verdict.reason_codes)
            commands = evidence["verifier"]["commands"]
            self.assertFalse(commands["verification"]["integrity_unchanged"])
            self.assertTrue(commands["regression"]["integrity_unchanged"])

    def test_confirmation_only_binding_is_rejected(self):
        self._apply("behavior_correct.patch")
        verdict, _ = self._evaluate(
            frozen=Contract(
                verification=contract().verification,
                regression=contract().regression,
                negative_control=contract().negative_control,
                behavior_confirmed=True,
            ),
            finding={"finding_id": "F-NO-ANCHOR"},
        )
        self.assertEqual(verdict.status, REJECT)
        self.assertIn("BEHAVIOR_BINDING_CONFIRMATION_ONLY", verdict.reason_codes)


class EvidenceIdentityTest(unittest.TestCase):
    def test_audit_dir_and_audit_id_are_distinct_keys(self):
        """The fix record must carry the directory key used by AuditService."""
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            target = base / "repo" / "proj"
            shutil.copytree(BEHAVIOR, target)
            audit_root = base / "work" / "audit" / "by-directory"
            audit_root.mkdir(parents=True)

            class Audit:
                def __init__(self):
                    self.root = base / "work" / "audit"
                    self.repo = base / "repo"
                    self.reads: list[str] = []

                def bundle(self, name):
                    return {"audit_id": "internal-id-1",
                            "target": {"identity": str(target), "profile": "source"},
                            "findings": [{"finding_id": "F-1",
                                          "location": {"file": "calc.py", "line": 11,
                                                       "symbol": "add"},
                                          "poc_refs": ["POC-1"]}]}

                def evidence(self, name, poc_id):
                    self.reads.append(str(name))
                    if str(name) != "by-directory":
                        return {"error": "not found"}, 404
                    return {"poc_id": poc_id, "audit_id": "internal-id-1",
                            "notes": "fixture"}

            audit = Audit()
            service = GovFixService(audit, None, root=base / "work" / "fixes",
                                    verifier_policy=trusted(),
                                    allow_untrusted_execution=True)
            fix = service.create(
                "by-directory", "F-1",
                (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                contract=contract(),
            )
            self.assertIn("by-directory", audit.reads)
            self.assertNotIn("internal-id-1", audit.reads)
            record = json.loads(
                (service.root / fix["id"] / "fix.json").read_text(encoding="utf-8"))
            self.assertEqual(record["audit_dir"], "by-directory")
            self.assertEqual(record["status"], "verified")

    def test_foreign_audit_evidence_forces_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            target = base / "repo" / "proj"
            shutil.copytree(BEHAVIOR, target)

            class Audit:
                def __init__(self):
                    self.root = base / "work" / "audit"
                    self.repo = base / "repo"

                def bundle(self, name):
                    return {"audit_id": "mine",
                            "target": {"identity": str(target), "profile": "source"},
                            "findings": [{"finding_id": "F-1",
                                          "location": {"file": "calc.py", "line": 11,
                                                       "symbol": "add"},
                                          "poc_refs": ["POC-1"]}]}

                def evidence(self, name, poc_id):
                    return {"poc_id": poc_id, "audit_id": "someone-else",
                            "notes": "foreign"}

            service = GovFixService(Audit(), None, root=base / "work" / "fixes",
                                    verifier_policy=trusted(),
                                    allow_untrusted_execution=True)
            fix = service.create(
                "mine", "F-1",
                (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                contract=contract(),
            )
            verdict = fix.get("verdict") or {}
            self.assertEqual(verdict.get("status"), UNKNOWN)
            self.assertIn("POC_EVIDENCE_IDENTITY_MISMATCH", verdict.get("reason_codes"))


class CommandStateIsolationTest(unittest.TestCase):
    """Each check now starts from its own snapshot of the same frozen input.

    Before REFORM-02 the three checks shared one writable tree, so a regression
    that wrote a marker was visible to the negative control and forced UNKNOWN.
    With per-check snapshots the marker cannot leak: the control passes and the
    verdict is decided by the candidate's behaviour alone.
    """

    def test_marker_from_regression_does_not_leak_into_control(self):
        from flowaudit.acceptance.runner import evaluate_acceptance

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            verifiers = root / "verifiers"
            shutil.copytree(SCRIPTS, verifiers)
            # A regression that leaves a marker file behind, and a control that
            # fails if the marker exists.
            (verifiers / "marker_regression.py").write_text(
                "import pathlib\n"
                "pathlib.Path('MARKER').write_text('x')\n"
                "print('ok')\n",
                encoding="utf-8",
            )
            (verifiers / "marker_control.py").write_text(
                "import pathlib\n"
                "assert not pathlib.Path('MARKER').exists(), 'MARKER leaked'\n"
                "print('control ok')\n",
                encoding="utf-8",
            )
            baseline = safe_copy_target(BEHAVIOR, root / "baseline")
            candidate = safe_copy_target(BEHAVIOR, root / "candidate")
            import subprocess

            patch = root / "p.diff"
            patch.write_text((PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                             encoding="utf-8")
            subprocess.run(["git", "apply", str(patch)], cwd=candidate.root, check=True)
            verdict, _ = evaluate_acceptance(
                baseline.root, candidate.root,
                baseline_tree_hash=baseline.tree_hash,
                candidate_tree_hash=tree_hash(candidate.root),
                patch_sha256="a" * 64,
                contract=Contract(
                    verification=f"python3 {verifiers / 'behavior_verify.py'}",
                    regression=f"python3 {verifiers / 'marker_regression.py'}",
                    negative_control=f"python3 {verifiers / 'marker_control.py'}",
                    baseline_signal="add(2, 3) = -1",
                ),
                patch_paths=("calc.py",),
                finding={"finding_id": "F-1",
                         "location": {"file": "calc.py", "line": 11, "symbol": "add"}},
                verifier_policy=VerifierPolicy((verifiers,)),
            )
            # The marker is written by the regression check; the control runs in
            # its own snapshot and must not see it.
            self.assertEqual(verdict.status, ACCEPT)
            control = next(c for c in verdict.checks if c.name == "candidate_negative_control")
            self.assertTrue(control.passed, control.stderr_tail[-200:])
            # And the leak is gone for the baseline side too.
            baseline_control = next(
                c for c in verdict.checks if c.name == "baseline_negative_control")
            self.assertTrue(baseline_control.passed)


class AcceptanceProjectionTest(unittest.TestCase):
    """A legacy ACCEPT without verifier evidence must not project as fixed."""

    def _case(self, root: Path, *, verifier: dict | None) -> None:
        case_dir = root / "fix-legacy"
        case_dir.mkdir(parents=True)
        payload = {
            "schema_version": "fcode.defect-case/v1",
            "case_id": "fix-legacy",
            "audit_id": "audit-a",
            "finding_id": "F-1",
            "verdict": {"status": "ACCEPT", "reason_codes": ["ACCEPTED"],
                        "evidence_digest": "x" * 64},
            "verification": {"contract_digest": "c" * 64,
                             "evidence_digest": "x" * 64},
            "integration": {"status": "APPLIED"},
            "candidate": {"patch_sha256": "a" * 64},
        }
        if verifier is not None:
            payload["verification"]["verifier"] = verifier
        (case_dir / "case.json").write_text(json.dumps(payload), encoding="utf-8")

    def test_legacy_accept_applied_is_not_verified(self):
        from flowaudit.acceptance.store import acceptance_records

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "fixes"
            self._case(root, verifier=None)
            record = acceptance_records(root, "audit-a")["F-1"]
            self.assertEqual(record["verdict"], "ACCEPT")
            self.assertEqual(record["integration_status"], "APPLIED")
            self.assertFalse(record["verified"])
            self.assertEqual(record["qualification"],
                             "legacy-without-verifier-evidence")

    def test_current_policy_accept_applied_is_verified(self):
        from flowaudit.acceptance.store import acceptance_records

        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "fixes"
            self._case(root, verifier={
                "execution_trust_mode": "host-owned-verifier",
                "commands": {
                    name: {"status": "TRUSTED", "entry_digest": "b" * 64}
                    for name in ("verification", "regression", "negative_control")
                },
            })
            record = acceptance_records(root, "audit-a")["F-1"]
            self.assertTrue(record["verified"])
            self.assertTrue(record["qualified"])


class LegacyAdmissionTest(unittest.TestCase):
    def test_case_without_verifier_evidence_cannot_be_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            target = base / "repo" / "proj"
            shutil.copytree(BEHAVIOR, target)

            class Audit:
                def __init__(self):
                    self.root = base / "work" / "audit"
                    self.repo = base / "repo"

                def bundle(self, name):
                    return {"audit_id": "a1",
                            "target": {"identity": str(target), "profile": "source"},
                            "findings": [{"finding_id": "F-1",
                                          "location": {"file": "calc.py", "line": 11,
                                                       "symbol": "add"}}]}

            service = GovFixService(Audit(), None, root=base / "work" / "fixes",
                                    verifier_policy=trusted(),
                                    allow_untrusted_execution=True)
            fix = service.create(
                "a1", "F-1",
                (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                contract=contract(),
            )
            self.assertEqual(fix["status"], "verified")
            case_path = service.root / fix["id"] / "case.json"
            payload = json.loads(case_path.read_text(encoding="utf-8"))
            payload["verification"].pop("verifier", None)
            case_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "re-evaluate"):
                service.approve(fix["id"])


if __name__ == "__main__":
    unittest.main()