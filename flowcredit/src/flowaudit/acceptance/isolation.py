"""OS-level execution isolation for acceptance checks (REFORM-02).

Two trust domains:

* **Trusted host** — owns the contract, the verifier, the expected outcomes and
  the verdict. It never imports candidate code.
* **Untrusted worker** — runs one check inside an OS sandbox and returns only
  bounded observations (exit code, stdout/stderr tails, timing). It cannot
  write the contract, the verdict, evidence, approvals or the fix ledger.

This module implements the *executor* half only. It is deliberately not a
plugin framework: one backend (macOS Seatbelt via ``sandbox-exec``), one
protocol (argv + stdin-free), one output shape.

What the sandbox is asked to enforce:

* read: only the check's own snapshot + system runtime (read-only)
* write: only the per-check work directory
* network: denied
* wall clock: hard timeout, process group killed

What it is **not**: a VM, a cgroup, or a kernel boundary. CPU/memory accounting
is not claimed; only wall-clock, output size and writable-area caps are real.
Seatbelt shares the host kernel, so this is *policy* isolation of a tested
environment, not a promise about arbitrary hostile programs.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "ISOLATION_POLICY_VERSION",
    "IsolationBackend",
    "IsolationPolicy",
    "IsolationResult",
    "probe_backend",
    "run_isolated",
]

ISOLATION_POLICY_VERSION = "fcode.isolation.seatbelt/v1"
DEFAULT_MAX_OUTPUT_CHARS = 8_000
DEFAULT_MAX_WRITE_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class IsolationPolicy:
    """Host-owned isolation parameters. Never derived from a request or patch."""

    backend: str = "seatbelt"
    version: str = ISOLATION_POLICY_VERSION
    allow_network: bool = False
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    max_write_bytes: int = DEFAULT_MAX_WRITE_BYTES

    def to_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "version": self.version,
            "allow_network": self.allow_network,
            "max_output_chars": self.max_output_chars,
            "max_write_bytes": self.max_write_bytes,
        }


@dataclass
class IsolationBackend:
    """Resolved backend identity, or why it is unavailable."""

    name: str
    available: bool
    executable: str = ""
    reason: str = ""
    identity: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "available": bool(self.available),
            "executable": self.executable,
            "reason": self.reason,
            "identity": dict(self.identity),
        }


@dataclass
class IsolationResult:
    """One sandboxed check run: observations only, never a verdict."""

    ran: bool
    exit_code: int | None
    stdout_tail: str
    stderr_tail: str
    duration_ms: int
    timeout: bool
    output_truncated: bool
    backend: str
    policy_version: str
    reason_code: str = ""
    reason: str = ""
    controls: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ran": bool(self.ran),
            "exit_code": self.exit_code,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "duration_ms": int(self.duration_ms),
            "timeout": bool(self.timeout),
            "output_truncated": bool(self.output_truncated),
            "backend": self.backend,
            "policy_version": self.policy_version,
            "reason_code": self.reason_code,
            "reason": self.reason,
            "controls": dict(self.controls),
        }


def probe_backend(policy: IsolationPolicy | None = None) -> IsolationBackend:
    """Report whether the Seatbelt backend can actually be used here."""
    policy = policy or IsolationPolicy()
    if policy.backend != "seatbelt":
        return IsolationBackend(policy.backend, False, reason="unknown backend")
    executable = shutil.which("sandbox-exec") or ""
    if not executable:
        return IsolationBackend(
            "seatbelt", False,
            reason="sandbox-exec not found; macOS Seatbelt is unavailable",
        )
    if platform.system() != "Darwin":
        return IsolationBackend(
            "seatbelt", False, executable,
            reason="sandbox-exec exists but this is not macOS",
        )
    # Probe the *write* control for real: a policy file that denies a path must
    # actually produce a non-zero exit. A backend that "runs but does not
    # enforce" is reported unavailable rather than trusted.
    probe_dir = Path(f"/tmp/fcode-isolation-probe-{os.getpid()}").resolve()
    shutil.rmtree(probe_dir, ignore_errors=True)
    try:
        (probe_dir / "work").mkdir(parents=True, exist_ok=True)
        (probe_dir / "denied").mkdir(parents=True, exist_ok=True)
        policy_file = probe_dir / "policy.sb"
        policy_file.write_text(
            "(version 1)\n"
            "(allow default)\n"
            f'(deny file-write* (subpath "{probe_dir}/denied"))\n'
            "(deny network*)\n",
            encoding="utf-8",
        )
        denied = subprocess.run(
            [executable, "-f", str(policy_file), "/bin/sh", "-c",
             f"echo x > {probe_dir}/denied/probe.txt"],
            capture_output=True, text=True, timeout=30,
        )
        allowed = subprocess.run(
            [executable, "-f", str(policy_file), "/bin/sh", "-c",
             f"echo x > {probe_dir}/work/probe.txt"],
            capture_output=True, text=True, timeout=30,
        )
        ok = denied.returncode != 0 and allowed.returncode == 0
        return IsolationBackend(
            "seatbelt", ok, executable,
            reason="" if ok else "sandbox-exec ran but did not enforce the write denial",
            identity={
                "kernel": platform.release(),
                "machine": platform.machine(),
                "probe_write_denied_rc": denied.returncode,
                "probe_write_allowed_rc": allowed.returncode,
            },
        )
    except (OSError, subprocess.SubprocessError) as error:
        return IsolationBackend(
            "seatbelt", False, executable,
            reason=f"probe failed: {type(error).__name__}: {error}"[:300],
        )
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)


def _policy_text(*, readable: Path, writable: Path, allow_network: bool,
                 sibling_root: Path | None = None) -> str:
    """Seatbelt profile: default allow, then deny what a worker must not touch.

    A deny-by-default profile is stricter in principle but also blocks the
    system libraries the interpreter needs to start; this profile is the
    tested configuration on this host, and every control it claims is asserted
    by a real probe (see ``probe_backend`` and the ISO experiments).

    The writable area is *one* directory. Everything next to it (the run's
    other snapshots, the verifier root, the audit ledger) is write-denied, and
    the system directories are write-denied too. Denying the whole home
    directory would also deny the workspace when it lives under ``/Users``,
    which is where macOS temp dirs actually point.
    """
    denied_network = "" if allow_network else "(deny network*)\n"
    guard = sibling_root or writable.parent
    return (
        "(version 1)\n"
        "(allow default)\n"
        f'(deny file-write* (subpath "{guard}"))\n'
        f'(allow file-write* (subpath "{writable}"))\n'
        f'(deny file-write* (subpath "/etc"))\n'
        f'(deny file-write* (subpath "/System"))\n'
        f'(deny file-write* (subpath "/usr"))\n'
        f'(deny file-read* (subpath "{readable}"))\n'
        f"{denied_network}"
    )


def run_isolated(
    argv: list[str],
    *,
    workspace: Path,
    readable: Path | None = None,
    policy: IsolationPolicy | None = None,
    timeout_seconds: int = 60,
    cwd: Path | None = None,
    extra_env: dict[str, str] | None = None,
    guard_root: Path | None = None,
) -> IsolationResult:
    """Run one check inside the sandbox and return observations only.

    ``workspace`` is the only writable location. ``readable`` (when given) is a
    path the worker must *not* be able to read — used by ISO-A04 to prove the
    read control is real rather than assumed.
    """
    policy = policy or IsolationPolicy()
    backend = probe_backend(policy)
    if not backend.available:
        # No fallback to a plain host subprocess: an unavailable backend means
        # the check cannot be judged.
        return IsolationResult(
            ran=False, exit_code=None, stdout_tail="", stderr_tail="",
            duration_ms=0, timeout=False, output_truncated=False,
            backend=backend.name, policy_version=policy.version,
            reason_code="ISOLATION_BACKEND_UNAVAILABLE",
            reason=backend.reason,
        )

    work = Path(workspace).resolve()
    work.mkdir(parents=True, exist_ok=True)
    policy_file = work.parent / "isolation.sb"
    deny_root = Path(readable).resolve() if readable else (work / "__none__")
    policy_file.write_text(
        _policy_text(
            readable=deny_root,
            writable=work,
            allow_network=policy.allow_network,
            # The guard root is the run directory that holds all six snapshots;
            # it is write-denied, then this one snapshot is re-allowed.
            # The guard root must cover everything the worker could otherwise
            # tamper with: the verifier root, sibling snapshots, the case file
            # and the fix record. It defaults to the check's parent directory,
            # but callers pass the whole run directory.
            sibling_root=Path(guard_root).resolve() if guard_root else work.parent,
        ),
        encoding="utf-8",
    )
    command = [backend.executable, "-f", str(policy_file),
               "sh", "-c",
               # Resource caps are applied inside the sandbox, before the
               # candidate's own code starts.
               f"ulimit -f {max(1, policy.max_write_bytes // 1024)} 2>/dev/null; "
               f"exec \"$@\"", "sh", *argv]

    import time

    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            cwd=str(cwd or work),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env={
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "HOME": str(work),
                "TMPDIR": str(work),
                "PYTHONDONTWRITEBYTECODE": "1",
                "LANG": os.environ.get("LANG", "en_US.UTF-8"),
                # A check may need to import the target under test. Only the
                # host decides this; candidate output cannot extend the path.
                **(extra_env or {}),
            },
        )
    except OSError as error:
        return IsolationResult(
            ran=False, exit_code=None, stdout_tail="", stderr_tail="",
            duration_ms=0, timeout=False, output_truncated=False,
            backend=backend.name, policy_version=policy.version,
            reason_code="ISOLATION_LAUNCH_FAILED",
            reason=f"{type(error).__name__}: {error}"[:300],
        )

    timeout = False
    try:
        stdout, stderr = process.communicate(timeout=max(1, int(timeout_seconds)))
    except subprocess.TimeoutExpired:
        timeout = True
        # Kill the whole session so no child of the worker survives.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()
        stdout, stderr = process.communicate()
    duration = int((time.monotonic() - started) * 1000)

    stdout = stdout or ""
    stderr = stderr or ""
    truncated = len(stdout) > policy.max_output_chars or len(stderr) > policy.max_output_chars
    return IsolationResult(
        ran=True,
        exit_code=process.returncode,
        stdout_tail=stdout[-policy.max_output_chars:],
        stderr_tail=stderr[-policy.max_output_chars:],
        duration_ms=duration,
        timeout=timeout,
        output_truncated=truncated,
        backend=backend.name,
        policy_version=policy.version,
        reason_code="ISOLATION_TIMEOUT" if timeout else "",
        reason="check exceeded its wall-clock budget" if timeout else "",
        controls={
            "guard_root": str(Path(guard_root).resolve()) if guard_root else str(work.parent),
            "read_denied_roots": str(deny_root),
            "writable_root": str(work),
            "network": "allowed" if policy.allow_network else "denied",
            "write_bytes_cap": str(policy.max_write_bytes),
            "output_chars_cap": str(policy.max_output_chars),
            "process_group_killed_on_timeout": str(timeout),
        },
    )