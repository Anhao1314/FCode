#!/usr/bin/env python3
"""Evidence index checker (REFORM-02 STAGE 6).

The REFORM-01.1 report cited a unit test that did not exist. This script makes
that class of failure detectable: every claim in the index names a file, an
identifier inside it, and a raw result path. The checker verifies presence — it
cannot prove that an assertion is strong enough, and it says so.

Usage: python3 scripts/check_evidence_index.py work/reform-02/<run-id>
Exit 0 when every reference resolves, 1 when any reference is missing.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _file_exists(relative: str) -> tuple[bool, str]:
    path = ROOT / relative
    return path.is_file(), str(path)


def _identifier_exists(path: Path, identifier: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8", errors="replace")
    # A test or function name must appear as a definition, not just a mention.
    pattern = re.compile(rf"^\s*(?:async\s+)?def\s+{re.escape(identifier)}\b", re.M)
    if pattern.search(text):
        return True
    # Jinja-free fallback: quoted identifier (e.g. in a table) is not enough,
    # so require a class or function boundary.
    return bool(re.search(rf"\bclass\s+{re.escape(identifier)}\b", text))


def check(index: dict) -> dict:
    problems: list[str] = []
    checked: list[dict] = []
    for claim in index.get("claims", []):
        claim_id = str(claim.get("claim_id") or "?")
        source = str(claim.get("source_path") or "")
        identifier = str(claim.get("identifier") or "")
        raw = str(claim.get("raw_result_path") or "")
        expected_digest = str(claim.get("raw_result_digest") or "")
        exists, resolved = _file_exists(source)
        ident_ok = _identifier_exists(Path(resolved), identifier) if exists else False
        raw_path = ROOT / raw if raw else None
        raw_ok = raw_path.exists() if raw_path is not None else False
        actual_digest = ""
        digest_ok = None
        if raw_ok and expected_digest:
            actual_digest = hashlib.sha256(raw_path.read_bytes()).hexdigest()
            digest_ok = actual_digest == expected_digest
        entry = {
            "claim_id": claim_id,
            "source_exists": exists,
            "identifier_exists": ident_ok,
            "raw_result_exists": raw_ok,
            "raw_result_digest_ok": digest_ok,
            "execution_status": claim.get("execution_status"),
        }
        checked.append(entry)
        if not exists:
            problems.append(f"{claim_id}: source missing ({source})")
        elif not ident_ok:
            problems.append(f"{claim_id}: identifier {identifier!r} not defined in {source}")
        if raw and not raw_ok:
            problems.append(f"{claim_id}: raw result missing ({raw})")
        if digest_ok is False:
            problems.append(
                f"{claim_id}: raw result digest mismatch (expected {expected_digest[:12]}…, "
                f"actual {actual_digest[:12]}…)"
            )
        if claim.get("execution_status") == "PASS" and not raw_ok:
            problems.append(f"{claim_id}: PASS claim has no raw result")
    return {
        "ok": not problems,
        "checked": checked,
        "problems": problems,
        "limitation": (
            "presence and digest only: resolves paths and identifiers and checks the "
            "raw artifact is the one cited; does not prove an assertion covers the "
            "claim or that the run was uncontaminated"
        ),
    }


def main(argv: list[str]) -> int:
    run_dir = Path(argv[1]) if len(argv) > 1 else None
    if run_dir is None or not run_dir.is_dir():
        print("usage: check_evidence_index.py work/reform-02/<run-id>")
        return 2
    index_path = run_dir / "evidence-index.json"
    if not index_path.is_file():
        print(f"missing {index_path}")
        return 2
    report = check(json.loads(index_path.read_text(encoding="utf-8")))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))