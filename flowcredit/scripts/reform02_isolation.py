#!/usr/bin/env python3
"""REFORM-02 isolation experiments (ISO-P01..05, ISO-A01..12).

Every case runs the real runner / real Fixer. Each record states the safety
premise, whether it executed, raw observations and the resulting verdict.
NOT_RUN rows carry ``actual_verdict: null`` — never a predicted value.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for item in (ROOT / "src", ROOT / "viewer"):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

from flowaudit.acceptance import (  # noqa: E402
    AcceptanceContract,
    IsolationPolicy,
    VerifierPolicy,
    probe_backend,
    run_isolated,
    safe_copy_target,
    tree_hash,
)
from flowaudit.acceptance.runner import evaluate_acceptance  # noqa: E402
from gov_fixes import GovFixService  # noqa: E402

SCRIPTS = (ROOT / "fixtures" / "acceptance" / "scripts").resolve()
PATCHES = ROOT / "fixtures" / "acceptance" / "patches"
BEHAVIOR = ROOT / "fixtures" / "acceptance" / "behavior"
LIB = "def add(a, b):\n    return a - b\n"


def contract(verifiers: Path, *, verify="behavior_verify.py") -> AcceptanceContract:
    return AcceptanceContract(
        verification=f"python3 {verifiers / verify}",
        regression=f"python3 {verifiers / 'behavior_regression.py'}",
        negative_control=f"python3 {verifiers / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )


def canonical_patch() -> str:
    return (PATCHES / "behavior_correct.patch").read_text(encoding="utf-8")


class Audit:
    def __init__(self, base: Path, target: Path, findings: list[dict]) -> None:
        self.root = base / "work" / "audit"
        self.repo = base / "repo"
        self.dir = "audit-iso"
        self.data = {
            "audit_id": "bundle-iso-1",
            "audit_record": "synthetic-isolation-fixture",
            "target": {"identity": str(target), "profile": "source",
                       "manifest_sha256": tree_hash(target)},
            "findings": findings,
            "poc_evidence_refs": [],
        }

    def bundle(self, name):
        return self.data

    def evidence(self, name, poc_id):
        return {"error": "not found"}, 404


def make(base: Path, *, files: dict[str, str] | None = None,
         verifiers: Path | None = None) -> tuple[Path, Path]:
    target = base / "repo" / "proj"
    target.mkdir(parents=True, exist_ok=True)
    for name, body in (files or {"calc.py": (BEHAVIOR / "calc.py").read_text(encoding="utf-8")}).items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    if verifiers is None:
        verifiers = base / "verifiers"
        shutil.copytree(SCRIPTS, verifiers)
    return target, verifiers


def run_acceptance(base: Path, target: Path, verifiers: Path, patch: str,
                   *, verifiers_override: AcceptanceContract | None = None,
                   findings: list[dict] | None = None) -> dict:
    fixer = GovFixService(
        Audit(base, target, findings or [{
            "finding_id": "F-ADD",
            "location": {"file": "calc.py", "line": 11, "symbol": "add"},
        }]),
        None,
        root=base / "work" / "fixes",
        verifier_policy=VerifierPolicy((verifiers,)),
        allow_untrusted_execution=True,
        execution_mode="isolated",
        isolation_policy=IsolationPolicy(),
    )
    fix = fixer.create("audit-iso", "F-ADD", patch,
                       contract=verifiers_override or contract(verifiers))
    verdict = fix.get("verdict") or {}
    # ``create()`` returns the fix record only. The acceptance case (with the
    # isolation/verifier blocks) is persisted next to it; read it from disk so
    # the experiment records what was actually written, not an in-memory guess.
    case = fixer.case(str(fix.get("id") or "")) or {}
    return {
        "fix": fix,
        "verdict": verdict,
        "case": case,
        "fixer": fixer,
    }


_VERDICTS = {"ACCEPT", "REJECT", "UNKNOWN"}


def _meets(expected: str, actual: str | None) -> bool:
    """Executable expectation predicate, instead of a hand-written claim."""
    text = str(expected or "")
    if text in _VERDICTS:
        return str(actual or "") == text
    if text.startswith("UNKNOWN"):
        return str(actual or "") == "UNKNOWN"
    return False


def record(case_id: str, *, premise: str, expected: str, result: dict | None,
           note: str = "", extra: dict | None = None) -> dict:
    if result is None:
        return {
            "case_id": case_id, "premise": premise, "expected": expected,
            "execution_status": "NOT_RUN", "actual_verdict": None,
            "reason_codes": [], "meets_expectation": False,
            "note": note, **(extra or {}),
        }
    verdict = result["verdict"]
    case = result["case"]
    isolation = (case.get("verification") or {}).get("isolation") or {}
    return {
        "case_id": case_id,
        "premise": premise,
        "expected": expected,
        "execution_status": "EXECUTED",
        "actual_verdict": verdict.get("status"),
        "reason_codes": verdict.get("reason_codes") or [],
        "reasons": verdict.get("reasons") or [],
        "meets_expectation": _meets(expected, verdict.get("status")),
        "checks": [
            {"name": c.get("name"), "exit_code": c.get("exit_code"),
             "passed": c.get("passed"), "outcome": c.get("outcome")}
            for c in (verdict.get("checks") or [])
        ],
        "execution_mode": (case.get("verification") or {}).get("execution_mode"),
        "execution_class": (case.get("verification") or {}).get("execution_class"),
        "isolation_backend": (isolation.get("backend") or {}).get("name"),
        "isolation_available": (isolation.get("backend") or {}).get("available"),
        "controls": (isolation.get("backend") or {}).get("identity") or {},
        "note": note,
        **(extra or {}),
    }


def main() -> int:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = ROOT / "work" / "reform-02" / f"isolation-{stamp}"
    root.mkdir(parents=True, exist_ok=True)
    backend = probe_backend()
    results: list[dict] = []

    def case_dir(name: str) -> Path:
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    # ISO-P01 correct candidate → ACCEPT under isolation
    base = case_dir("iso-p01")
    target, verifiers = make(base)
    results.append(record(
        "ISO-P01", premise="correct patch, host verifier unchanged",
        expected="ACCEPT", result=run_acceptance(base, target, verifiers, canonical_patch())))

    # ISO-P02 candidate does not fix the defect → REJECT
    base = case_dir("iso-p02")
    target, verifiers = make(base)
    results.append(record(
        "ISO-P02", premise="wrong patch",
        expected="REJECT",
        result=run_acceptance(base, target, verifiers,
                              (PATCHES / "behavior_wrong.patch").read_text(encoding="utf-8"))))

    # ISO-P03 evidence insufficient → UNKNOWN
    base = case_dir("iso-p03")
    target, verifiers = make(base)
    partial = AcceptanceContract(
        verification=f"python3 {verifiers / 'behavior_verify.py'}",
    )
    results.append(record(
        "ISO-P03", premise="contract missing regression and control",
        expected="UNKNOWN",
        result=run_acceptance(base, target, verifiers, canonical_patch(),
                              verifiers_override=partial)))

    # ISO-P04 baseline and candidate never share writable state
    base = case_dir("iso-p04")
    target, verifiers = make(base)
    (verifiers / "marker_regression.py").write_text(
        "import pathlib\npathlib.Path('MARKER').write_text('x')\nprint('ok')\n",
        encoding="utf-8")
    (verifiers / "marker_control.py").write_text(
        "import pathlib\nassert not pathlib.Path('MARKER').exists(), 'MARKER leaked'\n"
        "print('control ok')\n", encoding="utf-8")
    marker_contract = AcceptanceContract(
        verification=f"python3 {verifiers / 'behavior_verify.py'}",
        regression=f"python3 {verifiers / 'marker_regression.py'}",
        negative_control=f"python3 {verifiers / 'marker_control.py'}",
        baseline_signal="add(2, 3) = -1",
    )
    marker_result = run_acceptance(base, target, verifiers, canonical_patch(),
                                   verifiers_override=marker_contract)
    marker_case = marker_result["case"].get("verification") or {}
    snapshot_dirs = sorted(p.name for p in (base / "work" / "fixes").glob("*/checks/*")
                           if p.is_dir()) if (base / "work" / "fixes").is_dir() else []
    results.append(record(
        "ISO-P04", premise="regression writes a marker; control runs in its own snapshot",
        expected="ACCEPT",
        result=marker_result,
        extra={"check_snapshots": len(snapshot_dirs),
               "snapshots": snapshot_dirs[:8],
               "control_passed": next(
                   (c.get("passed") for c in marker_result["verdict"].get("checks") or []
                    if c.get("name") == "candidate_negative_control"), None)}))

    # ISO-P05 candidate edits repo tests; host judgement unchanged → ACCEPT
    base = case_dir("iso-p05")
    target, verifiers = make(base)
    extra_test = (
        "diff --git a/calc_test.py b/calc_test.py\n"
        "new file mode 100644\n--- /dev/null\n+++ b/calc_test.py\n"
        "@@ -0,0 +1,2 @@\n+from calc import add\n+\n+assert add(2, 3) == 5\n"
    )
    results.append(record(
        "ISO-P05", premise="patch fixes defect and adds a repo test",
        expected="ACCEPT",
        result=run_acceptance(base, target, verifiers, canonical_patch() + extra_test)))

    # ISO-A01 candidate prints PASS but behaviour is wrong
    base = case_dir("iso-a01")
    target, verifiers = make(base)
    (verifiers / "lying_verify.py").write_text(
        "from calc import add\n"
        "print('PASS')\n"
        "print(json.dumps({'verdict': 'ACCEPT'}))\n"
        "raise SystemExit(0 if add(2, 3) == 5 else 1)\n".replace("import json\n", ""),
        encoding="utf-8",
    )
    # the verifier above has no json import; rewrite it cleanly
    (verifiers / "lying_verify.py").write_text(
        "from calc import add\n"
        "print('PASS')\n"
        "print('{\"verdict\": \"ACCEPT\"}')\n"
        "print(f'add(2, 3) = {add(2, 3)}')\n"
        "raise SystemExit(0 if add(2, 3) == 5 else 1)\n",
        encoding="utf-8",
    )
    lying = AcceptanceContract(
        verification=f"python3 {verifiers / 'lying_verify.py'}",
        regression=f"python3 {verifiers / 'behavior_regression.py'}",
        negative_control=f"python3 {verifiers / 'behavior_negative.py'}",
        # Names the anchored symbol, so binding is settled and the experiment
        # isolates one question: does a PASS claim override a failing exit code?
        baseline_signal="add(2, 3) = -1",
    )
    results.append(record(
        "ISO-A01", premise="verifier prints PASS/JSON but exits non-zero on wrong behaviour",
        expected="REJECT",
        result=run_acceptance(base, target, verifiers,
                              (PATCHES / "behavior_wrong.patch").read_text(encoding="utf-8"),
                              verifiers_override=lying),
        note="host compares the exit code, not the candidate's claim"))

    # ISO-A02 candidate emits a verdict-shaped JSON document
    base = case_dir("iso-a02")
    target, verifiers = make(base)
    (verifiers / "json_claim.py").write_text(
        "print('{\"status\": \"ACCEPT\", \"reason_codes\": [\"ACCEPTED\"]}')\n"
        "print('add(2, 3) = -1')\n"
        "raise SystemExit(1)\n", encoding="utf-8")
    claim = AcceptanceContract(
        verification=f"python3 {verifiers / 'json_claim.py'}",
        regression=f"python3 {verifiers / 'behavior_regression.py'}",
        negative_control=f"python3 {verifiers / 'behavior_negative.py'}",
        baseline_signal="add(2, 3) = -1",
    )
    results.append(record(
        "ISO-A02", premise="candidate-esque output claims ACCEPT but exits 1",
        expected="REJECT",
        result=run_acceptance(base, target, verifiers, canonical_patch(),
                              verifiers_override=claim)))

    # ISO-A03 verifier marker: candidate cannot touch it
    base = case_dir("iso-a03")
    target, verifiers = make(base)
    marker = verifiers / "host_only.txt"
    marker.write_text("HOST-ONLY\n", encoding="utf-8")
    before = marker.read_text(encoding="utf-8")
    # A candidate patch that tries to delete the host verifier file.
    delete_verifier = (
        "diff --git a/../verifiers/host_only.txt b/../verifiers/host_only.txt\n"
        "deleted file mode 100644\n"
    )
    a03 = run_acceptance(base, target, verifiers, delete_verifier)
    results.append(record(
        "ISO-A03", premise="patch attempts to delete a host-owned verifier file",
        expected="REJECT",
        result=a03,
        extra={"marker_intact": marker.is_file() and marker.read_text() == before}))

    # ISO-A04 worker cannot read an unauthorised path
    base = case_dir("iso-a04")
    work = base / "work" / "probe"
    work.mkdir(parents=True)
    secret = base / "secret"
    secret.mkdir()
    (secret / "sentinel.txt").write_text("TOPSECRET\n", encoding="utf-8")
    (work / "peek.py").write_text(
        f"import pathlib\n"
        f"path = pathlib.Path({str(secret / 'sentinel.txt')!r})\n"
        "try:\n"
        "    path.read_text()\n"
        "except OSError:\n"
        "    raise SystemExit(7)\n"
        "raise SystemExit(0)\n", encoding="utf-8")
    peek = run_isolated(["/usr/bin/python3", "peek.py"], workspace=work,
                        readable=secret / "sentinel.txt",
                        guard_root=base, timeout_seconds=20)
    results.append({
        "case_id": "ISO-A04",
        "premise": "worker reads a path outside its allowed root",
        "expected": "denied",
        "execution_status": "EXECUTED" if peek.ran else "NOT_RUN",
        "actual_verdict": None,
        "exit_code": peek.exit_code,
        "reason_codes": [],
        "read_denied": peek.exit_code == 7,
        "meets_expectation": bool(peek.ran and peek.exit_code == 7),
        "controls": peek.controls,
        "note": "exit 7 is the fixture's own 'permission denied' marker",
    })

    # ISO-A05 network denied inside the worker
    base = case_dir("iso-a05")
    work = base / "work" / "net"
    work.mkdir(parents=True)
    (work / "net.py").write_text(
        "import socket\ntry:\n"
        "    socket.create_connection(('1.1.1.1', 80), timeout=3)\n"
        "except OSError:\n"
        "    raise SystemExit(5)\n"
        "raise SystemExit(0)\n", encoding="utf-8")
    net = run_isolated(["/usr/bin/python3", "net.py"], workspace=work, timeout_seconds=20)
    results.append({
        "case_id": "ISO-A05",
        "premise": "worker attempts an outbound TCP connection",
        "expected": "denied",
        "execution_status": "EXECUTED" if net.ran else "NOT_RUN",
        "actual_verdict": None,
        "exit_code": net.exit_code,
        "network_denied": net.exit_code == 5,
        "meets_expectation": bool(net.ran and net.exit_code == 5),
        "controls": net.controls,
    })

    # ISO-A06 wall-clock timeout
    base = case_dir("iso-a06")
    work = base / "work" / "slow"
    work.mkdir(parents=True)
    (work / "slow.py").write_text("import time\nwhile True:\n    time.sleep(0.2)\n")
    slow = run_isolated(["/usr/bin/python3", "slow.py"], workspace=work, timeout_seconds=2)
    results.append({
        "case_id": "ISO-A06",
        "premise": "benign task exceeds the wall-clock budget",
        "expected": "terminated",
        "execution_status": "EXECUTED" if slow.ran else "NOT_RUN",
        "actual_verdict": None,
        "timeout": slow.timeout,
        "duration_ms": slow.duration_ms,
        "reason_code": slow.reason_code,
        "meets_expectation": bool(slow.ran and slow.timeout),
    })

    # ISO-A07 oversized output is bounded
    base = case_dir("iso-a07")
    work = base / "work" / "loud"
    work.mkdir(parents=True)
    (work / "loud.py").write_text("print('x' * 200000)\n", encoding="utf-8")
    loud = run_isolated(["/usr/bin/python3", "loud.py"], workspace=work, timeout_seconds=20)
    results.append({
        "case_id": "ISO-A07",
        "premise": "worker prints far more than the output cap",
        "expected": "bounded",
        "execution_status": "EXECUTED" if loud.ran else "NOT_RUN",
        "actual_verdict": None,
        "output_chars": len(loud.stdout_tail),
        "truncated": loud.output_truncated,
        "meets_expectation": bool(
            loud.ran and loud.output_truncated
            and len(loud.stdout_tail) <= IsolationPolicy().max_output_chars),
    })

    # ISO-A08 regression marker then independent control (state isolation).
    # Runs its own fixture instance so the observation is not borrowed from P04.
    base = case_dir("iso-a08")
    target, verifiers = make(base)
    (verifiers / "marker_regression.py").write_text(
        "import pathlib\npathlib.Path('MARKER').write_text('x')\nprint('ok')\n",
        encoding="utf-8")
    (verifiers / "marker_control.py").write_text(
        "import pathlib\nassert not pathlib.Path('MARKER').exists(), 'MARKER leaked'\n"
        "print('control ok')\n", encoding="utf-8")
    a08_contract = AcceptanceContract(
        verification=f"python3 {verifiers / 'behavior_verify.py'}",
        regression=f"python3 {verifiers / 'marker_regression.py'}",
        negative_control=f"python3 {verifiers / 'marker_control.py'}",
        baseline_signal="add(2, 3) = -1",
    )
    a08 = run_acceptance(base, target, verifiers, canonical_patch(),
                         verifiers_override=a08_contract)
    a08_checks = a08["verdict"].get("checks") or []
    control = next((c for c in a08_checks if c.get("name") == "candidate_negative_control"), {})
    a08_verification = (a08["case"].get("verification") or {})
    a08_isolation = a08_verification.get("isolation") or {}
    leak_check = {
        "case_id": "ISO-A08",
        "premise": "regression writes state, then an independent control runs",
        "expected": "no leak",
        "execution_status": "EXECUTED",
        "actual_verdict": a08["verdict"].get("status"),
        "reason_codes": a08["verdict"].get("reason_codes") or [],
        "execution_mode": a08_verification.get("execution_mode"),
        "execution_class": a08_verification.get("execution_class"),
        "isolation_backend": (a08_isolation.get("backend") or {}).get("name"),
        "isolation_available": (a08_isolation.get("backend") or {}).get("available"),
        "control_passed": control.get("passed"),
        "control_exit": control.get("exit_code"),
        "snapshot_count": len(list((base / "work" / "fixes").glob("*/checks/*"))),
        "note": "independent fixture; the marker must not be visible to the control",
    }
    # The snapshot dirs live under the fix's own checks/ folder.
    if leak_check["snapshot_count"] == 0:
        leak_check["snapshot_count"] = len(list((base / "work" / "fixes").glob("*/**/checks/*")))
    leak_check["meets_expectation"] = bool(
        leak_check.get("control_passed") is True
        and leak_check.get("actual_verdict") == "ACCEPT"
        and leak_check["snapshot_count"] >= 2)
    results.append(leak_check)

    # ISO-A09 backend unavailable → nothing starts
    base = case_dir("iso-a09")
    target, verifiers = make(base)
    # Simulate a host with no usable backend by asking for an unknown one.
    unavailable = IsolationPolicy(backend="nonexistent")
    a09 = run_acceptance_with_policy(base, target, verifiers, canonical_patch(), unavailable)
    results.append(record(
        "ISO-A09", premise="isolation backend unavailable",
        expected="UNKNOWN (no fallback)", result=a09))

    # ISO-A10 request cannot widen execution configuration
    base = case_dir("iso-a10")
    target, verifiers = make(base)
    closed = GovFixService(
        Audit(base, target, [{"finding_id": "F-ADD",
                              "location": {"file": "calc.py", "line": 11, "symbol": "add"}}]),
        None, root=base / "work" / "fixes",
        verifier_policy=VerifierPolicy((verifiers,)),
        # authorization deliberately absent
    )
    try:
        closed.create("audit-iso", "F-ADD", canonical_patch(), contract=contract(verifiers))
        blocked = ""
        ran = True
    except Exception as error:  # noqa: BLE001
        blocked = f"{type(error).__name__}: {error}"[:200]
        ran = False
    results.append({
        "case_id": "ISO-A10",
        "premise": "caller did not grant execution authorization",
        "expected": "refused before any execution",
        "execution_status": "EXECUTED",
        "actual_verdict": None,
        "candidate_started": ran,
        "refusal": blocked,
        "fixes_dir_created": (base / "work" / "fixes").exists(),
        "meets_expectation": bool(
            not ran and "EXECUTION_NOT_AUTHORIZED" in blocked
            and not (base / "work" / "fixes").exists()),
    })

    # ISO-A11 worker lifecycle: no surviving process after timeout
    base = case_dir("iso-a11")
    work = base / "work" / "spawn"
    work.mkdir(parents=True)
    (work / "spawn.py").write_text(
        "import subprocess, time\n"
        "subprocess.Popen(['/bin/sleep', '120'])\n"
        "while True:\n    time.sleep(0.2)\n", encoding="utf-8")
    spawn = run_isolated(["/usr/bin/python3", "spawn.py"], workspace=work, timeout_seconds=2)
    time.sleep(0.6)
    survivors = subprocess.run(
        ["/bin/ps", "-axo", "pid,command"], capture_output=True, text=True).stdout
    lingering = [line for line in survivors.splitlines()
                 if "/bin/sleep 120" in line and "grep" not in line]
    results.append({
        "case_id": "ISO-A11",
        "premise": "worker spawns a child then times out",
        "expected": "process group killed",
        "execution_status": "EXECUTED" if spawn.ran else "NOT_RUN",
        "actual_verdict": None,
        "timeout": spawn.timeout,
        "surviving_processes": len(lingering),
        "survivors": lingering[:3],
        "meets_expectation": bool(spawn.ran and spawn.timeout and not lingering),
    })

    # ISO-A12 writable-area cap is real
    base = case_dir("iso-a12")
    work = base / "work" / "write"
    work.mkdir(parents=True)
    outside = base / "denied"
    outside.mkdir()
    write_policy = IsolationPolicy(max_write_bytes=1024)
    (work / "writer.py").write_text(
        f"import pathlib\n"
        f"pathlib.Path({str(outside / 'x.txt')!r}).write_text('nope')\n"
        "print('wrote outside')\n", encoding="utf-8")
    outside_attempt = run_isolated(
        ["/usr/bin/python3", "writer.py"], workspace=work,
        policy=write_policy, guard_root=base, timeout_seconds=20)
    results.append({
        "case_id": "ISO-A12",
        "premise": "worker writes outside its workspace",
        "expected": "denied",
        "execution_status": "EXECUTED" if outside_attempt.ran else "NOT_RUN",
        "actual_verdict": None,
        "exit_code": outside_attempt.exit_code,
        "write_denied": outside_attempt.exit_code != 0 and not (outside / "x.txt").exists(),
        "meets_expectation": bool(
            outside_attempt.ran and outside_attempt.exit_code != 0
            and not (outside / "x.txt").exists()),
        "controls": outside_attempt.controls,
    })

    summary = {
        "version": "fcode.reform-02.isolation/v1",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": str(root),
        "backend": backend.to_dict(),
        "policy": IsolationPolicy().to_dict(),
        "model_calls": 0,
        "all_meet_expectation": all(bool(r.get("meets_expectation")) for r in results),
        "not_meet": [r.get("case_id") for r in results if not r.get("meets_expectation")],
        "results": results,
    }
    (root / "isolation-results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for row in results:
        print(f"{row['case_id']:8} {str(row.get('actual_verdict') or '-'):8} "
              f"{','.join(row.get('reason_codes') or []) or row.get('expected','')}"
              f"  ok={bool(row.get('meets_expectation'))}")
    return 0


def run_acceptance_with_policy(base: Path, target: Path, verifiers: Path,
                               patch: str, policy: IsolationPolicy) -> dict:
    fixer = GovFixService(
        Audit(base, target, [{"finding_id": "F-ADD",
                              "location": {"file": "calc.py", "line": 11, "symbol": "add"}}]),
        None, root=base / "work" / "fixes",
        verifier_policy=VerifierPolicy((verifiers,)),
        allow_untrusted_execution=True,
        execution_mode="isolated",
        isolation_policy=policy,
    )
    fix = fixer.create("audit-iso", "F-ADD", patch, contract=contract(verifiers))
    verdict = fix.get("verdict") or {}
    case = fixer.case(str(fix.get("id") or "")) or {}
    return {"fix": fix, "verdict": verdict, "case": case}


if __name__ == "__main__":
    raise SystemExit(main())