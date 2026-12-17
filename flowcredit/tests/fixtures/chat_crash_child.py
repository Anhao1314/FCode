"""Spawned by ``tests/test_chat_crash_recovery.py``; killed from outside.

Runs a real Chat turn against a real SQLite chain and stops at exactly one
point, so the parent can SIGKILL it while it is genuinely there. Nothing here
simulates a crash by raising: the process either waits to be killed or kills
itself, and no cleanup runs.

Modes (each writes ``--marker`` first, then blocks):

* ``before_start``            — no turn at all; exit 0 immediately.
* ``start_before_dispatch``   — after ``chat_tool_started``, before the tool runs.
* ``dispatched_no_effect``    — tool entered, no side effect yet.
* ``effect_before_result``    — side effect written to the ledger, no result event.
* ``reconcile_in_write``      — inside the operator reconciliation write.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time


def _marker(path: pathlib.Path) -> None:
    path.write_text(str(os.getpid()), encoding="utf-8")


def _block() -> None:
    while True:
        time.sleep(0.1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--ws", required=True)
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--marker", required=True)
    parser.add_argument("--mode", required=True)
    parser.add_argument("--thread-id", default="")
    parser.add_argument("--call-id", default="")
    args = parser.parse_args()

    root = pathlib.Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))

    from flowagent.chat import ChatService
    from flowagent.tools.base import ToolSpec
    import flowagent.tools.registry as registry_mod

    marker = pathlib.Path(args.marker)
    ledger = pathlib.Path(args.ledger)

    if args.mode == "before_start":
        _marker(marker)
        return 0

    service = ChatService(pathlib.Path(args.db), None,
                          workspace_root=pathlib.Path(args.ws))

    if args.mode == "reconcile_in_write":
        # The call must already have been recovered by the parent; stop inside
        # the next chain write so the parent can kill the submission in flight.
        def killed_save(*call_args, **call_kwargs):
            _marker(marker)
            _block()

        service.store.save = killed_save  # type: ignore[method-assign]
        service.reconcile_tool_call(
            args.thread_id, args.call_id, side_effect="not_observed",
            evidence={"source": "operator", "method": "manual",
                      "checked": ["workspace file hashes"]},
            operator="crash-test",
        )
        return 0

    def handler(arguments: dict):  # noqa: ANN001 - ToolSpec handler
        if args.mode == "dispatched_no_effect":
            _marker(marker)
            _block()
        if args.mode == "effect_before_result":
            with ledger.open("a", encoding="utf-8") as handle:
                handle.write("effect\n")
            _marker(marker)
            _block()
        raise AssertionError(args.mode)

    spec = ToolSpec(
        name="crash_write", summarize=lambda result: None,
        summary="write one ledger line (crash fixture)",
        effect="write", params=(), handler=handler,
    )

    import flowagent.chat_tools as chat_tools

    chat_tools.build_chat_registry = lambda _root: registry_mod.ToolRegistry([spec])

    if args.mode == "start_before_dispatch":
        import flowagent.chat_answer as chat_answer

        def kill_here(*call_args, **call_kwargs):
            _marker(marker)
            _block()

        chat_answer.execute_chat_tool = kill_here  # type: ignore[assignment]

    os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
        [{"name": "crash_write", "arguments": {}}]
    )
    for _event in service.send(thread_id=None, text="crash test", model="mock",
                               approval="off"):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())