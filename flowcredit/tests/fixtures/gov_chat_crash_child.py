"""Spawned by ``tests/test_gov_chat_crash_recovery.py``; killed from outside.

A real ``GovChatService`` turn: the governance chat's own loop and chain, with
the JIT toolset replaced by one crashing tool (the same seam the Chat fixture
uses). The process appends one ledger line, then blocks so the parent can
SIGKILL it between the tool's side effect and its result event.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
import time


def main() -> int:
    db = pathlib.Path(sys.argv[1])
    ledger = pathlib.Path(sys.argv[2])
    marker = pathlib.Path(sys.argv[3])

    root = pathlib.Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))
    sys.path.insert(0, str(root / "viewer"))

    import gov_chat
    from flowagent.tools.base import ToolSpec

    def handler(arguments: dict):  # noqa: ANN001 - ToolSpec handler
        with ledger.open("a", encoding="utf-8") as handle:
            handle.write("effect\n")
        marker.write_text(str(os.getpid()), encoding="utf-8")
        while True:
            time.sleep(0.1)

    spec = ToolSpec(
        name="gov_crash_write", summarize=lambda result: None,
        summary="write one ledger line (governance crash fixture)",
        effect="read", params=(), handler=handler,
    )
    gov_chat._gov_tool_specs = lambda _service: [spec]

    service = gov_chat.GovChatService(db, None, None, policy_root=None)
    os.environ["FCODE_CHAT_MOCK_TOOLS"] = json.dumps(
        [{"name": "gov_crash_write", "arguments": {}}]
    )
    for _event in service.send(thread_id=None, text="治理崩溃测试", model="mock",
                               approval="off"):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())