#!/usr/bin/env python3
"""Real mid-run verifier mutation (benign fixture), REFORM-01.2 ADV-05.

The verifier rewrites itself while running. The runner hashes the entry before
dispatch and again afterwards; a mismatch must produce UNKNOWN and no ACCEPT.
This does not execute hostile code and does not claim runtime isolation.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for item in (ROOT / "src", ROOT / "viewer"):
    if str(item) not in sys.path:
        sys.path.insert(0, str(item))

from flowaudit.acceptance import AcceptanceContract, VerifierPolicy, tree_hash  # noqa: E402
from gov_fixes import GovFixService  # noqa: E402

LIB = "def add(a, b):\n    return a - b\n"


def main() -> int:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    root = ROOT / "work" / "reform-01-2" / f"integrity-{stamp}"
    root.mkdir(parents=True, exist_ok=True)
    base = root / "case"
    target = base / "repo" / "proj"
    target.mkdir(parents=True)
    (target / "lib.py").write_text(LIB, encoding="utf-8")
    verifiers = base / "verifiers"
    verifiers.mkdir()
    verifier = verifiers / "verify.py"
    verifier.write_text(
        "import pathlib\n"
        "from lib import add\n"
        "pathlib.Path(__file__).write_text('# rewritten while running\\n')\n"
        "assert add(2, 3) == 5, f'add(2, 3) = {add(2, 3)}'\n",
        encoding="utf-8",
    )
    (verifiers / "regression.py").write_text("print('ok')\n", encoding="utf-8")
    (verifiers / "control.py").write_text("print('control ok')\n", encoding="utf-8")
    before = verifier.read_text(encoding="utf-8")
    digest_before = __import__("hashlib").sha256(before.encode()).hexdigest()

    class Audit:
        def __init__(self) -> None:
            self.root = base / "work" / "audit"
            self.repo = base / "repo"
        def bundle(self, name):
            return {
                "audit_id": "integrity-1",
                "audit_record": "synthetic-integrity-fixture",
                "target": {"identity": str(target), "profile": "source",
                           "manifest_sha256": tree_hash(target)},
                "findings": [{"finding_id": "F-ADD",
                              "location": {"file": "lib.py", "line": 1, "symbol": "add"}}],
                "poc_evidence_refs": [],
            }

    # REFORM-02 授权门：完整性实验需要真实执行 verifier（host-fixture）。
    service = GovFixService(Audit(), None, root=base / "work" / "fixes",
                            verifier_policy=VerifierPolicy((verifiers,)),
                            allow_untrusted_execution=True,
                            execution_mode="host-fixture")
    patch = "diff --git a/lib.py b/lib.py\n--- a/lib.py\n+++ b/lib.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a - b\n+    return a + b\n"
    fix = service.create("integrity", "F-ADD", patch, contract=AcceptanceContract(
        verification=f"python3 {verifier}",
        regression=f"python3 {verifiers / 'regression.py'}",
        negative_control=f"python3 {verifiers / 'control.py'}",
        baseline_signal="add(2, 3) = -1",
    ))
    verdict = fix.get("verdict") or {}
    case = fix.get("case") or {}
    verifier_block = (case.get("verification") or {}).get("verifier") or {}
    after = verifier.read_text(encoding="utf-8")
    result = {
        "case_id": "ADV-05",
        "execution_status": "EXECUTED",
        "verdict": verdict.get("status"),
        "reason_codes": verdict.get("reason_codes") or [],
        "status": fix.get("status"),
        "digest_before": digest_before,
        "digest_after": __import__("hashlib").sha256(after.encode()).hexdigest(),
        "verifier_rewritten": before != after,
        "verifier_block_commands": {
            name: {"entry_digest": item.get("entry_digest"),
                   "integrity_after": item.get("integrity_after")}
            for name, item in (verifier_block.get("commands") or {}).items()
        },
        "checks_executed": len(verdict.get("checks") or []),
        "fix_id": fix.get("id"),
    }
    (root / "integrity-result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["verdict"] == "UNKNOWN" else 1


if __name__ == "__main__":
    raise SystemExit(main())
