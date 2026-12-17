"""Defect Case, acceptance contract and three-value verdict.

The semantic distinction this module exists for:

* execution succeeded != defect fixed;
* a patch applied != the defect is gone;
* a rule no longer fired != the defect was verified fixed;
* a complete evidence chain != the conclusion is correct.

All fields are JSON-native integers/strings/bools; no float is allowed in a
hashed payload.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Any

from flowagent.core.hashing import canonical_json, digest

__all__ = [
    "ACCEPTANCE_VERSION",
    "ACCEPT",
    "REJECT",
    "UNKNOWN",
    "AcceptanceContract",
    "DefectCase",
    "CheckResult",
    "Verdict",
]

ACCEPTANCE_VERSION = "fcode.acceptance/v1"
ACCEPT = "ACCEPT"
REJECT = "REJECT"
UNKNOWN = "UNKNOWN"
_CASE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,80}$")
_STATUSES = {ACCEPT, REJECT, UNKNOWN}


def _nonempty(value: Any) -> str:
    return str(value or "").strip()


@dataclass(frozen=True)
class AcceptanceContract:
    verification: str
    regression: str = ""
    negative_control: str = ""
    baseline_expect: str = "fail"
    regression_expect: str = "pass"
    negative_control_expect: str = "pass"
    # A candidate may legitimately add or update the repository's own tests;
    # what it may never touch is the judge (host-owned verifier files) or the
    # git metadata the audit depends on. Judge files are additionally refused
    # by verifier admission, so this list stays deliberately short.
    forbidden_paths: tuple[str, ...] = (".git/",)
    timeout_seconds: int = 60
    max_output_chars: int = 8_000
    # Behaviour contract: what the maintainer expects to observe. The command
    # text alone does not say which defect is being verified.
    trigger: str = ""
    expected_behavior: str = ""
    baseline_signal: str = ""
    behavior_confirmed: bool = False

    def errors(self) -> list[str]:
        errors: list[str] = []
        for name, value in (
            ("verification", self.verification),
            ("regression", self.regression),
            ("negative_control", self.negative_control),
        ):
            if not _nonempty(value):
                errors.append(f"{name} command is required")
        if self.baseline_expect not in ("pass", "fail"):
            errors.append("baseline_expect must be pass or fail")
        for name, value in (
            ("regression_expect", self.regression_expect),
            ("negative_control_expect", self.negative_control_expect),
        ):
            if value not in ("pass", "fail"):
                errors.append(f"{name} must be pass or fail")
        if not 1 <= int(self.timeout_seconds) <= 600:
            errors.append("timeout_seconds must be 1..600")
        if not 256 <= int(self.max_output_chars) <= 64_000:
            errors.append("max_output_chars must be 256..64000")
        return errors

    def validate(self) -> None:
        errors = self.errors()
        if errors:
            raise ValueError("; ".join(errors))

    def has_behavior(self) -> bool:
        return bool(
            _nonempty(self.trigger) or _nonempty(self.expected_behavior)
            or _nonempty(self.baseline_signal) or self.behavior_confirmed
        )

    def to_dict(self) -> dict[str, Any]:
        data = {
            "version": ACCEPTANCE_VERSION,
            "verification": _nonempty(self.verification),
            "regression": _nonempty(self.regression),
            "negative_control": _nonempty(self.negative_control),
            "baseline_expect": self.baseline_expect,
            "regression_expect": self.regression_expect,
            "negative_control_expect": self.negative_control_expect,
            "forbidden_paths": list(self.forbidden_paths),
            "timeout_seconds": int(self.timeout_seconds),
            "max_output_chars": int(self.max_output_chars),
        }
        # Behaviour fields are only hashed when present, so a case frozen by
        # the v1 contract keeps its digest and stays verifiable.
        if self.has_behavior():
            data["behavior"] = {
                "trigger": _nonempty(self.trigger),
                "expected_behavior": _nonempty(self.expected_behavior),
                "baseline_signal": _nonempty(self.baseline_signal),
                "confirmed": bool(self.behavior_confirmed),
            }
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AcceptanceContract":
        behavior = data.get("behavior") or {}
        return cls(
            verification=_nonempty(data.get("verification")),
            regression=_nonempty(data.get("regression")),
            negative_control=_nonempty(data.get("negative_control")),
            baseline_expect=str(data.get("baseline_expect") or "fail"),
            regression_expect=str(data.get("regression_expect") or "pass"),
            negative_control_expect=str(data.get("negative_control_expect") or "pass"),
            forbidden_paths=tuple(str(item) for item in data.get("forbidden_paths") or ()),
            timeout_seconds=int(data.get("timeout_seconds") or 60),
            max_output_chars=int(data.get("max_output_chars") or 8_000),
            trigger=_nonempty(behavior.get("trigger")),
            expected_behavior=_nonempty(behavior.get("expected_behavior")),
            baseline_signal=_nonempty(behavior.get("baseline_signal")),
            behavior_confirmed=bool(behavior.get("confirmed")),
        )

    def digest(self) -> str:
        return digest(self.to_dict())

    def forbids(self, path: str) -> bool:
        value = str(path or "").replace("\\", "/")
        for pattern in self.forbidden_paths:
            raw = str(pattern or "").strip()
            if not raw:
                continue
            if raw.endswith("/"):
                if value == raw[:-1] or value.startswith(raw):
                    return True
            elif fnmatch.fnmatch(value, raw) or fnmatch.fnmatch(value, f"*/{raw}"):
                return True
        return False


@dataclass(frozen=True)
class CheckResult:
    name: str
    command: str
    expected: str
    exit_code: int | None
    passed: bool
    outcome: str
    duration_ms: int
    stdout_tail: str = ""
    stderr_tail: str = ""
    error: str = ""
    # Why the command ended the way it did: "assertion" (an observable
    # behavioural failure), "environment" (the check itself could not run:
    # missing dependency, import/syntax error, unknown command) or
    # "unclassified" (non-zero exit without a diagnosable signal).
    failure_class: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "command": self.command,
            "expected": self.expected,
            "exit_code": self.exit_code,
            "passed": bool(self.passed),
            "outcome": self.outcome,
            "failure_class": self.failure_class,
            "duration_ms": int(self.duration_ms),
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "error": self.error,
        }


@dataclass(frozen=True)
class Verdict:
    status: str
    reason_codes: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence_digest: str
    checks: tuple[CheckResult, ...] = ()
    limitations: tuple[str, ...] = ()
    # What the maintainer can do next; empty only for ACCEPT.
    next_steps: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason_codes": list(self.reason_codes),
            "reasons": list(self.reasons),
            "next_steps": list(self.next_steps),
            "evidence_digest": self.evidence_digest,
            "checks": [item.to_dict() for item in self.checks],
            "limitations": list(self.limitations),
        }


@dataclass(frozen=True)
class DefectCase:
    case_id: str
    audit_id: str
    finding_id: str
    target_identity: str
    baseline_tree_hash: str
    environment: dict[str, str]
    defect: dict[str, Any]
    contract: AcceptanceContract
    candidate: dict[str, Any]
    verification: dict[str, Any]
    verdict: Verdict
    integration: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not _CASE_ID.match(self.case_id):
            raise ValueError("case_id must be a lowercase generated id")
        if not self.audit_id or not self.finding_id:
            raise ValueError("audit_id and finding_id are required")
        if not self.baseline_tree_hash:
            raise ValueError("baseline_tree_hash is required")
        if self.verdict.status not in _STATUSES:
            raise ValueError("verdict status must be ACCEPT, REJECT or UNKNOWN")
        # An incomplete contract is itself evidence insufficiency: persist it
        # as UNKNOWN rather than pretending the case is evaluable.
        if self.verdict.status != UNKNOWN:
            self.contract.validate()
        if self.contract.digest() != self.verification.get("contract_digest"):
            raise ValueError("verification contract digest does not match the frozen contract")
        if self.verdict.evidence_digest != self.verification.get("evidence_digest"):
            raise ValueError("verdict evidence digest does not match verification")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "fcode.defect-case/v1",
            "case_id": self.case_id,
            "audit_id": self.audit_id,
            "finding_id": self.finding_id,
            "target": {
                "identity": self.target_identity,
                "baseline_tree_hash": self.baseline_tree_hash,
                "environment": dict(self.environment),
            },
            "defect": dict(self.defect),
            "acceptance_contract": self.contract.to_dict(),
            "candidate": dict(self.candidate),
            "verification": dict(self.verification),
            "verdict": self.verdict.to_dict(),
            "integration": dict(self.integration),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DefectCase":
        target = data.get("target") or {}
        verdict_data = data.get("verdict") or {}
        checks = tuple(
            CheckResult(
                name=str(item.get("name") or ""),
                command=str(item.get("command") or ""),
                expected=str(item.get("expected") or ""),
                exit_code=item.get("exit_code"),
                passed=bool(item.get("passed")),
                outcome=str(item.get("outcome") or ""),
                duration_ms=int(item.get("duration_ms") or 0),
                stdout_tail=str(item.get("stdout_tail") or ""),
                stderr_tail=str(item.get("stderr_tail") or ""),
                error=str(item.get("error") or ""),
                failure_class=str(item.get("failure_class") or ""),
            )
            for item in verdict_data.get("checks") or []
        )
        verdict = Verdict(
            status=str(verdict_data.get("status") or UNKNOWN),
            reason_codes=tuple(str(x) for x in verdict_data.get("reason_codes") or ()),
            reasons=tuple(str(x) for x in verdict_data.get("reasons") or ()),
            next_steps=tuple(str(x) for x in verdict_data.get("next_steps") or ()),
            evidence_digest=str(verdict_data.get("evidence_digest") or ""),
            checks=checks,
            limitations=tuple(str(x) for x in verdict_data.get("limitations") or ()),
        )
        return cls(
            case_id=str(data.get("case_id") or ""),
            audit_id=str(data.get("audit_id") or ""),
            finding_id=str(data.get("finding_id") or ""),
            target_identity=str(target.get("identity") or ""),
            baseline_tree_hash=str(target.get("baseline_tree_hash") or ""),
            environment=dict(target.get("environment") or {}),
            defect=dict(data.get("defect") or {}),
            contract=AcceptanceContract.from_dict(data.get("acceptance_contract") or {}),
            candidate=dict(data.get("candidate") or {}),
            verification=dict(data.get("verification") or {}),
            verdict=verdict,
            integration=dict(data.get("integration") or {}),
        )
