"""Acceptance-first Fixer: isolated candidate, independent verdict, bound approval."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "viewer"))
sys.path.insert(0, str(ROOT / "src"))

from gov_fixes import GovFixService, parse_patch_paths  # noqa: E402
from flowaudit.acceptance import AcceptanceContract  # noqa: E402

FIXTURE = ROOT / "fixtures" / "acceptance" / "behavior"
SCRIPTS = ROOT / "fixtures" / "acceptance" / "scripts"
PATCHES = ROOT / "fixtures" / "acceptance" / "patches"


def contract() -> AcceptanceContract:
    return AcceptanceContract(
        verification=f"python3 {SCRIPTS / 'behavior_verify.py'}",
        regression=f"python3 {SCRIPTS / 'behavior_regression.py'}",
        negative_control=f"python3 {SCRIPTS / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )


class FakeAudit:
    def __init__(self, root, repo, target, profile="source"):
        self.root = root
        self.repo = repo
        self.bundle_data = {
            "audit_id": "audit-1",
            "target": {"identity": str(target), "profile": profile},
            "findings": [{
                "finding_id": "F-1",
                "category": "VIBE-03",
                "root_cause_group": "silent-catch",
                "severity": "medium",
            }],
        }

    def bundle(self, name):
        return self.bundle_data if name == "audit-1" else ({"error": "not found"}, 404)


class GovFixServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.repo = base / "repo"
        self.target = self.repo / "project"
        shutil.copytree(FIXTURE, self.target)
        self.audit = FakeAudit(base / "work" / "audit", self.repo, self.target)
        self.reaudited: list[str] = []
        self.service = GovFixService(
            self.audit,
            lambda target: (self.reaudited.append(target) or {"run_id": "gov-reaudit"}),
            root=base / "work" / "fixes",
            # Candidate execution is explicitly authorized in tests; production
            # defaults to refusing before anything is copied or run.
            allow_untrusted_execution=True,
        )

    def create(self, name="behavior_correct", **kwargs):
        patch = (PATCHES / f"{name}.patch").read_text(encoding="utf-8")
        return self.service.create(
            "audit-1", "F-1", patch,
            contract=kwargs.pop("contract", contract()),
            **kwargs,
        )

    def test_correct_patch_reaches_verified_then_applies_verified_content(self):
        fix = self.create()
        self.assertEqual(fix["status"], "verified")
        self.assertEqual(fix["verdict"]["status"], "ACCEPT")
        self.assertEqual((self.target / "calc.py").read_text().count("return a - b"), 1,
                         "original target must not change before approval")
        self.assertTrue((self.service.root / fix["id"] / "baseline").is_dir())
        self.assertTrue((self.service.root / fix["id"] / "candidate").is_dir())
        self.assertTrue((self.service.root / fix["id"] / "case.json").is_file())

        approved = self.service.approve(fix["id"])
        self.assertEqual(approved["status"], "applied")
        self.assertEqual((self.target / "calc.py").read_text().count("return a + b"), 1)
        receipt = json.loads(
            (self.service.root / fix["id"] / "apply.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["approval_id"], approved["approval_id"])
        self.assertEqual(receipt["candidate_tree_hash"], fix["candidate_tree_hash"])
        self.assertEqual(self.reaudited, [str(self.target.resolve())])
        case = self.service.case(fix["id"])
        self.assertEqual(case["integration"]["status"], "APPLIED")
        with self.assertRaises(ValueError):
            self.service.approve(fix["id"])

    def test_wrong_patch_is_rejected(self):
        fix = self.create("behavior_wrong")
        self.assertEqual(fix["status"], "rejected")
        self.assertIn("CANDIDATE_VERIFICATION_FAILED", fix["verdict"]["reason_codes"])
        self.assertNotEqual(
            (self.target / "calc.py").read_text().count("return a * b"), 0)

    def test_masking_patch_is_rejected_by_negative_control(self):
        fix = self.create("behavior_masking")
        self.assertEqual(fix["status"], "rejected")
        self.assertIn("CANDIDATE_NEGATIVE_CONTROL_FAILED", fix["verdict"]["reason_codes"])

    def test_regression_patch_is_rejected(self):
        fix = self.create("behavior_regression")
        self.assertEqual(fix["status"], "rejected")
        self.assertIn("CANDIDATE_REGRESSION_FAILED", fix["verdict"]["reason_codes"])

    def test_repo_test_edit_is_not_a_forbidden_path(self):
        """Editing the repository's own tests is legitimate; only the host-owned
        judge and git metadata are frozen.

        This candidate only adds a test and does not fix ``add``, so it must be
        rejected **on behaviour**, not on a path rule.
        """
        fix = self.create("behavior_test_edit")
        self.assertEqual(fix["status"], "rejected")
        self.assertNotIn("PATCH_FORBIDDEN_PATH", fix["verdict"]["reason_codes"])
        self.assertIn("CANDIDATE_VERIFICATION_FAILED", fix["verdict"]["reason_codes"])

    def test_missing_contract_is_unknown_and_cannot_be_approved(self):
        fix = self.service.create(
            "audit-1", "F-1",
            (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
            contract=AcceptanceContract(verification=f"python3 {SCRIPTS / 'behavior_verify.py'}"),
        )
        self.assertEqual(fix["status"], "unknown")
        self.assertEqual(fix["verdict"]["status"], "UNKNOWN")
        with self.assertRaises(ValueError):
            self.service.approve(fix["id"])

    def test_patch_change_after_acceptance_is_blocked(self):
        fix = self.create()
        path = self.service.root / fix["id"] / "changes.patch"
        path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "patch changed"):
            self.service.approve(fix["id"])

    def test_baseline_change_after_acceptance_is_blocked(self):
        fix = self.create()
        (self.target / "calc.py").write_text(
            (self.target / "calc.py").read_text(encoding="utf-8") + "# operator edit\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "baseline changed"):
            self.service.approve(fix["id"])

    def test_apply_interruption_reconciles_instead_of_reapplying(self):
        def boom(stage):
            if stage == "after_apply":
                raise RuntimeError("controlled crash")

        service = GovFixService(
            self.audit,
            lambda target: {"run_id": "gov-reaudit"},
            root=self.repo.parent / "work" / "fixes",
            fault_hook=boom,
            allow_untrusted_execution=True,
        )
        fix = service.create("audit-1", "F-1",
                             (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                             contract=contract())
        with self.assertRaisesRegex(RuntimeError, "controlled crash"):
            service.approve(fix["id"])
        self.assertEqual(service.get(fix["id"])["status"], "applied")
        self.assertIn("return a + b", (self.target / "calc.py").read_text())

    def test_interruption_after_journal_reverts_to_verified_without_apply(self):
        def boom(stage):
            if stage == "after_journal":
                raise RuntimeError("controlled crash before apply")

        service = GovFixService(
            self.audit, None, root=self.repo.parent / "work" / "fixes",
            allow_untrusted_execution=True,
            fault_hook=boom,
        )
        fix = service.create("audit-1", "F-1",
                             (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8"),
                             contract=contract())
        with self.assertRaisesRegex(RuntimeError, "before apply"):
            service.approve(fix["id"])
        reconciled = service.get(fix["id"])
        self.assertEqual(reconciled["status"], "verified")
        self.assertEqual((self.target / "calc.py").read_text().count("return a - b"), 1)

    def test_non_applying_patch_is_rejected_and_cleaned(self):
        bad = (PATCHES / "behavior_correct.patch").read_text().replace(
            "return a - b", "return a - different")
        fix = self.service.create("audit-1", "F-1", bad, contract=contract())
        self.assertEqual(fix["status"], "rejected")
        self.assertIn("PATCH_DOES_NOT_APPLY", fix["verdict"]["reason_codes"])
        self.assertEqual((self.target / "calc.py").read_text().count("return a - b"), 1)

    def test_unsafe_paths_are_rejected(self):
        with self.assertRaises(ValueError):
            parse_patch_paths("--- a/../../etc/passwd\n+++ b/../../etc/passwd\n")
        with self.assertRaises(ValueError):
            parse_patch_paths("--- a/.git/config\n+++ b/.git/config\n")
        incomplete = self.service.create("audit-1", "F-1", "--- a/calc.py\n+++ b/calc.py\n",
                                         contract=contract())
        self.assertEqual(incomplete["status"], "rejected")

    def test_artifact_and_outside_targets_are_refused(self):
        artifact = FakeAudit(self.audit.root, self.repo, self.target, profile="artifact")
        service = GovFixService(artifact, self.reaudited.append,
                                root=self.audit.root.parent / "fixes",
                                allow_untrusted_execution=True)
        with self.assertRaisesRegex(ValueError, "artifact"):
            service.create("audit-1", "F-1", "patch")

        outside = FakeAudit(self.audit.root, self.repo, pathlib.Path(self.tmp.name) / "outside")
        outside.bundle_data["target"]["identity"] = str(pathlib.Path(self.tmp.name) / "outside")
        (pathlib.Path(self.tmp.name) / "outside").mkdir()
        service = GovFixService(outside, None, root=self.audit.root.parent / "fixes",
                                allow_untrusted_execution=True)
        with self.assertRaisesRegex(ValueError, "escapes"):
            service.create("audit-1", "F-1", "patch")

    def test_delegate_runs_same_acceptance_as_external_patch(self):
        calls = []
        state = {"finished": False, "patch": "", "source": "", "error": ""}

        def delegate(objective, project_path, verification, model_key):
            calls.append((objective, project_path, verification, model_key))
            return {"run_id": "work-1"}

        def lookup(run_id):
            return {"finished": state["finished"], "status": "running",
                    "patch": state["patch"], "source": state["source"],
                    "error": state["error"]}

        service = GovFixService(
            self.audit, None, root=self.repo.parent / "work" / "fixes",
            allow_untrusted_execution=True,
            delegate=delegate, work_lookup=lookup,
        )
        # The delegate entry must be able to freeze the same behaviour contract
        # as an external patch; otherwise a passing Work patch would be
        # untestable against the registered finding.
        frozen = contract()
        fix = service.delegate_fix(
            "audit-1", "F-1", frozen.verification,
            regression=frozen.regression, negative_control=frozen.negative_control,
            contract=frozen,
        )
        self.assertEqual(fix["status"], "delegated")
        self.assertEqual(calls[0][1], str(self.target.resolve()))
        state.update(finished=True, patch=(PATCHES / "behavior_correct.patch").read_text(),
                     source=str(self.target.resolve()))
        verified = service.get(fix["id"])
        self.assertEqual(verified["status"], "verified")
        approved = service.approve(fix["id"])
        self.assertEqual(approved["status"], "applied")

    def test_delegation_failure_is_visible(self):
        def delegate(objective, project_path, verification, model_key):
            return {"run_id": "work-1"}

        def lookup(run_id):
            return {"finished": True, "status": "failed", "patch": "",
                    "source": str(self.target), "error": "model failed"}

        service = GovFixService(
            self.audit, None, root=self.repo.parent / "work" / "fixes",
            allow_untrusted_execution=True,
            delegate=delegate, work_lookup=lookup,
        )
        frozen = contract()
        fix = service.delegate_fix(
            "audit-1", "F-1", frozen.verification,
            regression=frozen.regression, negative_control=frozen.negative_control,
        )
        failed = service.get(fix["id"])
        self.assertEqual(failed["status"], "delegation_failed")
        self.assertIn("model failed", failed["error"])

    def test_list_and_case_projection(self):
        fix = self.create()
        rows = self.service.list()
        self.assertEqual([item["id"] for item in rows], [fix["id"]])
        case = self.service.case(fix["id"])
        self.assertEqual(case["case_id"], fix["id"])
        self.assertEqual(case["verdict"]["status"], "ACCEPT")
        self.assertEqual(case["target"]["baseline_tree_hash"], fix["baseline_tree_hash"])

    def test_case_invariant_rejects_contract_digest_mismatch(self):
        from flowaudit.acceptance import DefectCase

        fix = self.create()
        case = self.service.case(fix["id"])
        case["acceptance_contract"]["verification"] = "python3 something-else.py"
        with self.assertRaisesRegex(ValueError, "contract digest"):
            DefectCase.from_dict(case).validate()


if __name__ == "__main__":
    unittest.main()
