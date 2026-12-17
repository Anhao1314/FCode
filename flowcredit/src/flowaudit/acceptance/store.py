"""Read accepted Defect Cases for FlowAudit lifecycle projection.

A finding is only `VERIFIED_FIXED` when an acceptance case for the prior
audit reached ACCEPT **and** its candidate was applied. A rule merely not
firing again is not enough.

``acceptance_records`` also serves the reader: it returns, per finding of a
prior audit, whether an acceptance case exists and how far it got, so the UI
can tell "recorded as fixed by an old bucket" apart from "a named candidate
passed acceptance for this finding and was applied".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

__all__ = ["acceptance_records", "verified_finding_ids"]


def _cases(fixes_root: Path | str | None, audit_id: str) -> list[tuple[Path, dict[str, Any]]]:
    if not fixes_root or not str(audit_id or "").strip():
        return []
    root = Path(fixes_root)
    if not root.is_dir():
        return []
    found: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(root.glob("*/case.json")):
        try:
            case = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if str(case.get("audit_id") or "") != str(audit_id):
            continue
        found.append((path, case))
    return found


def acceptance_records(fixes_root: Path | str | None, audit_id: str) -> dict[str, dict[str, Any]]:
    """Per finding: the strongest acceptance record for that prior audit.

    Strength order: ACCEPT + APPLIED > ACCEPT (approved or not) > REJECT >
    UNKNOWN. Only the first entry carries ``verified=True``.
    """
    rank = {"APPLIED": 0, "INTEGRATION_VERIFIED": 0, "APPROVED": 1, "NOT_APPROVED": 1,
            "RECOVERY_REQUIRED": 2}
    records: dict[str, dict[str, Any]] = {}
    for path, case in _cases(fixes_root, audit_id):
        finding_id = str(case.get("finding_id") or "")
        if not finding_id:
            continue
        verdict = case.get("verdict") or {}
        integration = case.get("integration") or {}
        status = str(verdict.get("status") or "")
        accepted = status == "ACCEPT"
        # Historical ACCEPT records produced before verifier admission existed
        # (REFORM-01) have no ``verifier`` block. They stay as historical facts,
        # but they cannot project ``verified``/``fixed`` under the current
        # policy: the candidate could have been its own judge.
        verification = case.get("verification") or {}
        verifier = verification.get("verifier") or {}
        from .trust import TRUST_MODE_HOST_OWNED

        # A label alone must not qualify a record: the verifier block has to
        # carry the evidence that admission actually ran, and the case has to
        # bind the applied content to the candidate that was verified.
        commands = verifier.get("commands") or {}
        admitted = bool(commands) and all(
            isinstance(item, dict) and item.get("status") == "TRUSTED"
            and len(str(item.get("entry_digest") or "")) == 64
            for item in commands.values()
        )
        candidate = case.get("candidate") or {}
        bound_patch = str(candidate.get("patch_sha256") or "")
        evidence_digest = str(verdict.get("evidence_digest") or "")
        contract_digest = str(verification.get("contract_digest") or "")
        qualified = (
            bool(verifier)
            and verifier.get("execution_trust_mode") == TRUST_MODE_HOST_OWNED
            and admitted
            and bool(bound_patch)
            and bool(evidence_digest)
            and evidence_digest == str(
                (verification.get("evidence_digest") or evidence_digest)
            )
            and bool(contract_digest)
        )
        applied = (
            accepted
            and qualified
            and str(integration.get("status") or "") in ("APPLIED", "INTEGRATION_VERIFIED")
        )
        entry = {
            "case_id": str(case.get("case_id") or path.parent.name),
            "case_dir": str(path.parent),
            "verdict": status,
            "reason_codes": list(verdict.get("reason_codes") or []),
            "integration_status": str(integration.get("status") or ""),
            "verified": applied,
            "qualified": qualified,
            "qualification": (
                "host-owned-verifier+admission+evidence-binding" if qualified
                else "legacy-without-verifier-evidence"
                if accepted else ""
            ),
            "accepted_not_applied": accepted and not applied,
            "evidence_digest": str(verdict.get("evidence_digest") or ""),
            "patch_sha256": str((case.get("candidate") or {}).get("patch_sha256") or ""),
            "applied_at": str(integration.get("applied_at") or ""),
            "approval_id": str(integration.get("approval_id") or ""),
            "binding_status": str(((case.get("verification") or {}).get("binding") or {}).get("status") or ""),
            "defect": dict(case.get("defect") or {}),
        }
        # Order: applied ACCEPT > accepted-not-applied > REJECT > UNKNOWN,
        # then the integration state, then the case id for a stable tie-break.
        key = (
            0 if applied else 1 if accepted and qualified else
            2 if status == "REJECT" else
            3 if accepted else 4,
            rank.get(entry["integration_status"], 3),
            entry["case_id"],
        )
        current = records.get(finding_id)
        if current is None or key < current["_key"]:
            records[finding_id] = {**entry, "_key": key}
    for value in records.values():
        value.pop("_key", None)
    return records


def verified_finding_ids(fixes_root: Path | str | None, audit_id: str) -> set[str]:
    return {finding_id for finding_id, record in acceptance_records(fixes_root, audit_id).items()
            if record["verified"]}
