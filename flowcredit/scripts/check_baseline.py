"""Compare this checkout with an optional Git ref, remote main and local FCode."""
from __future__ import annotations

import argparse
import http.client
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def git(*args: str) -> str:
    return subprocess.check_output(
        ["git", "--no-optional-locks", *args], cwd=ROOT, timeout=30, text=True
    ).strip()


def server_identity(port: int) -> dict:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"health returned HTTP {response.status}")
        health = json.loads(response.read(512 * 1024))
    finally:
        conn.close()
    if not health.get("live") or not health.get("ok"):
        raise ValueError("runtime unavailable")
    return health["identity"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", help="require HEAD to match this tag or commit")
    parser.add_argument("--remote", action="store_true", help="check origin/main over the network")
    parser.add_argument("--port", type=int, help="compare the running server on loopback")
    args = parser.parse_args()
    head = git("rev-parse", "HEAD")
    branch = git("branch", "--show-current")
    dirty = git("status", "--porcelain", "--untracked-files=all").splitlines()
    report = dict(head=head, branch=branch or "detached", changes=len(dirty))
    checks = {"clean": not dirty}
    if args.ref:
        ref = git("rev-parse", "--verify", "--end-of-options", args.ref + "^{commit}")
        report["reference"] = ref
        checks["reference"] = ref == head
    if args.remote:
        remote = git("ls-remote", "--exit-code", "origin", "refs/heads/main").split()[0]
        report["remoteMain"] = remote
        checks["remoteMain"] = remote == head
    if args.port is not None:
        if not 1 <= args.port <= 65535:
            parser.error("invalid port")
        sys.path.insert(0, str(ROOT / "flowcredit" / "viewer"))
        from runtime_identity import build_identity

        live = server_identity(args.port)
        expected = build_identity(
            workspace_root=ROOT, runtime_root=ROOT / "flowcredit/src",
            frontend_root=ROOT / "flowcredit/viewer", runs_dir=ROOT / "runs",
            config_dir=ROOT / "config", loaded_modules=[],
        )
        report["runningBuild"] = live["build"]["id"]
        report["version"] = live["build"]["version"]
        checks["identity"] = live["status"] == "ok" and live["workspaceRoot"] == str(ROOT)
        for part in ("runtimeRoot", "serverRoot", "frontendRoot", "auditRuntime", "build"):
            checks[part] = bool(expected[part]["digest"]) and (
                live[part]["digest"] == expected[part]["digest"]
                and not expected[part].get("truncated") and not live[part].get("truncated")
            )
    print(json.dumps({**report, "checks": checks}, indent=2))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, http.client.HTTPException) as error:
        sys.exit(f"Baseline check incomplete: {error}")
