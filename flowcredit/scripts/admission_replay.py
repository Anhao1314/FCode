#!/usr/bin/env python3
"""Replay a finished run's admissions under the old and the new rule, read-only.

Walks the run's own resource ledger — every charge with its reservation, every
settlement with its reported usage — and answers without any model call:

* where the never-exceed fit rule (used + worst case <= ceiling) would have
  refused the next call under the run's declared envelope, and
* where the one-call line rule (admit while usage is under the ceiling) would
  have, assuming each further call uses what this run's largest call used and
  reserves what its last call reserved.

The declared envelope is the run's own ``spec.budget`` override, else its
scenario's limits — never the limits an operator extended it to while it ran.
Cost is compared on the reservation sum, which is what the old rule saw.

Takes run directories (``<run>/task.sqlite``). A store is copied to a temporary
folder before it is opened, so an evidence file is never written to, not even
for its WAL sidecar.

    python3 scripts/admission_replay.py work/.../run-20261214-152519-9e03
"""

from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import sqlite3
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.demo.fixtures import SCENARIOS  # noqa: E402

_LEDGER_DIMENSIONS = ("calls", "reads", "cost", "tokens")


def _envelope(meta: dict) -> dict[str, int]:
    template = str(meta.get("template") or "")
    scenario = SCENARIOS.get(template)
    declared = scenario.limits.to_dict() if scenario is not None else {}
    override = dict((meta.get("spec") or {}).get("budget") or {})
    return {
        "max_calls": int(override.get("maxCalls", declared.get("max_calls", 0))),
        "max_reads": int(override.get("maxReads", declared.get("max_reads", 0))),
        "max_cost_microusd": int(override.get("maxCostMicrousd",
                                              declared.get("max_cost_microusd", 0))),
        "max_tokens": int(override.get("maxTokens", declared.get("max_tokens", 0))),
    }


def _walk(db: pathlib.Path) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        scope = con.execute(
            "SELECT scope FROM budget_event WHERE scope LIKE 'task:%' LIMIT 1"
        ).fetchone()
        if scope is None:
            return {"status": "unavailable", "reason": "the store has no task ledger"}
        scope = scope["scope"]
        used = {"calls": 0, "reads": 0, "cost": 0, "tokens": 0}
        calls: list[dict] = []
        extensions = 0
        for row in con.execute(
            "SELECT seq, kind, deltas, meta FROM budget_event WHERE scope=? ORDER BY seq",
            (scope,),
        ):
            deltas = json.loads(row["deltas"] or "{}")
            meta = json.loads(row["meta"] or "{}")
            kind = row["kind"]
            if kind == "charge_call":
                calls.append({
                    "call": len(calls) + 1,
                    "reserve_tokens": int(deltas.get("tokens") or 0),
                    "reserve_cost_microusd": int(deltas.get("cost") or 0),
                    "used_before": dict(used),
                    "known_tokens": None,
                    "known_cost_microusd": None,
                    "settlement": "unsettled",
                })
            elif kind == "settle_call":
                call = calls[-1]
                call["settlement"] = str(meta.get("usage_status") or "")
                call["known_tokens"] = meta.get("known_tokens")
                call["known_cost_microusd"] = meta.get("known_cost_microusd")
                call["usage_source"] = meta.get("usage_source")
            for dimension, delta in deltas.items():
                if dimension in used:
                    used[dimension] += int(delta or 0)
        failure = None
        for row in con.execute(
            "SELECT payload FROM event WHERE type='task_failed' ORDER BY sequence DESC LIMIT 1"
        ):
            detail = ((json.loads(row["payload"]).get("detail")) or {})
            diagnostics = detail.get("diagnostics") or {}
            failure = {
                "code": detail.get("code"),
                "dimension": diagnostics.get("dimension"),
                "limit": diagnostics.get("limit"),
                "used": diagnostics.get("used"),
            }
        extensions = con.execute(
            "SELECT COUNT(*) FROM event WHERE type='budget_adjusted'"
        ).fetchone()[0]
    finally:
        con.close()
    return {
        "status": "ok", "scope": scope, "calls": calls, "used": used,
        "failure": failure, "operator_extensions": int(extensions),
    }


