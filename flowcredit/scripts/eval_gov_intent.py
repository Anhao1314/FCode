#!/usr/bin/env python3
"""Evaluate the gov_intent decision contract on a labeled JSONL set.

Runs the local Laya HTTP sidecar through DecisionService and reports accuracy,
confidence coverage, Brier score and per-language/per-label breakdowns, plus a
small deterministic keyword baseline for comparison. This script never writes
to the FCode event chain and never calls a remote endpoint unless the operator
explicitly points it at one.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from collections import Counter, defaultdict

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.decisions.service import (  # noqa: E402
    DecisionError,
    DecisionService,
    SystemOneHttpProvider,
)

VERIFY_RE = re.compile(
    r"复核|验证|证据链|链.{0,6}完整|可信|审计链|verify|validat|re-?check|recheck|"
    r"evidence|chain|trust|integrity",
    re.IGNORECASE,
)
ANALYZE_RE = re.compile(
    r"分析|解释|根因|优先级|修复建议|修复|解读|梳理|重点|哪些.*先修|"
    r"analyz|analys|explain|root cause|prioriti|suggest|summar|rank|"
    r"which findings|review the findings|interpret|fix",
    re.IGNORECASE,
)
AUDIT_RE = re.compile(
    r"审计|挖洞|扫描|漏洞|安全|隐患|缺陷|audit|scan|vulnerab|security|weakness|inspect",
    re.IGNORECASE,
)


def heuristic_label(text: str) -> str:
    value = str(text or "")
    if VERIFY_RE.search(value):
        return "verify"
    if ANALYZE_RE.search(value):
        return "analyze"
    if AUDIT_RE.search(value):
        return "audit"
    return "chat"


def load_dataset(path: pathlib.Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            text = line.strip()
            if not text:
                continue
            item = json.loads(text)
            if not isinstance(item, dict) or not item.get("text") or not item.get("label"):
                raise ValueError(f"invalid dataset row at line {line_no}")
            rows.append(item)
    return rows


def summarize(rows: list[dict], *, predicted: str, threshold_bp: int) -> dict:
    total = len(rows)
    correct = sum(1 for row in rows if row[predicted] == row["label"])
    by_label: dict[str, dict] = {}
    by_lang: dict[str, dict] = {}
    confusion = Counter((row["label"], row[predicted]) for row in rows)
    for label in sorted({row["label"] for row in rows}):
        subset = [row for row in rows if row["label"] == label]
        hits = sum(1 for row in subset if row[predicted] == label)
        by_label[label] = {
            "n": len(subset), "correct": hits,
            "accuracy_bp": int(round(hits * 10000 / max(1, len(subset)))),
        }
    for lang in sorted({row.get("lang", "") for row in rows}):
        subset = [row for row in rows if row.get("lang", "") == lang]
        hits = sum(1 for row in subset if row[predicted] == row["label"])
        by_lang[lang] = {
            "n": len(subset), "correct": hits,
            "accuracy_bp": int(round(hits * 10000 / max(1, len(subset)))),
        }
    covered = [row for row in rows if int(row.get("confidence_bp") or 0) >= threshold_bp]
    covered_hits = sum(1 for row in covered if row[predicted] == row["label"])
    brier_parts = []
    for row in rows:
        probs = row.get("probabilities_bp") or {}
        p_true = int(probs.get(row["label"], 0)) / 10000.0
        brier_parts.append((p_true - 1.0) ** 2)
    return {
        "total": total,
        "correct": correct,
        "accuracy_bp": int(round(correct * 10000 / max(1, total))),
        "coverage_at_threshold_bp": threshold_bp,
        "covered": len(covered),
        "covered_correct": covered_hits,
        "covered_accuracy_bp": int(round(covered_hits * 10000 / max(1, len(covered)))) if covered else 0,
        "brier_milli": int(round(sum(brier_parts) * 1000 / max(1, total))),
        "by_label": by_label,
        "by_lang": by_lang,
        "confusion": {f"{a}->{b}": n for (a, b), n in sorted(confusion.items())},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=pathlib.Path,
                        default=ROOT / "experiments/decision/gov_intent_eval.jsonl")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11436/v1/systemone")
    parser.add_argument("--model", default="laya-en")
    parser.add_argument("--threshold-bp", type=int, default=7000)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("--dump", type=pathlib.Path,
                        help="also write one row per sample (prediction, confidence, "
                             "probabilities) so the summary can be re-analysed offline")
    args = parser.parse_args()

    rows = load_dataset(args.dataset)
    for row in rows:
        row["heuristic"] = heuristic_label(row["text"])

    provider = SystemOneHttpProvider(args.endpoint, args.model, name="laya", timeout=args.timeout)
    service = DecisionService(provider, mode="shadow")
    errors = []
    details = []
    for row in rows:
        item = {**row, "selected": "", "confidence_bp": 0, "probabilities_bp": {}}
        try:
            result = service.decide("gov_intent", {"user_message": row["text"]})
            answer = (result or {}).get("answers", {}).get("intent", {})
            item["selected"] = str(answer.get("choice") or "")
            item["confidence_bp"] = int(answer.get("confidence_bp") or 0)
            item["probabilities_bp"] = answer.get("probabilities_bp") or {}
            item["latency_ms"] = int((result or {}).get("latency_ms") or 0)
        except Exception as error:  # noqa: BLE001 — keep evaluating remaining rows
            item["selected"] = ""
            item["error"] = f"{getattr(error, 'code', type(error).__name__)}: {error}"[:300]
            errors.append({"id": row.get("id"), "error": item["error"]})
        details.append(item)

    model_summary = summarize(details, predicted="selected", threshold_bp=args.threshold_bp)
    heuristic_summary = summarize(
        [{**row, "confidence_bp": 0, "probabilities_bp": {}} for row in details],
        predicted="heuristic", threshold_bp=args.threshold_bp,
    )
    hybrid_details = []
    for row in details:
        hybrid = dict(row)
        hybrid["hybrid"] = (
            row.get("selected")
            if int(row.get("confidence_bp") or 0) >= args.threshold_bp
            else row["heuristic"]
        )
        hybrid_details.append(hybrid)
    hybrid_summary = summarize(
        hybrid_details, predicted="hybrid", threshold_bp=args.threshold_bp,
    )
    latencies = [row.get("latency_ms", 0) for row in details if row.get("latency_ms")]
    payload = {
        "dataset": str(args.dataset),
        "model_name": args.model,
        "endpoint": args.endpoint,
        "errors": errors,
        "model": {**model_summary,
                  "avg_latency_ms": int(round(sum(latencies) / max(1, len(latencies))))},
        "heuristic_baseline": heuristic_summary,
        "hybrid_gate": hybrid_summary,
    }
    if args.dump:
        args.dump.parent.mkdir(parents=True, exist_ok=True)
        with args.dump.open("w", encoding="utf-8") as handle:
            for row in hybrid_details:
                handle.write(json.dumps({
                    "id": row.get("id"), "lang": row.get("lang"), "text": row.get("text"),
                    "label": row.get("label"), "heuristic": row.get("heuristic"),
                    "selected": row.get("selected"), "confidence_bp": row.get("confidence_bp"),
                    "probabilities_bp": row.get("probabilities_bp"),
                    "latency_ms": row.get("latency_ms"), "hybrid": row.get("hybrid"),
                    "error": row.get("error"),
                }, ensure_ascii=False) + "\n")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
