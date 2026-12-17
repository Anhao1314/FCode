"""CLI: python -m flowagent.evolution {demo,status,verify}."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .lab import EvolutionLab

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ROOT = PROJECT_ROOT / "work" / "evolution"


def _lab(args: argparse.Namespace) -> EvolutionLab:
    return EvolutionLab(args.root)


def run_demo(args: argparse.Namespace) -> int:
    lab = _lab(args)
    result = lab.demo()
    baseline = result["baseline_report"]["summary"]
    print(f"baseline: goal {baseline['goal_success']}/{baseline['runs']} · "
          f"hidden {baseline['hidden_pass']}/{baseline['runs']} · "
          f"cost {baseline['cost_microusd']} µUSD")
    print("clusters: " + (", ".join(
        f"{item['signature']}={len(item['task_ids'])}" for item in result["clusters"]
    ) or "none"))
    for item in result["receipts"]:
        payload = item["record"]["payload"]
        selection = payload["selection"]
        arena = payload.get("candidate_arena") or {}
        print(
            f"{payload['candidate']['genome_id']}: {selection['decision']}"
            f" · goal {arena.get('goal_success', '—')}/{arena.get('runs', '—')}"
            f" · {selection['reasons'][0]}"
        )
    promoted = result["promoted"]
    if promoted:
        genome = promoted["active"]
        print(f"active: {genome['genome_id']} · {genome['sha256'][:12]}")
    else:
        print("active: baseline (no candidate passed)")
    status = result["status"]
    print(f"ledger: {'ok' if status['ledger']['ok'] else 'BROKEN'} · "
          f"{status['ledger']['count']} records")
    print(f"artifacts: {result['artifacts']['root']}")
    return 0 if promoted else 1


def run_status(args: argparse.Namespace) -> int:
    status = _lab(args).status()
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
    else:
        active = status["active"]
        print(f"active: {active['genome_id']} · {active['sha256'][:12]}")
        print(f"ledger: {'ok' if status['ledger']['ok'] else 'BROKEN'} · "
              f"{status['ledger']['count']} records · {status['ledger']['path']}")
        for receipt in status["receipts"]:
            print(f"  {receipt['candidate']['genome_id']}: "
                  f"{receipt['selection']['decision']} · {receipt['created_at']}")
        for promotion in status["promotions"]:
            print(f"  promote → {str(promotion['to'])[:12]} · {promotion['at']}")
    return 0 if status["ledger"]["ok"] else 1


def run_verify(args: argparse.Namespace) -> int:
    status = _lab(args).status()
    ledger = status["ledger"]
    print(json.dumps(ledger, ensure_ascii=False, indent=2))
    return 0 if ledger["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FCode Evolution Lab (M1)")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="run the deterministic evolution demo")
    demo.add_argument("--root", default=str(DEFAULT_ROOT))
    demo.set_defaults(func=run_demo)

    status = sub.add_parser("status", help="show active genome and ledger")
    status.add_argument("--root", default=str(DEFAULT_ROOT))
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=run_status)

    verify = sub.add_parser("verify", help="verify the evolution ledger")
    verify.add_argument("--root", default=str(DEFAULT_ROOT))
    verify.set_defaults(func=run_verify)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
