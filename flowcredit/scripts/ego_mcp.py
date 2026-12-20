#!/usr/bin/env python3
"""Run the ego lite MCP adapter from a source checkout."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flowagent.tools.mcp.ego_server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
