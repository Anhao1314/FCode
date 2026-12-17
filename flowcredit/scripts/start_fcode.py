"""Start the local FCode product from this checkout, keeping state separate."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import socket
import sys

CORE = Path(__file__).resolve().parents[1]


def default_state(core: Path) -> Path:
    prior = core / "work/project-convergence-01/state/preview"
    return prior if (prior / "chat.sqlite").is_file() else core / "work/local-state"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8683)
    parser.add_argument("--state-dir", type=Path, default=default_state(CORE))
    args = parser.parse_args()
    if sys.version_info < (3, 11):
        parser.error("FCode requires Python 3.11+")
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", args.port))
        except OSError as error:
            parser.error(f"cannot bind local port {args.port}: {error}")
    state = args.state_dir.expanduser().resolve()
    viewer = CORE / "viewer"
    if state.is_relative_to(viewer):
        parser.error("state must be outside the static viewer directory")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        import fcntl
        # Keep the exclusive lock through exec, releasing it on server exit.
        lock = (state / ".fcode.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("FCode is already using this state directory")
        os.set_inheritable(lock.fileno(), True)
    os.environ.update(
        FCODE_RUNS_DIR=str(state / "runs"),
        FCODE_CONFIG_DIR=str(state / "config"),
        FCODE_AUDIT_DIR=str(state / "audit"),
        FCODE_MEMORY_DB=str(state / "memory/cases.sqlite"),
        FCODE_EVOLUTION_DIR=str(state / "evolution"),
        FCODE_SKIP_LEGACY_CONFIG_MIGRATION="1",
    )
    os.chdir(viewer)
    os.execv(sys.executable, [
        sys.executable, "-B", "-u", str(viewer / "server.py"),
        "--repo", str(CORE.parent), "--runtime-root", str(CORE / "src"),
        "--host", "127.0.0.1", "--port", str(args.port), "--pace", "0",
    ])


if __name__ == "__main__":
    main()
