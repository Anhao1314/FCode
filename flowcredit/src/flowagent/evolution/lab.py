"""Evolution Lab orchestration: evaluate, select, promote, roll back."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from ..core.contracts import AgentError
from .arena import arena_summary, evaluate
from .genome import Genome, baseline_genome, utc_now
from .ledger import EvolutionLedger, read_json, write_json
from .mutation import Mutation, mine_failure_clusters, propose_mutations
from .selection import compare

__all__ = ["EvolutionLab", "LAB_VERSION", "RECEIPT_VERSION"]

LAB_VERSION = "fcode.evolution.lab/v1"
RECEIPT_VERSION = "fcode.evolution.receipt/v1"
ACTIVE_VERSION = "fcode.evolution.active/v1"


class EvolutionLab:
    def __init__(
        self,
        root: Path | str,
        *,
        task_ids: tuple[str, ...] | list[str] | None = None,
        repeats: int = 1,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ledger = EvolutionLedger(self.root)
        self.active_path = self.root / "active.json"
        self.task_ids = tuple(task_ids) if task_ids else None
        self.repeats = max(1, int(repeats))
        if not self.active_path.is_file():
            self._write_active(baseline_genome(), parent=None, receipt="")

    # ----------------------------------------------------------------- active

    def active_genome(self) -> Genome:
        data = read_json(self.active_path)
        genome = data.get("genome")
        if not isinstance(genome, dict):
            return baseline_genome()
        return Genome.from_dict(genome)

    def _write_active(
        self,
        genome: Genome,
        *,
        parent: Genome | None,
        receipt: str,
        epoch: str | None = None,
    ) -> None:
        current = read_json(self.active_path)
        write_json(self.active_path, {
            "version": ACTIVE_VERSION,
            "updated_at": utc_now(),
            "epoch": epoch if epoch is not None else current.get("epoch", ""),
            "promoted_receipt": receipt,
            "parent": parent.to_dict() if parent else None,
            "genome": genome.to_dict(),
        })

    def _active_epoch(self) -> str:
        return str(read_json(self.active_path).get("epoch") or "")

    # -------------------------------------------------------------- evaluation

    def _run_dir(self, genome: Genome) -> Path:
        stamp = utc_now().replace(":", "").replace("-", "").replace(".", "")[:15]
        return self.root / "runs" / f"{stamp}-{genome.genome_id}-{genome.sha256()[:8]}"

    def evaluate(self, genome: Genome) -> dict[str, Any]:
        report = evaluate(
            genome,
            self._run_dir(genome),
            task_ids=self.task_ids,
            repeats=self.repeats,
        )
        write_json(Path(report["output_dir"]) / "report.json", report)
        return report

    def run_candidate(
        self,
        candidate: Genome,
        *,
        baseline_report: dict[str, Any] | None = None,
        epoch: str | None = None,
    ) -> dict[str, Any]:
        """Evaluate one candidate and append a receipt. Never auto-promotes."""
        receipt_epoch = epoch if epoch is not None else self._active_epoch()
        try:
            candidate.validate()
        except AgentError as error:
            payload = self._receipt_payload(
                candidate=candidate,
                baseline_arena=None,
                candidate_arena={"status": "not_run", "reason": error.message},
                selection={
                    "decision": "rejected",
                    "checks": [{
                        "name": "genome-valid",
                        "passed": False,
                        "detail": f"{error.code}: {error.message}",
                    }],
                    "reasons": [f"{error.code}: {error.message}"],
                    "wins": [],
                    "regressions": [],
                },
                artifacts={},
                epoch=receipt_epoch,
            )
            record = self.ledger.append(payload)
            return {"receipt_id": record["hash"], "record": record, "decision": "rejected"}

        baseline = self.active_genome()
        if baseline_report is None:
            baseline_report = self.evaluate(baseline)
        candidate_report = self.evaluate(candidate)
        selection = compare(baseline_report, candidate_report)
        payload = self._receipt_payload(
            candidate=candidate,
            baseline_arena=arena_summary(baseline_report),
            candidate_arena=arena_summary(candidate_report),
            selection={key: selection[key] for key in (
                "decision", "checks", "reasons", "wins", "regressions",
            )},
            artifacts={
                "baseline_report": str(Path(baseline_report["output_dir"]) / "report.json"),
                "candidate_report": str(Path(candidate_report["output_dir"]) / "report.json"),
            },
            baseline_genome=baseline,
            epoch=receipt_epoch,
        )
        record = self.ledger.append(payload)
        return {
            "receipt_id": record["hash"],
            "record": record,
            "decision": selection["decision"],
            "selection": selection,
            "baseline_report": baseline_report,
            "candidate_report": candidate_report,
        }

    def _receipt_payload(
        self,
        *,
        candidate: Genome,
        baseline_arena: dict[str, Any] | None,
        candidate_arena: dict[str, Any],
        selection: dict[str, Any],
        artifacts: dict[str, str],
        baseline_genome: Genome | None = None,
        epoch: str = "",
    ) -> dict[str, Any]:
        baseline = baseline_genome.to_dict() if baseline_genome else None
        return {
            "type": RECEIPT_VERSION,
            "created_at": utc_now(),
            "epoch": epoch,
            "execution_class": "DETERMINISTIC_ARENA",
            "model_behavior": "scripted_policy",
            "baseline": baseline,
            "candidate": candidate.to_dict(),
            "mutation": dict(candidate.mutation),
            "baseline_arena": baseline_arena,
            "candidate_arena": candidate_arena,
            "selection": selection,
            "artifacts": artifacts,
        }

    # --------------------------------------------------------------- promote

    def _find_receipt(self, receipt_id: str) -> dict[str, Any]:
        for record in self.ledger.records():
            if record.get("hash") == receipt_id:
                payload = record.get("payload") or {}
                if payload.get("type") != RECEIPT_VERSION:
                    break
                return record
        raise AgentError("EVOLUTION_RECEIPT_NOT_FOUND", "no evolution receipt with that id")

    def promote(self, receipt_id: str) -> dict[str, Any]:
        record = self._find_receipt(receipt_id)
        payload = record["payload"]
        if (payload.get("selection") or {}).get("decision") != "eligible":
            raise AgentError("EVOLUTION_CANDIDATE_NOT_ELIGIBLE", "candidate did not pass selection")
        candidate = Genome.from_dict(payload["candidate"])
        baseline_data = payload.get("baseline")
        parent = Genome.from_dict(baseline_data) if baseline_data else self.active_genome()
        current = self.active_genome()
        if current.sha256() != parent.sha256():
            raise AgentError(
                "EVOLUTION_ACTIVE_CHANGED",
                "active genome changed after this receipt was produced; re-evaluate it",
            )
        epoch = str(payload.get("epoch") or self._active_epoch())
        if epoch and self._active_epoch() and epoch != self._active_epoch():
            raise AgentError(
                "EVOLUTION_EPOCH_CHANGED",
                "receipt belongs to an older evolution epoch; re-evaluate it",
            )
        self._write_active(candidate, parent=parent, receipt=receipt_id, epoch=epoch)
        self.ledger.append({
            "type": "fcode.evolution.promotion/v1",
            "created_at": utc_now(),
            "epoch": epoch,
            "receipt_id": receipt_id,
            "from": parent.sha256(),
            "to": candidate.sha256(),
        })
        return {"active": candidate.to_dict(), "receipt_id": receipt_id}

    def rollback(self) -> dict[str, Any]:
        data = read_json(self.active_path)
        parent = data.get("parent")
        if not isinstance(parent, dict):
            raise AgentError("EVOLUTION_NO_PARENT", "active genome has no parent")
        current = self.active_genome()
        restored = Genome.from_dict(parent)
        epoch = self._active_epoch()
        self._write_active(restored, parent=None, receipt="", epoch=epoch)
        self.ledger.append({
            "type": "fcode.evolution.rollback/v1",
            "created_at": utc_now(),
            "epoch": epoch,
            "from": current.sha256(),
            "to": restored.sha256(),
        })
        return {"active": restored.to_dict()}

    # ----------------------------------------------------------------- status

    def status(self) -> dict[str, Any]:
        active = self.active_genome()
        active_data = read_json(self.active_path)
        epoch = str(active_data.get("epoch") or "")
        verification = self.ledger.verify()
        receipts = []
        promotions = []
        for record in self.ledger.records() if verification["ok"] else []:
            payload = record.get("payload") or {}
            if epoch and payload.get("epoch") != epoch:
                continue
            if payload.get("type") == RECEIPT_VERSION:
                receipts.append({
                    "receipt_id": record["hash"],
                    "created_at": payload.get("created_at"),
                    "candidate": payload.get("candidate"),
                    "mutation": payload.get("mutation"),
                    "selection": payload.get("selection"),
                    "baseline_arena": payload.get("baseline_arena"),
                    "candidate_arena": payload.get("candidate_arena"),
                })
            elif payload.get("type") == "fcode.evolution.promotion/v1":
                promotions.append({
                    "at": payload.get("created_at"),
                    "receipt_id": payload.get("receipt_id"),
                    "from": payload.get("from"),
                    "to": payload.get("to"),
                })
        return {
            "version": LAB_VERSION,
            "root": str(self.root),
            "active": active.to_dict(),
            "epoch": epoch,
            "active_path": str(self.active_path),
            "ledger": {
                **verification,
                "path": str(self.ledger.path),
            },
            "receipts": receipts[-20:],
            "promotions": promotions[-20:],
        }

    # ------------------------------------------------------------------- demo

    def demo(self, *, auto_promote: bool = True) -> dict[str, Any]:
        """Run the deterministic M1 demo.

        Baseline policy is always the canonical baseline, not whatever was
        active before, so rerunning the demo is reproducible. The active pointer
        is reset to baseline first; previous ledger records are retained.
        """
        baseline = baseline_genome()
        epoch = "epoch-" + uuid.uuid4().hex[:10]
        self._write_active(baseline, parent=None, receipt="", epoch=epoch)
        baseline_report = self.evaluate(baseline)
        clusters = mine_failure_clusters(baseline_report["rows"])
        mutations = propose_mutations(clusters[0] if clusters else None)
        receipts = []
        eligible: dict[str, Any] | None = None
        for mutation in mutations:
            candidate = baseline.child(
                genome_id=f"candidate-{mutation.mutation_id}",
                prompt_patch=mutation.patch,
                mutation=mutation.to_dict(),
            )
            result = self.run_candidate(candidate, baseline_report=baseline_report, epoch=epoch)
            receipts.append(result)
            if result["decision"] == "eligible" and eligible is None:
                eligible = result
        promoted = None
        if eligible is not None and auto_promote:
            promoted = self.promote(eligible["receipt_id"])
        return {
            "baseline_report": baseline_report,
            "clusters": [cluster.to_dict() for cluster in clusters],
            "mutations": [mutation.to_dict() for mutation in mutations],
            "receipts": receipts,
            "promoted": promoted,
            "status": self.status(),
            "artifacts": {
                "baseline_report": str(Path(baseline_report["output_dir"]) / "report.json"),
                "root": str(self.root),
            },
        }
