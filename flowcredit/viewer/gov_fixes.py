"""Acceptance-first Fixer write path.

Flow:

    patch -> isolated baseline copy -> isolated candidate copy
          -> independent acceptance (baseline, candidate, regression, control)
          -> ACCEPT / REJECT / UNKNOWN
          -> approval bound to every content hash
          -> journaled apply -> receipt

The original target is never touched before approval. A patch that merely
applies is not approvable; only a candidate that independently reproduces the
defect on the baseline and satisfies the frozen contract reaches ``verified``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from flowaudit.acceptance import (
    ACCEPT,
    IsolationPolicy,
    VerifierPolicy,
    REJECT,
    UNKNOWN,
    AcceptanceContract,
    DefectCase,
    environment_fingerprint,
    evaluate_acceptance,
    safe_copy_target,
    tree_hash,
)

__all__ = ["GovFixService", "parse_patch_paths", "MAX_PATCH_BYTES"]

MAX_PATCH_BYTES = 200_000
MAX_WORKTREE_FILES = 5_000
MAX_WORKTREE_BYTES = 100 * 1024 * 1024
_GENERATED = re.compile(r"^[a-z0-9][a-z0-9.-]{1,63}$")

_STATUS_FOR_VERDICT = {ACCEPT: "verified", REJECT: "rejected", UNKNOWN: "unknown"}
#: Default host-owned verifier root for this checkout. Operators may add more
#: with FCODE_ACCEPTANCE_VERIFIER_ROOTS; request bodies cannot change it.
VERIFIER_HOME = Path(__file__).resolve().parents[1] / "fixtures" / "acceptance" / "scripts"


def _within(child: Path, root: Path) -> bool:
    return child == root or root in child.parents


def _norm_patch_path(raw: str) -> str:
    value = str(raw or "").strip()
    if value.startswith(("a/", "b/")):
        value = value[2:]
    if not value or value == "/dev/null":
        return ""
    path = Path(value)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise ValueError(f"patch path escapes the target: {value!r}")
    if path.parts and path.parts[0] == ".git":
        raise ValueError("patch may not touch .git")
    return path.as_posix()


def parse_patch_paths(patch: str) -> list[str]:
    """Return the unique paths a unified diff touches; fail on unsafe paths."""
    paths: list[str] = []
    for line in str(patch or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                for raw in (parts[2], parts[3]):
                    value = _norm_patch_path(raw)
                    if value and value not in paths:
                        paths.append(value)
        elif line.startswith("--- ") or line.startswith("+++ "):
            value = _norm_patch_path(line[4:].split("\t", 1)[0])
            if value and value not in paths:
                paths.append(value)
    return paths


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _evidence_digest(evidence: dict[str, Any]) -> str:
    from flowagent.core.hashing import digest

    return digest({key: value for key, value in evidence.items()
                   if key != "evidence_digest"})


class GovFixService:
    def __init__(
        self,
        audit: Any,
        reaudit: Callable[[str], dict] | None,
        root: Path | str | None = None,
        *,
        delegate: Callable[[str, str, str, str], Any] | None = None,
        work_lookup: Callable[[str], dict] | None = None,
        fault_hook: Callable[[str], None] | None = None,
        verifier_policy: VerifierPolicy | None = None,
        allow_untrusted_execution: bool = False,
        execution_mode: str = "host-fixture",
        isolation_policy: IsolationPolicy | None = None,
    ) -> None:
        self.audit = audit
        self.reaudit = reaudit
        self.delegate = delegate
        self.work_lookup = work_lookup
        self.fault_hook = fault_hook
        # Trust configuration is host/home-scoped, not per request: a patch or
        # a UI field can never widen which scripts may act as the judge.
        self.verifier_policy = verifier_policy or VerifierPolicy.from_env(
            default_root=VERIFIER_HOME,
        )
        # There is no sandbox. A deployment that wants to accept candidates from
        # an untrusted source must say so explicitly; the default refuses.
        self.allow_untrusted_execution = bool(allow_untrusted_execution)
        # ``host-fixture`` is the legacy trusted mode; ``isolated`` runs every
        # check inside the OS sandbox. Evidence records which one produced it.
        if execution_mode not in ("host-fixture", "isolated"):
            raise ValueError(f"unknown execution mode {execution_mode!r}")
        self.execution_mode = execution_mode
        self.isolation_policy = isolation_policy or IsolationPolicy()
        base = getattr(audit, "root", None)
        self.root = Path(root or (Path(base).parent / "fixes")).resolve() if base else None
        self._lock = threading.RLock()

    # ------------------------------------------------------------- authorization

    def _require_execution_authorization(self) -> None:
        """Fail closed before any candidate code may run.

        There is no sandbox in the trusted-fixture mode, so an operator must
        explicitly enable it. Without that flag nothing is copied, patched or
        executed — the refusal happens before the first filesystem side effect.
        """
        if not self.allow_untrusted_execution:
            raise ValueError(
                "EXECUTION_NOT_AUTHORIZED: acceptance executes candidate code; "
                "start the service with an explicit execution authorization "
                "(GovFixService(allow_untrusted_execution=True)) before submitting patches"
            )

    # ------------------------------------------------------------------ context

    def _context(self, audit_id: str, finding_id: str) -> tuple[dict, Path, dict, str]:
        if self.root is None:
            raise ValueError("fix storage is unavailable")
        bundle = self.audit.bundle(audit_id)
        if isinstance(bundle, tuple):
            raise ValueError("audit bundle not found")
        target = bundle.get("target") or {}
        identity = str(target.get("identity") or "").strip()
        if str(target.get("profile") or "") == "artifact":
            raise ValueError("fixes only support source repositories, not artifact bundles")
        finding = next((item for item in bundle.get("findings") or []
                        if str(item.get("finding_id") or "") == finding_id), None)
        if finding is None:
            raise ValueError("finding not found in this audit")
        repo = getattr(self.audit, "repo", None)
        if repo is None:
            raise ValueError("fixes require a repository")
        target_path = Path(identity).expanduser().resolve()
        if not _within(target_path, Path(repo).resolve()):
            raise ValueError("fix target escapes the repository")
        if not target_path.is_dir():
            raise ValueError("fix target is not a directory")
        # ``audit_id`` here is the audit directory key AuditService indexes by.
        # The bundle's own ``audit_id`` is a different identifier and must not
        # be used for evidence lookup (REFORM-01.1, P0-2).
        return bundle, target_path, finding, str(audit_id)

    # ------------------------------------------------------------------ create

    def create(
        self,
        audit_id: str,
        finding_id: str,
        patch: str,
        *,
        verification: str = "",
        regression: str = "",
        negative_control: str = "",
        contract: AcceptanceContract | dict[str, Any] | None = None,
        author: str = "operator",
        baseline_signal: str = "",
        trigger: str = "",
        expected_behavior: str = "",
        behavior_confirmed: bool = False,
    ) -> dict:
        self._require_execution_authorization()
        bundle, target_path, finding, audit_dir = self._context(audit_id, finding_id)
        fix_id = f"fix-{uuid.uuid4().hex[:12]}"
        fix_dir = self.root / fix_id
        fix_dir.mkdir(parents=True, exist_ok=False)
        try:
            frozen = self._contract(
                contract,
                verification=verification,
                regression=regression,
                negative_control=negative_control,
                baseline_signal=baseline_signal,
                trigger=trigger,
                expected_behavior=expected_behavior,
                behavior_confirmed=behavior_confirmed,
            )
            record = {
                "id": fix_id,
                "audit_id": str(bundle.get("audit_id") or audit_id),
                "audit_dir": audit_dir,
                "finding_id": finding_id,
                "target": str(target_path),
                "status": "evaluating",
                "created": _now(),
                "patch_sha256": "",
                "files": [],
                "patch_preview": "",
                "acceptance_contract": frozen.to_dict(),
                "contract_digest": frozen.digest(),
            }
            self._write(fix_dir, record)
            return self._evaluate_candidate(
                record, bundle, target_path, finding, patch, frozen, author=author,
            )
        except Exception:
            shutil.rmtree(fix_dir, ignore_errors=True)
            raise

    def delegate_fix(
        self,
        audit_id: str,
        finding_id: str,
        verification: str,
        model_key: str = "",
        *,
        regression: str = "",
        negative_control: str = "",
        contract: AcceptanceContract | dict[str, Any] | None = None,
        baseline_signal: str = "",
        trigger: str = "",
        expected_behavior: str = "",
        behavior_confirmed: bool = False,
    ) -> dict:
        """Ask the Work runtime to produce a patch in an isolated project copy."""
        if self.delegate is None:
            raise ValueError("Work fixer is unavailable")
        # The Work path runs a real agent against a copy; it needs the same
        # explicit authorization as an externally supplied patch.
        self._require_execution_authorization()
        bundle, target_path, finding, audit_dir = self._context(audit_id, finding_id)
        verification = str(verification or "").strip()
        if not verification:
            raise ValueError("fixer needs a verification command")
        objective = self._objective(bundle, target_path, finding, audit_dir)
        result = self.delegate(objective, str(target_path), verification,
                               str(model_key or ""))
        work_run_id = str(
            result.get("run_id") if isinstance(result, dict) else result or ""
        ).strip()
        if not work_run_id:
            raise ValueError("Work did not return a run id")
        fix_id = f"fix-{uuid.uuid4().hex[:12]}"
        fix_dir = self.root / fix_id
        fix_dir.mkdir(parents=True, exist_ok=False)
        frozen = self._contract(
            contract,
            verification=verification,
            regression=regression,
            negative_control=negative_control,
            baseline_signal=baseline_signal,
            trigger=trigger,
            expected_behavior=expected_behavior,
            behavior_confirmed=behavior_confirmed,
        )
        record = {
            "id": fix_id,
            "audit_id": str(bundle.get("audit_id") or audit_id),
            "audit_dir": audit_dir,
            "finding_id": finding_id,
            "target": str(target_path),
            "status": "delegated",
            "work_run_id": work_run_id,
            "verification": verification,
            "objective_preview": objective[:600],
            "created": _now(),
            "patch_sha256": "",
            "files": [],
            "patch_preview": "",
            "acceptance_contract": frozen.to_dict(),
            "contract_digest": frozen.digest(),
        }
        self._write(fix_dir, record)
        return record

    def _refresh(self, fix: dict) -> dict:
        """Pull a finished Work patch and run the same acceptance as external patches."""
        if fix.get("status") != "delegated" or self.work_lookup is None:
            return fix
        info = self.work_lookup(str(fix.get("work_run_id") or "")) or {}
        if not info.get("finished"):
            fix["work_status"] = str(info.get("status") or "running")
            self._write(self.root / fix["id"], fix)
            return fix
        patch = str(info.get("patch") or "")
        error = str(info.get("error") or "").strip()
        if error or not patch.strip():
            fix["status"] = "delegation_failed"
            fix["error"] = error or "Work run finished without a non-empty changes.patch"
            self._write(self.root / fix["id"], fix)
            return fix
        source = str(info.get("source") or "").strip()
        if source and Path(source).expanduser().resolve() != Path(fix["target"]).resolve():
            fix["status"] = "delegation_failed"
            fix["error"] = "Work run source does not match the fix target"
            self._write(self.root / fix["id"], fix)
            return fix
        bundle, target_path, finding = self._context(
            str(fix.get("audit_dir") or fix["audit_id"]), fix["finding_id"])[:3]
        contract = AcceptanceContract.from_dict(fix.get("acceptance_contract") or {})
        return self._evaluate_candidate(
            fix, bundle, target_path, finding, patch, contract, author="work-agent",
        )

    # -------------------------------------------------------------- acceptance

    def _contract(
        self,
        contract: AcceptanceContract | dict[str, Any] | None,
        *,
        verification: str,
        regression: str,
        negative_control: str,
        baseline_signal: str = "",
        trigger: str = "",
        expected_behavior: str = "",
        behavior_confirmed: bool = False,
    ) -> AcceptanceContract:
        if isinstance(contract, AcceptanceContract):
            return contract
        if isinstance(contract, dict):
            return AcceptanceContract.from_dict(contract)
        return AcceptanceContract(
            verification=str(verification or "").strip(),
            regression=str(regression or "").strip(),
            negative_control=str(negative_control or "").strip(),
            baseline_signal=str(baseline_signal or "").strip(),
            trigger=str(trigger or "").strip(),
            expected_behavior=str(expected_behavior or "").strip(),
            behavior_confirmed=bool(behavior_confirmed),
        )

    def _write_patch(self, fix_dir: Path, patch: str) -> tuple[str, list[str], str]:
        text = str(patch or "").replace("\r\n", "\n")
        if not text.strip():
            raise ValueError("patch is required")
        if len(text.encode("utf-8")) > MAX_PATCH_BYTES:
            raise ValueError(f"patch exceeds {MAX_PATCH_BYTES} bytes")
        if "GIT binary patch" in text:
            raise ValueError("binary patches are not accepted")
        paths = parse_patch_paths(text)
        if not paths:
            raise ValueError("patch does not touch any file")
        # Do not strip trailing context lines: a unified diff's final blank
        # context line is part of the hunk count. `.strip()` here corrupts it.
        patch_text = text + ("\n" if not text.endswith("\n") else "")
        patch_path = fix_dir / "changes.patch"
        patch_path.write_text(patch_text, encoding="utf-8")
        return _sha256_text(patch_text), paths, text.strip()

    def _evaluate_candidate(
        self,
        fix: dict,
        bundle: dict,
        target_path: Path,
        finding: dict,
        patch: str,
        contract: AcceptanceContract,
        *,
        author: str,
    ) -> dict:
        fix_dir = self.root / fix["id"]
        for name in ("baseline", "candidate"):
            shutil.rmtree(fix_dir / name, ignore_errors=True)
        try:
            patch_sha, paths, text = self._write_patch(fix_dir, patch)
        except ValueError as error:
            fix.update({
                "status": "rejected",
                "error": str(error),
                "verdict": {
                    "status": REJECT,
                    "reason_codes": ["PATCH_INVALID"],
                    "reasons": [str(error)],
                },
            })
            self._write(fix_dir, fix)
            return fix

        try:
            baseline = safe_copy_target(
                target_path, fix_dir / "baseline",
                max_files=MAX_WORKTREE_FILES, max_bytes=MAX_WORKTREE_BYTES,
            )
            candidate = safe_copy_target(
                baseline.root, fix_dir / "candidate",
                max_files=MAX_WORKTREE_FILES, max_bytes=MAX_WORKTREE_BYTES,
            )
        except (ValueError, OSError) as error:
            fix.update({
                "status": "unknown",
                "patch_sha256": patch_sha,
                "files": paths,
                "error": f"copy failed: {error}"[:300],
                "verdict": {
                    "status": UNKNOWN,
                    "reason_codes": ["COPY_UNSAFE"],
                    "reasons": [f"cannot establish an isolated baseline: {error}"],
                },
            })
            self._write(fix_dir, fix)
            return fix

        patch_path = fix_dir / "changes.patch"
        check = self._apply_target(candidate.root, patch_path, check=True)
        if check.returncode != 0:
            detail = (check.stderr or check.stdout or "").strip().splitlines()
            fix.update({
                "status": "rejected",
                "patch_sha256": patch_sha,
                "files": paths,
                "baseline_tree_hash": baseline.tree_hash,
                "error": f"patch does not apply: {(detail[-1] if detail else 'check failed')[:300]}",
                "verdict": {
                    "status": REJECT,
                    "reason_codes": ["PATCH_DOES_NOT_APPLY"],
                    "reasons": [f"patch does not apply: {(detail[-1] if detail else 'check failed')[:300]}"],
                },
            })
            self._write(fix_dir, fix)
            return fix
        applied = self._apply_target(candidate.root, patch_path, check=False)
        if applied.returncode != 0:
            detail = (applied.stderr or applied.stdout or "").strip().splitlines()
            fix.update({
                "status": "rejected",
                "patch_sha256": patch_sha,
                "files": paths,
                "baseline_tree_hash": baseline.tree_hash,
                "error": f"git apply failed: {(detail[-1] if detail else 'apply failed')[:300]}",
                "verdict": {
                    "status": REJECT,
                    "reason_codes": ["PATCH_APPLY_FAILED"],
                    "reasons": [f"git apply failed: {(detail[-1] if detail else 'apply failed')[:300]}"],
                },
            })
            self._write(fix_dir, fix)
            return fix

        candidate_tree_hash = tree_hash(candidate.root)
        limitations = list(baseline.limitations) + [
            item for item in candidate.limitations if item not in baseline.limitations
        ]
        # The runner must be able to say *which* defect the command observes.
        # Pass the registered finding plus its PoC records so behaviour binding
        # can anchor the failing frame to the finding instead of trusting the
        # finding id alone.
        poc_records: list[dict[str, Any]] = []
        evidence_errors: list[str] = []
        evidence_lookup = getattr(self.audit, "evidence", None)
        if callable(evidence_lookup):
            for ref in finding.get("poc_refs") or []:
                record = evidence_lookup(
                    str(fix.get("audit_dir") or bundle.get("audit_id") or fix["audit_id"]),
                    str(ref))
                if not isinstance(record, dict):
                    evidence_errors.append(f"{ref}: evidence unavailable")
                    continue
                # Evidence from another audit instance must not be bound to
                # this finding, even when the PoC id happens to match.
                record_audit = str(record.get("audit_id") or "")
                if record_audit and record_audit != str(bundle.get("audit_id") or ""):
                    evidence_errors.append(
                        f"{ref}: belongs to audit {record_audit}, not "
                        f"{bundle.get('audit_id')}"
                    )
                    continue
                poc_records.append(record)
        if evidence_errors:
            limitations = list(limitations) + [
                "POC_EVIDENCE_IDENTITY_MISMATCH: " + "; ".join(evidence_errors[:3])
            ]
        # Bundle findings carry no file/line; the PoC record does. Hand the
        # anchor down so binding can use structure instead of prose.
        anchored = dict(finding)
        if not anchored.get("location") and poc_records:
            first = poc_records[0]
            location = first.get("location")
            if isinstance(location, dict) and (location.get("file") or location.get("path")):
                anchored["location"] = location
        verdict, evidence = evaluate_acceptance(
            baseline.root,
            candidate.root,
            baseline_tree_hash=baseline.tree_hash,
            candidate_tree_hash=candidate_tree_hash,
            patch_sha256=patch_sha,
            contract=contract,
            patch_paths=paths,
            limitations=limitations,
            finding=anchored,
            poc_records=poc_records,
            verifier_policy=self.verifier_policy,
            execution_mode=self.execution_mode,
            isolation_policy=self.isolation_policy,
        )
        if evidence_errors:
            # Evidence that cannot be shown to belong to this audit cannot
            # support a verdict, however well the checks ran.
            from flowaudit.acceptance.model import Verdict

            verdict = Verdict(
                status=UNKNOWN,
                reason_codes=("POC_EVIDENCE_IDENTITY_MISMATCH",),
                reasons=(
                    "PoC 证据无法证明属于本次审计：" + "; ".join(evidence_errors[:3]),
                ),
                next_steps=(
                    "确认 finding 的 poc_refs 指向本审计目录下的证据；"
                    "跨审计同名 PoC 不能复用",
                ),
                evidence_digest=verdict.evidence_digest,
                checks=verdict.checks,
                limitations=tuple(limitations),
            )
        evidence = {
            **evidence,
            "contract_digest": contract.digest(),
        }
        case = DefectCase(
            case_id=fix["id"],
            audit_id=str(bundle.get("audit_id") or fix["audit_id"]),
            finding_id=str(finding.get("finding_id") or fix["finding_id"]),
            target_identity=str(target_path),
            baseline_tree_hash=baseline.tree_hash,
            environment=environment_fingerprint(),
            defect={
                "category": str(finding.get("category") or ""),
                "root_cause_group": str(finding.get("root_cause_group") or ""),
                "severity": str(finding.get("severity") or ""),
                "expected_behavior": contract.verification,
                "observed_behavior": "baseline verification command did not pass",
                "reproduction_reference": list(finding.get("poc_refs") or []),
            },
            contract=contract,
            candidate={
                "author": author,
                "patch_sha256": patch_sha,
                "candidate_tree_hash": candidate_tree_hash,
                "files": paths,
            },
            verification={
                **evidence,
                "contract": contract.to_dict(),
                "evidence_digest": verdict.evidence_digest,
            },
            verdict=verdict,
            integration={"status": "NOT_APPROVED"},
        )
        case.validate()
        self._write_json(fix_dir / "case.json", case.to_dict())
        self._write_json(fix_dir / "acceptance.json", {
            "version": "fcode.acceptance-evidence/v1",
            "evidence": evidence,
            "verdict": verdict.to_dict(),
        })
        fix.update({
            "status": _STATUS_FOR_VERDICT[verdict.status],
            "patch_sha256": patch_sha,
            "files": paths,
            "patch_preview": text[:4000],
            "baseline_tree_hash": baseline.tree_hash,
            "candidate_tree_hash": candidate_tree_hash,
            "contract_digest": contract.digest(),
            "evidence_digest": verdict.evidence_digest,
            "case_id": fix["id"],
            "verdict": verdict.to_dict(),
            "limitations": list(verdict.limitations),
            "environment": environment_fingerprint(),
        })
        self._write(fix_dir, fix)
        return fix

    # ------------------------------------------------------------------ decisions

    def approve(self, fix_id: str) -> dict:
        with self._lock:
            fix = self.get(fix_id)
            if fix is None:
                raise ValueError("fix not found")
            if fix.get("status") != "verified":
                raise ValueError("fix is not an accepted candidate")
            fix_dir = self.root / fix_id
            case_path = fix_dir / "case.json"
            if not case_path.is_file():
                raise ValueError("defect case evidence is missing")
            case = DefectCase.from_dict(json.loads(case_path.read_text(encoding="utf-8")))
            case.validate()
            if case.verdict.status != ACCEPT:
                raise ValueError("candidate verdict is not ACCEPT")
            verification = case.verification or {}
            verifier = verification.get("verifier") or {}
            if not verifier or verifier.get("execution_trust_mode") != "host-owned-verifier":
                raise ValueError(
                    "accepted under a policy without host-owned verifier evidence; "
                    "re-evaluate the candidate before applying"
                )
            patch_path = fix_dir / "changes.patch"
            if not patch_path.is_file():
                raise ValueError("accepted patch is missing")
            patch_sha = _sha256_text(patch_path.read_text(encoding="utf-8"))
            if patch_sha != fix.get("patch_sha256"):
                raise ValueError("patch changed after acceptance")
            if case.contract.digest() != fix.get("contract_digest"):
                raise ValueError("acceptance contract changed after verification")
            acceptance_path = fix_dir / "acceptance.json"
            if not acceptance_path.is_file():
                raise ValueError("acceptance evidence is missing")
            acceptance = json.loads(acceptance_path.read_text(encoding="utf-8"))
            evidence = acceptance.get("evidence") or {}
            if _evidence_digest(evidence) != acceptance.get("verdict", {}).get("evidence_digest"):
                raise ValueError("acceptance evidence changed after verification")
            if _evidence_digest(evidence) != fix.get("evidence_digest"):
                raise ValueError("acceptance evidence digest does not match the fix record")
            target = Path(str(fix.get("target") or "")).expanduser().resolve()
            repo = getattr(self.audit, "repo", None)
            if repo is None or not _within(target, Path(repo).resolve()) or not target.is_dir():
                raise ValueError("fix target is no longer available")
            current_baseline = tree_hash(target)
            if current_baseline != fix.get("baseline_tree_hash"):
                raise ValueError("baseline changed after acceptance")
            candidate_root = fix_dir / "candidate"
            if not candidate_root.is_dir() or tree_hash(candidate_root) != fix.get("candidate_tree_hash"):
                raise ValueError("accepted candidate content is missing or changed")

            approval = {
                "approval_id": f"approval-{uuid.uuid4().hex[:12]}",
                "approved_at": _now(),
                "case_id": fix.get("case_id"),
                "patch_sha256": patch_sha,
                "baseline_tree_hash": fix.get("baseline_tree_hash"),
                "candidate_tree_hash": fix.get("candidate_tree_hash"),
                "contract_digest": fix.get("contract_digest"),
                "evidence_digest": fix.get("evidence_digest"),
            }
            self._write_json(fix_dir / "approval.json", approval)
            fix["status"] = "approved"
            fix["approval_id"] = approval["approval_id"]
            fix["approved_at"] = approval["approved_at"]
            self._update_case_integration(fix_id, "APPROVED", {
                "approval_id": approval["approval_id"],
                "approved_at": approval["approved_at"],
            })
            self._write(fix_dir, fix)
            try:
                return self._apply_approved(fix, target, patch_path, approval)
            except Exception as error:
                # A pre-apply refusal (patch/baseline changed at the last
                # moment) leaves an approval with no safe application. Keep
                # the case visible and require operator reconciliation.
                if fix.get("status") == "approved":
                    fix["status"] = "recovery_required"
                    fix["error"] = f"{type(error).__name__}: {error}"[:300]
                    self._update_case_integration(
                        fix_id, "RECOVERY_REQUIRED", {"error": fix["error"]})
                    self._write(fix_dir, fix)
                raise

    def _apply_approved(self, fix: dict, target: Path, patch_path: Path,
                        approval: dict) -> dict:
        fix_dir = self.root / fix["id"]
        # Re-check the exact bytes at the last possible moment. An approval
        # is a commitment to this baseline and this patch, not a reusable
        # permission for whatever is on disk now.
        if _sha256_text(patch_path.read_text(encoding="utf-8")) != approval["patch_sha256"]:
            raise ValueError("patch changed between approval and apply")
        if tree_hash(target) != approval["baseline_tree_hash"]:
            raise ValueError("baseline changed between approval and apply")
        journal = {
            "state": "applying",
            "started_at": _now(),
            "approval_id": approval["approval_id"],
            "patch_sha256": approval["patch_sha256"],
            "baseline_tree_hash": approval["baseline_tree_hash"],
            "candidate_tree_hash": approval["candidate_tree_hash"],
        }
        self._write_json(fix_dir / "apply-journal.json", journal)
        fix["status"] = "applying"
        self._write(fix_dir, fix)
        if self.fault_hook:
            self.fault_hook("after_journal")
        check = self._apply_target(target, patch_path, check=True)
        if check.returncode != 0:
            detail = (check.stderr or check.stdout or "").strip().splitlines()
            fix["status"] = "recovery_required"
            fix["error"] = f"apply check failed after approval: {(detail[-1] if detail else 'check failed')[:300]}"
            self._update_case_integration(fix["id"], "RECOVERY_REQUIRED", {"error": fix["error"]})
            self._write(fix_dir, fix)
            raise RuntimeError(fix["error"])
        applied = self._apply_target(target, patch_path, check=False)
        if applied.returncode != 0:
            detail = (applied.stderr or applied.stdout or "").strip().splitlines()
            fix["status"] = "recovery_required"
            fix["error"] = f"git apply failed: {(detail[-1] if detail else 'apply failed')[:300]}"
            self._update_case_integration(fix["id"], "RECOVERY_REQUIRED", {"error": fix["error"]})
            self._write(fix_dir, fix)
            raise RuntimeError(fix["error"])
        if self.fault_hook:
            self.fault_hook("after_apply")
        return self._finalize_applied(fix, target, approval)

    def _finalize_applied(self, fix: dict, target: Path, approval: dict) -> dict:
        fix_dir = self.root / fix["id"]
        target_hash = tree_hash(target)
        if target_hash != fix.get("candidate_tree_hash"):
            fix["status"] = "recovery_required"
            fix["error"] = "target content does not match the accepted candidate tree"
            self._write(fix_dir, fix)
            raise RuntimeError(fix["error"])
        receipt = {
            "applied_at": _now(),
            "target": str(target),
            "patch_sha256": fix.get("patch_sha256"),
            "baseline_tree_hash": fix.get("baseline_tree_hash"),
            "candidate_tree_hash": fix.get("candidate_tree_hash"),
            "target_tree_hash": target_hash,
            "contract_digest": fix.get("contract_digest"),
            "evidence_digest": fix.get("evidence_digest"),
            "approval_id": approval.get("approval_id"),
            "files": fix.get("files") or [],
        }
        self._write_json(fix_dir / "apply.json", receipt)
        (fix_dir / "apply-journal.json").unlink(missing_ok=True)
        self._update_case_integration(fix["id"], "APPLIED", {
            "apply_receipt_digest": _evidence_digest(receipt),
            "applied_at": receipt["applied_at"],
            "approval_id": approval.get("approval_id", ""),
        })
        fix["status"] = "applied"
        fix["applied_at"] = receipt["applied_at"]
        fix["apply_receipt"] = receipt
        if self.reaudit is not None:
            try:
                run = self.reaudit(str(target)) or {}
                fix["reaudit_run_id"] = str(run.get("run_id") or "")
            except Exception as error:  # noqa: BLE001 — patch is applied; surface re-audit failure
                fix["reaudit_error"] = f"{type(error).__name__}: {error}"[:300]
        self._write(fix_dir, fix)
        return fix

    def _reconcile_applying(self, fix: dict) -> dict:
        fix_dir = self.root / fix["id"]
        target = Path(str(fix.get("target") or "")).expanduser().resolve()
        if not target.is_dir():
            fix["status"] = "recovery_required"
            fix["error"] = "target disappeared while apply state was unknown"
            self._write(fix_dir, fix)
            return fix
        current = tree_hash(target)
        if current == fix.get("candidate_tree_hash"):
            approval = self._read_json(fix_dir / "approval.json")
            return self._finalize_applied(fix, target, approval)
        if current == fix.get("baseline_tree_hash"):
            (fix_dir / "apply-journal.json").unlink(missing_ok=True)
            fix["status"] = "verified"
            fix["error"] = ""
            self._update_case_integration(fix["id"], "NOT_APPROVED", {})
            self._write(fix_dir, fix)
            return fix
        fix["status"] = "recovery_required"
        fix["error"] = "target matches neither baseline nor accepted candidate; operator reconciliation required"
        self._update_case_integration(fix["id"], "RECOVERY_REQUIRED", {"error": fix["error"]})
        self._write(fix_dir, fix)
        return fix

    def reject(self, fix_id: str) -> dict:
        with self._lock:
            fix = self.get(fix_id)
            if fix is None:
                raise ValueError("fix not found")
            if fix.get("status") not in ("verified", "unknown"):
                raise ValueError("fix is not awaiting an operator decision")
            fix["status"] = "rejected"
            # Case integration is a separate fact from the patch lifecycle;
            # keep them in sync so a rejected candidate never reads as pending.
            self._update_case_integration(fix_id, "REJECTED", {
                "rejected_at": _now(),
                "reason": str((fix.get("verdict") or {}).get("status") or ""),
            })
            self._write(self.root / fix_id, fix)
            return fix

    # ------------------------------------------------------------------ reads

    def index(self) -> list[dict]:
        """Listing cannot dispatch verification, reconcile approvals or modify files."""
        if self.root is None or not self.root.is_dir():
            return []
        rows = []
        for path in sorted(self.root.glob("*/fix.json"), key=lambda p: p.parent.lstat().st_mtime_ns, reverse=True)[:200]:
            if (not _GENERATED.fullmatch(path.parent.name) or path.parent.is_symlink()
                    or path.is_symlink() or not path.is_file()):
                continue
            try:
                with path.open("rb") as handle:
                    raw = handle.read(2_000_001)
                if len(raw) > 2_000_000:
                    continue
                record = json.loads(raw)
                if not isinstance(record, dict) or record.get("id") != path.parent.name:
                    continue
                rows.append({k: str(record.get(k) or "")[:192] for k in (
                    "id", "audit_dir", "finding_id", "work_run_id", "status", "created")})
            except (OSError, ValueError):
                continue
        rows.sort(key=lambda r: (r["created"], r["id"]), reverse=True)
        return rows[:200]

    def get(self, fix_id: str) -> dict | None:
        # Refresh can run independent verification. Serialize it with approval.
        with self._lock:
            return self._get_locked(fix_id)

    def peek(self, fix_id: str) -> dict | None:
        if self.root is None or not _GENERATED.fullmatch(str(fix_id or "")):
            return None
        path = self.root / fix_id / "fix.json"
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return None
        try:
            fix = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(fix, dict) or fix.get("id") != fix_id:
            return None
        return fix

    def _get_locked(self, fix_id: str) -> dict | None:
        fix = self.peek(fix_id)
        if fix is None:
            return None
        if fix.get("status") == "delegated":
            return self._refresh(fix)
        if fix.get("status") == "applying":
            return self._reconcile_applying(fix)
        if fix.get("status") == "approved":
            # Crash after the approval write but before the apply journal: the
            # approval is not reusable and no file changed. Return to verified
            # only if the target still matches the approved baseline.
            target = Path(str(fix.get("target") or "")).expanduser().resolve()
            if target.is_dir() and tree_hash(target) == fix.get("baseline_tree_hash"):
                fix["status"] = "verified"
                fix["error"] = "approval was not applied; operator may re-approve"
                self._update_case_integration(fix["id"], "NOT_APPROVED",
                                              {"error": fix["error"]})
                self._write(self.root / fix_id, fix)
            else:
                fix["status"] = "recovery_required"
                fix["error"] = "approval state is unknown and target no longer matches baseline"
                self._update_case_integration(fix["id"], "RECOVERY_REQUIRED",
                                              {"error": fix["error"]})
                self._write(self.root / fix_id, fix)
        return fix

    def case(self, fix_id: str) -> dict | None:
        if self.root is None or not _GENERATED.fullmatch(str(fix_id or "")):
            return None
        path = self.root / fix_id / "case.json"
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self, limit: int = 20) -> list[dict]:
        if self.root is None or not self.root.is_dir():
            return []
        rows: list[dict] = []
        for path in sorted(self.root.glob("*/fix.json"), reverse=True):
            fix = self.peek(path.parent.name)
            if fix is None:
                continue
            case = self.case(fix["id"])
            if case is not None:
                fix = {**fix, "case": case}
            rows.append(fix)
            if len(rows) >= max(1, min(int(limit), 50)):
                break
        return rows

    # ------------------------------------------------------------------ helpers

    def _objective(self, bundle: dict, target_path: Path, finding: dict,
                   audit_dir: str = "") -> str:
        severity = str(finding.get("severity") or "")
        head = (
            f"修复审计发现 {finding.get('finding_id')}（"
            f"{finding.get('category') or '?'} · "
            f"{finding.get('root_cause_group') or '?'} · {severity}）\n"
            f"审计目标：{target_path}\n"
            "你的工作区是审计目标的隔离副本；只改这个副本，不要修改原目录。"
        )
        tail = ("要求：定位并修复根因（不掩盖症状）；优先最小改动，保持现有行为，"
                "跑通验证命令后写清改了什么。")
        note = self._evidence_note(bundle, finding, audit_dir)
        budget = 600 - len(head) - len(tail) - 2 - len("证据摘要：")
        evidence = f"证据摘要：{note[:budget]}" if note and budget > 20 else ""
        return "\n".join(part for part in (head, evidence, tail) if part)[:600]

    def _evidence_note(self, bundle: dict, finding: dict,
                       audit_dir: str = "") -> str:
        """Evidence summary for the Work objective.

        ``AuditService.evidence`` indexes by audit *directory*, not by the
        bundle's audit_id; using the wrong one silently produced an empty note.
        """
        note = str(finding.get("root_cause_note") or "").strip()
        if not note:
            refs = finding.get("poc_refs") or []
            lookup = getattr(self.audit, "evidence", None)
            if refs and callable(lookup):
                record = lookup(
                    str(audit_dir or bundle.get("audit_id") or ""),
                    str(refs[0]))
                if isinstance(record, dict):
                    note = str(record.get("notes") or record.get("expectation") or "")
        return " ".join(note.split())[:600]

    def _update_case_integration(self, fix_id: str, status: str,
                                 fields: dict[str, Any]) -> None:
        path = self.root / fix_id / "case.json"
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        case["integration"] = {"status": status, **dict(fields)}
        self._write_json(path, case)

    def _write(self, fix_dir: Path, record: dict) -> None:
        self._write_json(fix_dir / "fix.json", record)

    @staticmethod
    def _write_json(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _apply_target(cwd: Path, patch_path: Path, *,
                      check: bool) -> subprocess.CompletedProcess[str]:
        """Apply to the real target, handling a project nested in a git root."""
        cwd = Path(cwd)
        extra: list[str] = []
        probe = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(cwd), capture_output=True, text=True, timeout=30,
        )
        apply_cwd = cwd
        if probe.returncode == 0 and (probe.stdout or "").strip():
            top = Path(probe.stdout.strip()).resolve()
            if top != cwd.resolve():
                rel = os.path.relpath(cwd.resolve(), top)
                apply_cwd = top
                extra = [f"--directory={rel}"]
        command = ["git", "apply", "--whitespace=nowarn", *extra]
        if check:
            command.append("--check")
        command.append(str(patch_path))
        return subprocess.run(
            command, cwd=str(apply_cwd), capture_output=True, text=True, timeout=120,
        )
