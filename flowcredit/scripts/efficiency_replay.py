#!/usr/bin/env python3
"""Replay a finished run's efficiency from its event chain, read-only.

Takes run directories (``<run>/task.sqlite``), task stores or ``events.json``
exports and prints one JSON report per input. A store is copied to a temporary
folder before it is opened, so an evidence file is never written to, not even
for its WAL sidecar.

    python3 scripts/efficiency_replay.py work/.../run-20261210-160946-6ede
"""

from __future__ import annotations

import argparse
import json
import pathlib
import shutil
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from flowagent.runtime.progress import efficiency_report, run_efficiency  # noqa: E402


def replay(target: pathlib.Path) -> dict:
    store = target / "task.sqlite" if target.is_dir() else target
    export = target / "events.json" if target.is_dir() else target
    if store.is_file() and store.suffix == ".sqlite":
        with tempfile.TemporaryDirectory(prefix="efficiency-replay-") as tmp:
            copy = pathlib.Path(tmp) / store.name
            shutil.copy2(store, copy)
            for suffix in ("-wal", "-shm"):
                sidecar = pathlib.Path(str(store) + suffix)
                if sidecar.is_file():
                    shutil.copy2(sidecar, pathlib.Path(str(copy) + suffix))
            return run_efficiency(copy)
    if export.is_file():
        events = json.loads(export.read_text(encoding="utf-8"))
        if isinstance(events, dict):
            events = events.get("events") or []
        return efficiency_report(events)
    return {"status": "unavailable", "reason": f"{target} is neither a task store nor an events export"}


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
