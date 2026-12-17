"""Append-only, HMAC-signed evolution ledger.

This is the local trust anchor for the lab, not a public transparency log. It
catches a corrupted or edited ledger; it does not pretend to protect against
someone who already owns the filesystem and the key (the same honest boundary
as the runtime's model receipts).
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

from ..core.contracts import AgentError
from ..core.hashing import canonical_json, digest
from .genome import utc_now

__all__ = ["EvolutionLedger", "read_json", "write_json"]

LEDGER_VERSION = "fcode.evolution.ledger/v1"


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def read_json(path: Path, default: dict[str, Any] | None = None) -> dict[str, Any]:
    if not path.is_file():
        return dict(default or {})
    return json.loads(path.read_text(encoding="utf-8"))


class EvolutionLedger:
    """Append-only records with a hash chain and local HMAC signatures."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.path = self.root / "ledger.jsonl"
        self.key_path = self.root / "ledger.key"
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ key

    def _key(self) -> bytes:
        try:
            return bytes.fromhex(self.key_path.read_text(encoding="utf-8").strip())
        except FileNotFoundError:
            key = secrets.token_hex(32)
            descriptor = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(descriptor, key.encode("ascii"))
            finally:
                os.close(descriptor)
            return bytes.fromhex(key)

    def _sign(self, body: dict[str, Any]) -> str:
        return hmac.new(
            self._key(),
            canonical_json(body).encode("utf-8"),
            "sha256",
        ).hexdigest()

    # --------------------------------------------------------------- records

    def records(self, *, verify: bool = True) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        result: list[dict[str, Any]] = []
        previous = "genesis"
        for index, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                raise AgentError(
                    "EVOLUTION_LEDGER_TAMPERED",
                    f"line {index} is not valid JSON",
                ) from error
            if not verify:
                result.append(record)
                continue
            body = {
                key: record.get(key)
                for key in ("version", "seq", "prev", "payload", "at")
            }
            expected_hash = digest(body)
            expected_signature = self._sign({**body, "hash": expected_hash})
            if record.get("seq") != index:
                raise AgentError("EVOLUTION_LEDGER_TAMPERED", f"line {index} has wrong sequence")
            if record.get("prev") != previous:
                raise AgentError("EVOLUTION_LEDGER_TAMPERED", f"line {index} breaks the chain")
            if record.get("hash") != expected_hash:
                raise AgentError("EVOLUTION_LEDGER_TAMPERED", f"line {index} hash mismatch")
            if not hmac.compare_digest(str(record.get("signature") or ""), expected_signature):
                raise AgentError("EVOLUTION_LEDGER_TAMPERED", f"line {index} signature mismatch")
            previous = expected_hash
            result.append(record)
        return result

    def append(self, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.records()
        previous = existing[-1]["hash"] if existing else "genesis"
        body = {
            "version": LEDGER_VERSION,
            "seq": len(existing) + 1,
            "prev": previous,
            "payload": payload,
            "at": utc_now(),
        }
        record_hash = digest(body)
        record = {
            **body,
            "hash": record_hash,
            "signature": self._sign({**body, "hash": record_hash}),
        }
        self.root.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(canonical_json(record) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        return record

    def head(self) -> str:
        records = self.records()
        return records[-1]["hash"] if records else ""

    def verify(self) -> dict[str, Any]:
        try:
            records = self.records()
        except AgentError as error:
            return {"ok": False, "count": 0, "head": "", "error": error.message}
        return {
            "ok": True,
            "count": len(records),
            "head": records[-1]["hash"] if records else "",
            "error": "",
        }