def _under_rule(calls: list[dict], envelope: dict[str, int], *, line: bool) -> dict:
    """Replay the recorded calls, then project, under one admission rule."""
    used = {"calls": 0, "cost": 0, "tokens": 0}
    admitted = 0
    refused_at_recorded = None
    for call in calls:
        fit = (
            used["calls"] + 1 <= envelope["max_calls"]
            and used["cost"] + call["reserve_cost_microusd"] <= envelope["max_cost_microusd"]
            and used["tokens"] + call["reserve_tokens"] <= envelope["max_tokens"]
        )
        goes = used["calls"] < envelope["max_calls"] if line else fit
        if line:
            goes = goes and (
                (envelope["max_cost_microusd"] <= 0
                 or used["cost"] < envelope["max_cost_microusd"])
                and (envelope["max_tokens"] <= 0
                     or used["tokens"] < envelope["max_tokens"])
            )
        if not goes:
            refused_at_recorded = call["call"]
            break
        admitted = call["call"]
        usage = call["known_tokens"]
        # An unsettled call keeps its reservation, exactly as the ledger does.
        used["calls"] += 1
        used["tokens"] += call["reserve_tokens"] if usage is None else usage
        used["cost"] += call["reserve_cost_microusd"]
    projected = admitted
    known = [call["known_tokens"] for call in calls if call["known_tokens"] is not None]
    last = calls[-1] if calls else None
    if last is not None and refused_at_recorded is None:
        # Beyond the record: each call uses the run's largest reported usage and
        # reserves what its last call reserved. Projection, not measurement.
        while True:
            goes = used["calls"] < envelope["max_calls"] if line else (
                used["calls"] + 1 <= envelope["max_calls"]
                and used["cost"] + last["reserve_cost_microusd"] <= envelope["max_cost_microusd"]
                and used["tokens"] + last["reserve_tokens"] <= envelope["max_tokens"]
            )
            if line:
                goes = goes and (
                    (envelope["max_cost_microusd"] <= 0
                     or used["cost"] < envelope["max_cost_microusd"])
                    and (envelope["max_tokens"] <= 0
                         or used["tokens"] < envelope["max_tokens"])
                )
            if not goes:
                break
            projected += 1
            used["calls"] += 1
            used["tokens"] += max(known) if known else last["reserve_tokens"]
            used["cost"] += last["reserve_cost_microusd"]
    return {
        "recorded_calls_admitted": admitted,
        "refused_at_recorded_call": refused_at_recorded,
        "projected_calls": projected,
        "projected_tokens": used["tokens"],
        "projected_cost_microusd_on_reservations": used["cost"],
        "overshoot_tokens": max(0, used["tokens"] - envelope["max_tokens"]),
    }


def replay(target: pathlib.Path) -> dict:
    store = target / "task.sqlite" if target.is_dir() else target
    if not store.is_file():
        return {"status": "unavailable", "reason": f"{target} has no task.sqlite"}
    with tempfile.TemporaryDirectory(prefix="admission-replay-") as tmp:
        copy = pathlib.Path(tmp) / store.name
        shutil.copy2(store, copy)
        for suffix in ("-wal", "-shm"):
            sidecar = pathlib.Path(str(store) + suffix)
            if sidecar.is_file():
                shutil.copy2(sidecar, pathlib.Path(str(copy) + suffix))
        walked = _walk(copy)
    if walked["status"] != "ok":
        return walked
    meta_path = target / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    envelope = _envelope(meta)
    calls = walked["calls"]
    return {
        "status": "ok",
        "template": meta.get("template"),
        "model": meta.get("model"),
        "envelope_declared": envelope,
        "recorded": {
            "calls": len(calls),
            "settled_calls": sum(1 for call in calls if call["known_tokens"] is not None),
            "reported_tokens": sum(call["known_tokens"] or 0 for call in calls),
            "tokens_on_ledger": walked["used"]["tokens"],
            "cost_on_ledger_microusd": walked["used"]["cost"],
            "cost_settled": any(call["known_cost_microusd"] is not None for call in calls),
            "largest_call_tokens": max((call["known_tokens"] or 0) for call in calls) if calls else 0,
            "last_reserve_tokens": calls[-1]["reserve_tokens"] if calls else 0,
            "stop": walked["failure"],
            "operator_extensions": walked["operator_extensions"],
        },
        "fit_rule": _under_rule(calls, envelope, line=False),
        "line_rule": _under_rule(calls, envelope, line=True),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="+", type=pathlib.Path)
    args = parser.parse_args()
    failed = 0
    for target in args.targets:
        report = replay(target)
        report["name"] = target.name if target.is_dir() else target.parent.name
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        failed += report.get("status") != "ok"
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
