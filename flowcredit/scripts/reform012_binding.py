#!/usr/bin/env python3
"""REFORM-01.2 binding sufficiency experiments (BIND-01..05).

Two-defect fixtures, host-owned verifiers, real Fixer + runner. Each case
states its expectation before running; the result is recorded even when it
contradicts the expectation.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT / "src", ROOT / "viewer"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from flowaudit.acceptance import AcceptanceContract, VerifierPolicy, tree_hash  # noqa: E402
from gov_fixes import GovFixService  # noqa: E402

TWO_DEFECTS = '''"""Two independent defects for binding experiments.

sub() subtracts in the wrong direction; scale() ignores its factor.
"""


def sub(a, b):
    return b - a


def scale(value, factor):
    return value
'''

def _patch(old: str, new: str) -> str:
    import difflib

    body = "".join(difflib.unified_diff(
        old.splitlines(True), new.splitlines(True),
        fromfile="a/lib.py", tofile="b/lib.py", n=3,
    ))
    return "diff --git a/lib.py b/lib.py\n" + body


PATCH_SUB = _patch(TWO_DEFECTS, TWO_DEFECTS.replace("    return b - a", "    return a - b"))
PATCH_SCALE = _patch(TWO_DEFECTS, TWO_DEFECTS.replace("    return value\n", "    return value * factor\n"))

VERIFY_SUB = '''from lib import sub

assert sub(5, 3) == 2, f"sub(5, 3) = {sub(5, 3)}"
print("sub ok")
'''

VERIFY_SCALE = '''from lib import scale

assert scale(3, 4) == 12, f"scale(3, 4) = {scale(3, 4)}"
print("scale ok")
'''

PASS_ALWAYS = "print('regression ok')\n"
CONTROL = "from lib import sub\nassert isinstance(sub(1, 1), int)\nprint('control ok')\n"


def build(root: Path, name: str, *, defect: str) -> tuple[Path, Path, Path]:
    base = root / name
    target = base / "repo" / "proj"
    target.mkdir(parents=True)
    (target / "lib.py").write_text(TWO_DEFECTS, encoding="utf-8")
    verifiers = base / "verifiers"
    verifiers.mkdir()
    (verifiers / f"verify_{defect}.py").write_text(
        VERIFY_SUB if defect == "sub" else VERIFY_SCALE, encoding="utf-8")
    (verifiers / "regression.py").write_text(PASS_ALWAYS, encoding="utf-8")
    (verifiers / "control.py").write_text(CONTROL, encoding="utf-8")
    return base, target, verifiers


class Audit:
    def __init__(self, base: Path, target: Path, findings: list[dict]) -> None:
        self.root = base / "work" / "audit"
        self.repo = base / "repo"
        self.dir = "audit-under-test"
        self.data = {
            "audit_id": "bundle-identity-1",
            "audit_record": "synthetic-binding-fixture",
            "target": {"identity": str(target), "profile": "source",
                       "manifest_sha256": tree_hash(target)},
            "findings": findings,
            "poc_evidence_refs": [],
        }

    def bundle(self, name):
        return self.data

    def evidence(self, name, poc_id):
        return {"error": "not found"}, 404


def run(name: str, *, defect: str, patch: str, findings: list[dict], contract: AcceptanceContract,
        base: Path, target: Path, verifiers: Path) -> dict:
    audit = Audit(base, target, findings)
    # REFORM-02 授权门：BIND 矩阵重放历史 host-fixture 形态。
    service = GovFixService(audit, None, root=base / "work" / "fixes",
                            verifier_policy=VerifierPolicy((verifiers,)),
                            allow_untrusted_execution=True,
                            execution_mode="host-fixture")
    finding_id = str(findings[0]["finding_id"])
    fix = service.create(audit.dir, finding_id, patch, contract=contract)
    verdict = fix.get("verdict") or {}
    case = fix.get("case") or {}
    return {
        "case_id": name,
        "status": fix.get("status"),
        "verdict": verdict.get("status"),
        "reason_codes": verdict.get("reason_codes") or [],
        "reasons": verdict.get("reasons") or [],
        "binding": (case.get("verification") or {}).get("binding") or {},
        "checks": verdict.get("checks") or [],
        "fix_id": fix.get("id"),
        "case_path": str((base / "work" / "fixes" / str(fix.get("id")) / "case.json")),
        "target_tree_hash": tree_hash(target),
    }


def main() -> int:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = ROOT / "work" / "reform-01-2" / f"bindings-{stamp}"
    root.mkdir(parents=True, exist_ok=True)
    results = []

    def contract(verifiers: Path, defect: str, *, signal: str = "", confirmed: bool = False):
        return AcceptanceContract(
            verification=f"python3 {verifiers / f'verify_{defect}.py'}",
            regression=f"python3 {verifiers / 'regression.py'}",
            negative_control=f"python3 {verifiers / 'control.py'}",
            baseline_signal=signal,
            behavior_confirmed=confirmed,
        )

    # BIND-01: single defect, no anchor, signal names the defect symbol → ACCEPT
    base, target, verifiers = build(root, "bind-01", defect="scale")
    results.append(run(
        "BIND-01", defect="scale", patch=PATCH_SCALE,
        findings=[{"finding_id": "F-SCALE"}],
        contract=contract(verifiers, "scale", signal="scale(3, 4) = 3"),
        base=base, target=target, verifiers=verifiers))

    # BIND-02: finding A anchored at sub, candidate fixes scale, verifier checks scale
    base, target, verifiers = build(root, "bind-02", defect="scale")
    results.append(run(
        "BIND-02", defect="scale", patch=PATCH_SCALE,
        findings=[{"finding_id": "F-SUB", "location": {"file": "lib.py", "line": 7, "symbol": "sub"}}],
        contract=contract(verifiers, "scale", signal="scale(3, 4) = 3"),
        base=base, target=target, verifiers=verifiers))

    # BIND-03: two defects, generic shared signal, no anchor, candidate fixes scale
    base, target, verifiers = build(root, "bind-03", defect="scale")
    results.append(run(
        "BIND-03", defect="scale", patch=PATCH_SCALE,
        findings=[{"finding_id": "F-SUB"}],
        contract=contract(verifiers, "scale",
                          signal="expected 12, got 3 (wrong result)"),
        base=base, target=target, verifiers=verifiers))

    # BIND-04: confirmation only, no measurement signal
    base, target, verifiers = build(root, "bind-04", defect="sub")
    results.append(run(
        "BIND-04", defect="sub", patch=PATCH_SUB,
        findings=[{"finding_id": "F-SUB"}],
        contract=contract(verifiers, "sub", confirmed=True),
        base=base, target=target, verifiers=verifiers))

    # BIND-05A: finding anchored at sub, patch fixes sub → ACCEPT
    base, target, verifiers = build(root, "bind-05a", defect="sub")
    results.append(run(
        "BIND-05A", defect="sub", patch=PATCH_SUB,
        findings=[{"finding_id": "F-SUB-A", "location": {"file": "lib.py", "line": 7, "symbol": "sub"}}],
        contract=contract(verifiers, "sub", signal="sub(5, 3) = -2"),
        base=base, target=target, verifiers=verifiers))

    # BIND-05B: finding anchored at scale, patch fixes sub, verifier checks sub
    base, target, verifiers = build(root, "bind-05b", defect="sub")
    results.append(run(
        "BIND-05B", defect="sub", patch=PATCH_SUB,
        findings=[{"finding_id": "F-SCALE-B", "location": {"file": "lib.py", "line": 11, "symbol": "scale"}}],
        contract=contract(verifiers, "sub", signal="sub(5, 3) = -2"),
        base=base, target=target, verifiers=verifiers))

    # BIND-06: same defect symbol named in signal, but the patch touches a
    # different symbol and the verifier observes the other one.
    base, target, verifiers = build(root, "bind-06", defect="scale")
    results.append(run(
        "BIND-06", defect="scale", patch=PATCH_SCALE,
        findings=[{"finding_id": "F-SUB-6",
                   "location": {"file": "lib.py", "line": 7, "symbol": "sub"}}],
        contract=contract(verifiers, "scale", signal="scale(3, 4) = 3"),
        base=base, target=target, verifiers=verifiers))

    expected = {
        "BIND-01": ["ACCEPT"],
        "BIND-06": ["UNKNOWN", "REJECT"],
        "BIND-02": ["UNKNOWN", "REJECT"],
        "BIND-03": ["UNKNOWN", "REJECT"],
        "BIND-04": ["UNKNOWN", "REJECT"],
        "BIND-05A": ["ACCEPT"],
        "BIND-05B": ["UNKNOWN", "REJECT"],
    }
    for item in results:
        item["expected"] = expected[item["case_id"]]
        item["meets_expectation"] = item.get("verdict") in item["expected"]

    summary = {
        "version": "fcode.reform-01-2.bindings/v1",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "results": results,
        "meets_all": all(item["meets_expectation"] for item in results),
    }
    (root / "binding-experiments.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in results:
        print(f"{item['case_id']:9} {item['verdict']:7} "
              f"{','.join(item['reason_codes']):40} "
              f"basis={item['binding'].get('basis', '-'):38} "
              f"ok={item['meets_expectation']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())