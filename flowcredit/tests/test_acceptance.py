"""Acceptance primitives: bounded copy, runner verdicts, case invariants."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowaudit.acceptance import (  # noqa: E402
    ACCEPT,
    REJECT,
    UNKNOWN,
    AcceptanceContract,
    VerifierPolicy,
    evaluate_acceptance,
    safe_copy_target,
    tree_hash,
    verified_finding_ids,
)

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


class CopyTest(unittest.TestCase):
    def test_external_symlink_is_skipped_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            source = base / "source"
            source.mkdir()
            (source / "calc.py").write_text("x = 1\n", encoding="utf-8")
            outside = base / "outside.txt"
            outside.write_text("SECRET\n", encoding="utf-8")
            (source / "leak").symlink_to(outside)
            copied = safe_copy_target(source, base / "copy")
            self.assertFalse((copied.root / "leak").exists())
            self.assertTrue(any("symlink" in item for item in copied.limitations))
            self.assertNotIn(b"SECRET", b"".join(
                path.read_bytes() for path in copied.root.rglob("*") if path.is_file()
            ))

    def test_tree_hash_is_content_addressed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "tree"
            root.mkdir()
            (root / "a.txt").write_text("one\n", encoding="utf-8")
            first = tree_hash(root)
            (root / "a.txt").write_text("two\n", encoding="utf-8")
            self.assertNotEqual(first, tree_hash(root))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.baseline = safe_copy_target(FIXTURE, self.base / "baseline")
        self.candidate = safe_copy_target(FIXTURE, self.base / "candidate")

    def _apply(self, patch_name: str) -> None:
        patch = self.base / "patch.diff"
        patch.write_text((PATCHES / patch_name).read_text(encoding="utf-8"), encoding="utf-8")
        completed = subprocess.run(
            ["git", "apply", str(patch)], cwd=self.candidate.root,
            capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def _evaluate(self, patch_paths=("calc.py",), frozen=None, finding=None):
        return evaluate_acceptance(
            self.baseline.root,
            self.candidate.root,
            baseline_tree_hash=self.baseline.tree_hash,
            candidate_tree_hash=tree_hash(self.candidate.root),
            patch_sha256="a" * 64,
            contract=frozen or contract(),
            patch_paths=patch_paths,
            finding=finding or {"finding_id": "F-1", "category": "VIBE-03",
                                "root_cause_group": "silent-catch"},
            verifier_policy=VerifierPolicy((SCRIPTS.resolve(),)),
        )

    def test_correct_patch_accepted(self):
        self._apply("behavior_correct.patch")
        verdict, evidence = self._evaluate()
        self.assertEqual(verdict.status, ACCEPT)
        self.assertEqual(verdict.evidence_digest, evidence["evidence_digest"])
        self.assertEqual(len(verdict.checks), 6)

    def test_wrong_patch_rejected(self):
        self._apply("behavior_wrong.patch")
        verdict, _ = self._evaluate()
        self.assertEqual(verdict.status, REJECT)
        self.assertIn("CANDIDATE_VERIFICATION_FAILED", verdict.reason_codes)

    def test_masking_patch_rejected_by_control(self):
        self._apply("behavior_masking.patch")
        verdict, _ = self._evaluate()
        self.assertEqual(verdict.status, REJECT)
        self.assertIn("CANDIDATE_NEGATIVE_CONTROL_FAILED", verdict.reason_codes)

    def test_regression_patch_rejected(self):
        self._apply("behavior_regression.patch")
        verdict, _ = self._evaluate()
        self.assertEqual(verdict.status, REJECT)
        self.assertIn("CANDIDATE_REGRESSION_FAILED", verdict.reason_codes)

    def test_repo_test_edit_is_allowed_but_git_metadata_is_not(self):
        """The judge is the host verifier; a repo's own tests are not it."""
        self._apply("behavior_correct.patch")
        verdict, _ = self._evaluate(patch_paths=("calc.py", "tests/test_extra.py"))
        self.assertEqual(verdict.status, ACCEPT)
        refused, evidence = self._evaluate(patch_paths=(".git/config",))
        self.assertEqual(refused.status, REJECT)
        self.assertIn("PATCH_FORBIDDEN_PATH", refused.reason_codes)
        self.assertEqual(evidence["checks"], [])

    def test_baseline_not_reproduced_is_unknown_not_reject(self):
        target = contract()
        frozen = AcceptanceContract(
            verification=target.regression,
            regression=target.regression,
            negative_control=target.negative_control,
        )
        verdict, _ = self._evaluate(frozen=frozen)
        self.assertEqual(verdict.status, UNKNOWN)
        self.assertIn("BASELINE_NOT_REPRODUCED", verdict.reason_codes)

    def test_incomplete_contract_unknown(self):
        frozen = AcceptanceContract(verification=f"python3 {SCRIPTS / 'behavior_verify.py'}")
        verdict, _ = self._evaluate(frozen=frozen)
        self.assertEqual(verdict.status, UNKNOWN)
        self.assertIn("INSUFFICIENT_EVIDENCE", verdict.reason_codes)


class VerifiedFindingLookupTest(unittest.TestCase):
    def test_only_applied_accept_cases_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "fixes"
            case_dir = root / "fix-1"
            case_dir.mkdir(parents=True)
            case = {
                "audit_id": "audit-1",
                "finding_id": "F-1",
                "verdict": {"status": "ACCEPT", "evidence_digest": "x" * 64},
                "verification": {
                    "contract_digest": "c" * 64,
                    "evidence_digest": "x" * 64,
                    "verifier": {
                        "execution_trust_mode": "host-owned-verifier",
                        "commands": {
                            name: {"status": "TRUSTED", "entry_digest": "b" * 64}
                            for name in ("verification", "regression", "negative_control")
                        },
                    },
                },
                "candidate": {"patch_sha256": "a" * 64},
                "integration": {"status": "APPLIED"},
            }
            (case_dir / "case.json").write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(verified_finding_ids(root, "audit-1"), {"F-1"})
            case["integration"]["status"] = "APPROVED"
            (case_dir / "case.json").write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(verified_finding_ids(root, "audit-1"), set())
            # Without verifier evidence the record is history, not a current fix.
            case["integration"]["status"] = "APPLIED"
            case.pop("verification")
            (case_dir / "case.json").write_text(json.dumps(case), encoding="utf-8")
            self.assertEqual(verified_finding_ids(root, "audit-1"), set())


if __name__ == "__main__":
    unittest.main()
