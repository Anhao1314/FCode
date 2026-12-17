"""A terminal whose *state* persists between calls — not its process.

Every call starts a fresh ``bash`` in its own process group and session. What
survives the call is what the shell exported and where it ended up: the
command runs in the main shell, then the shell reports the exit status,
``$PWD`` and its whole environment (``env -0``) on a private channel, and the
next call is launched from exactly that.

Why not one long-lived bash, the way a person uses a terminal? Because a
single process cannot give a per-command deadline. Its stdout was read with a
blocking ``readline()``: a command that printed nothing blocked past the
deadline, and a timed-out command could not be killed without killing the
shell that carried the state. Measured on that design — ``sleep 6`` with a
2-second timeout returned after 6.01 seconds with exit code 0 and no timeout,
and the output a first command left behind was returned as the second
command's output.

What follows from one-process-per-command, stated rather than hidden:

* an exit code is the process's own, never parsed out of its output;
* a command that reads stdin gets EOF (stdin is /dev/null) instead of
  swallowing the next command;
* a timeout stops the command's whole process group and the session keeps
  working; the timed-out command leaves no state behind;
* only exported variables persist (``export X=1``). Shell-local variables,
  functions and aliases die with the call.

Background jobs are the honest form of "this outlives the call":
:meth:`PersistentShell.run_background` starts the command in its own session
with its output in a log file beside the workspace, and
:meth:`PersistentShell.job_status` / :meth:`PersistentShell.job_kill` inspect
and stop it. Nothing a foreground call left running outlives :meth:`close`.
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import weakref
from pathlib import Path
from typing import Any

from ...core.contracts import AgentError
from .exec import (
    DEFAULT_TIMEOUT_SECONDS,
    JOB_MAX_SECONDS,
    KILL_GRACE_SECONDS,
    MAX_TIMEOUT_SECONDS,
    OUTPUT_HEAD_BYTES,
    OUTPUT_TAIL_BYTES,
    Drain,
    build_launch,
    decode,
    exit_code_of,
    jail_available,
    kill_group,
    read_until,
    stop,
    tail_of_file,
)

__all__ = ["PersistentShell", "JOB_OUTPUT_CHARS", "JOB_WAIT_MAX_SECONDS", "MAX_COMMAND_CHARS", "MAX_JOBS"]

MAX_COMMAND_CHARS = 20_000
MAX_JOBS = 4
JOB_OUTPUT_CHARS = 8_000
#: Longest a single ``job_status`` call may block waiting for a job.
JOB_WAIT_MAX_SECONDS = 300.0

_BASH = "/bin/bash"
#: The command itself runs with the state fd closed, so no child it starts
#: can hold the completion channel open; the shell writes the record there
#: afterwards. The fd number is baked into the script per call: ``os.pipe()``
#: hands out whatever number is free, and bash addresses fds by number.
_FOREGROUND_SCRIPT = (
    "{{\n{command}\n}} {state_fd}>&-\n"
    "__fcode_rc=$?\n"
    "printf '%s\\0' \"$__fcode_rc\" >&{state_fd}\n"
    "env -0 >&{state_fd}\n"
    "exit \"$__fcode_rc\"\n"
)
_BACKGROUND_SCRIPT = "{{\n{command}\n}}\nexit $?\n"
#: The state record is small; anything past this is not kept.
_STATE_BYTES = 256 * 1024
#: Once the shell has exited, anything still on stdout is buffered output or
#: an orphan the command left behind. This is how long buffered output gets.
_QUIET_SECONDS = 0.25
#: ``finished`` depends on the process exiting, which is not an fd event.
_POLL_SECONDS = 0.05
#: A job runs unattended; its log must not fill the disk.
_JOB_LOG_CAP_BYTES = 4 * 1024 * 1024
_JOB_LOG_KEEP_BYTES = 1024 * 1024


def _abandon(jobs: dict[str, dict[str, Any]], lingering: set[int]) -> None:
    """Last resort: the shell was dropped without ``close()``."""
    for job in list(jobs.values()):
        if job["process"].poll() is None:
            kill_group(job["process"])
    for pgid in list(lingering):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass


def _parse_state(data: bytes) -> tuple[int | None, dict[str, str] | None]:
    """``rc\\0NAME=value\\0…`` → ``(rc, environment)``.

    ``(None, None)`` when no record arrived — the command ended the shell
    itself (``exit 3``), replaced it (``exec …``) or was not valid bash.
    """
    if not data:
        return None, None
    parts = data.split(b"\0")
    try:
        rc = int(parts[0])
    except (ValueError, IndexError):
        return None, None
    env: dict[str, str] = {}
    for item in parts[1:]:
        name, sep, value = item.partition(b"=")
        if sep and name:
            env[name.decode("utf-8", errors="replace")] = value.decode("utf-8", errors="replace")
    if not env:
        return rc, None
    return rc, env


class PersistentShell:
    """A shell session whose exported state is carried from call to call.

    Thread safety: ``execute`` is called serially by the run thread (the loop
    does not run tools in parallel) and holds ``_lock`` for its whole
    duration, so a second caller waits rather than interleaving. Job calls
    use ``_jobs_lock`` only and never wait on a running command.

    ``jail`` defaults to whatever the host can enforce: confined wherever an
    OS-level sandbox exists, open elsewhere. A caller that needs one or the
    other says so explicitly; nothing here guesses.
    """

    def __init__(self, cwd: Path, *, jail: bool | None = None, log_dir: Path | None = None) -> None:
        self.cwd = Path(cwd)
        self.cwd.mkdir(parents=True, exist_ok=True)
        self.jail = jail_available() if jail is None else bool(jail)
        self.log_dir = Path(log_dir) if log_dir is not None else self.cwd.parent / "terminal-jobs"
        self._lock = threading.RLock()
        self._jobs_lock = threading.RLock()
        self._call_count = 0
        self._env: dict[str, str] | None = None
        self._pwd: str | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        #: Process groups a foreground command left running without a writer.
        self._lingering: set[int] = set()
        self._closed = False
        self._finalizer = weakref.finalize(self, _abandon, self._jobs, self._lingering)

    # -------------------------------------------------------------- foreground

    def execute(self, command: str, *, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Run one command to completion and return what it did."""
        command = self._validate(command)
        timeout = float(timeout)
        if not 0 < timeout <= MAX_TIMEOUT_SECONDS:
            raise AgentError(
                "TERMINAL_TIMEOUT_INVALID",
                f"timeout must be greater than 0 and at most {MAX_TIMEOUT_SECONDS} seconds",
            )
        with self._lock:
            self._ensure_open()
            self._call_count += 1
            return self._foreground(command, timeout)

    def _validate(self, command: Any) -> str:
        command = str(command or "").strip()
        if not command:
            raise AgentError("TERMINAL_CMD_EMPTY", "command must not be empty")
        if "\x00" in command:
            raise AgentError("TERMINAL_CMD_INVALID", "command must not contain NUL bytes")
        if len(command) > MAX_COMMAND_CHARS:
            raise AgentError(
                "TERMINAL_CMD_TOO_LONG",
                f"command must be at most {MAX_COMMAND_CHARS} chars",
            )
        return command

    def _ensure_open(self) -> None:
        if self._closed:
            raise AgentError("TERMINAL_CLOSED", "this terminal session was closed")

    def _cwd_now(self) -> Path:
        if self._pwd and Path(self._pwd).is_dir():
            return Path(self._pwd)
        # The directory a previous command cd'd into is gone; start over at
        # the workspace root rather than failing every later call.
        self._pwd = None
        return self.cwd

    def _launch(self, argv: list[str]):
        return build_launch(argv, self.cwd, jail=self.jail, env=self._env)

    def _start(
        self, script: str, *, cwd: Path, pass_fds: tuple[int, ...] = (), stdout: Any = subprocess.PIPE,
    ) -> tuple[subprocess.Popen, Any]:
        """Launch one bash for ``script``; returns the process and its launch facts."""
        launch = self._launch([_BASH, "--noprofile", "--norc", "-c", script])
        try:
            process = subprocess.Popen(
                list(launch.argv),
                cwd=str(cwd),
                env=launch.env,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # own process group → stoppable on timeout
                pass_fds=pass_fds,
            )
        except OSError as error:
            raise AgentError("TERMINAL_DEAD", f"cannot start the shell: {error}") from error
        return process, launch

    def _foreground(self, command: str, timeout: float) -> dict[str, Any]:
        read_fd, write_fd = os.pipe()
        try:
            process, launch = self._start(
                _FOREGROUND_SCRIPT.format(command=command, state_fd=write_fd),
                cwd=self._cwd_now(),
                pass_fds=(write_fd,),
            )
        finally:
            os.close(write_fd)
        assert process.stdout is not None
        output = Drain(OUTPUT_HEAD_BYTES, OUTPUT_TAIL_BYTES)
        state = Drain(_STATE_BYTES)
        started = time.monotonic()
        try:
            outcome = read_until(
                {process.stdout.fileno(): output, read_fd: state},
                timeout=timeout,
                finished=lambda: process.poll() is not None,
                quiet=_QUIET_SECONDS,
                poll=_POLL_SECONDS,
            )
            if outcome == "timeout":
                code = stop(process, interrupt=True, grace=2.0)
                raise AgentError(
                    "TERMINAL_TIMEOUT",
                    f"command did not finish within {timeout:g}s; its process group was stopped — "
                    "outcome unknown, not re-run",
                    details={"outcome": "unknown", "exit_code": code, "seconds": timeout},
                )
            code = stop(process)
        finally:
            # Closing our end is what stops an orphan the command left behind:
            # its next write fails. One that never writes is killed on close().
            try:
                process.stdout.close()
            except OSError:
                pass
            os.close(read_fd)

        rc, env = _parse_state(state.data()[0])
        if rc is None:
            rc = exit_code_of(code)
        if env is not None:
            self._env = env
            self._pwd = env.get("PWD") or None
        if not output.eof:
            self._lingering.add(process.pid)
        data, truncated = output.data()
        return {
            "output": decode(data),
            "exit_code": rc,
            "call_count": self._call_count,
            "truncated": truncated,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "jailed": launch.jailed,
            "job_id": None,
            "log_path": None,
        }

    # -------------------------------------------------------------- background

    def run_background(self, command: str, *, max_seconds: float = JOB_MAX_SECONDS) -> dict[str, Any]:
        """Start a command that outlives the call; returns its job id and log."""
        command = self._validate(command)
        with self._jobs_lock:
            live = [job for job in self._jobs.values() if job["process"].poll() is None]
            if len(live) >= MAX_JOBS:
                raise AgentError(
                    "JOB_LIMIT",
                    f"at most {MAX_JOBS} background jobs run at once; "
                    "stop one with job_control(action=\"kill\")",
                )
            with self._lock:
                self._ensure_open()
                self._call_count += 1
                number = self._call_count
                cwd = self._cwd_now()
            job_id = f"job-{number}"
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / f"{job_id}.log"
            with log_path.open("ab") as handle:
                process, launch = self._start(
                    _BACKGROUND_SCRIPT.format(command=command), cwd=cwd, stdout=handle,
                )
            self._jobs[job_id] = {
                "process": process,
                "log": log_path,
                "command": command,
                "started": time.monotonic(),
                "max_seconds": float(max_seconds),
                "end_status": None,
                "exit_code": None,
                "jailed": launch.jailed,
            }
            return {"job_id": job_id, "log_path": str(log_path), "jailed": launch.jailed}

    def job_status(self, job_id: str, *, wait_seconds: float = 0.0) -> dict[str, Any]:
        """Inspect a job, optionally blocking until it finishes or ``wait_seconds`` pass."""
        wait_seconds = max(0.0, min(float(wait_seconds or 0.0), JOB_WAIT_MAX_SECONDS))
        end = time.monotonic() + wait_seconds
        with self._jobs_lock:
            job = self._job(job_id)
            state = self._job_state(job)
        while not state["finished"] and time.monotonic() < end:
            time.sleep(min(0.2, max(0.01, end - time.monotonic())))
            with self._jobs_lock:
                state = self._job_state(job)
        return state

    def job_kill(self, job_id: str) -> dict[str, Any]:
        """Stop a job's whole process group; a job that already ended is reported as it ended."""
        with self._jobs_lock:
            job = self._job(job_id)
            if job["process"].poll() is None:
                stop(job["process"])
                job["end_status"] = "killed"
                job["exit_code"] = exit_code_of(job["process"].returncode)
            return self._job_state(job)

    def _job(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(str(job_id or ""))
        if job is None:
            raise AgentError("JOB_UNKNOWN", f"no background job {job_id!r} in this session")
        return job

    def _job_state(self, job: dict[str, Any]) -> dict[str, Any]:
        process: subprocess.Popen = job["process"]
        code = process.poll()
        if code is not None and job["end_status"] is None:
            job["end_status"] = "succeeded" if code == 0 else "failed"
            job["exit_code"] = exit_code_of(code)
        elif code is None and time.monotonic() - job["started"] > job["max_seconds"]:
            job["exit_code"] = exit_code_of(stop(process))
            job["end_status"] = "timed_out"
        self._trim_log(job["log"])
        log = tail_of_file(job["log"], chars=JOB_OUTPUT_CHARS)
        return {
            "job_id": next(name for name, item in self._jobs.items() if item is job),
            "status": job["end_status"] or "running",
            "finished": job["end_status"] is not None,
            "exit_code": job["exit_code"],
            "output": log["tail"],
            "truncated": log["truncated"],
            "running_for_ms": int((time.monotonic() - job["started"]) * 1000),
            "command": job["command"],
        }

    @staticmethod
    def _trim_log(path: Path) -> None:
        try:
            if path.stat().st_size <= _JOB_LOG_CAP_BYTES:
                return
            with path.open("r+b") as stream:
                stream.seek(-_JOB_LOG_KEEP_BYTES, os.SEEK_END)
                kept = stream.read()
                stream.seek(0)
                stream.write(kept)
                stream.truncate()
        except OSError:
            pass  # a log that cannot be read or cut is reported empty, never fatal

    # ---------------------------------------------------------------- lifetime

    def close(self) -> None:
        """Stop every job and everything a foreground command left running. Idempotent."""
        with self._jobs_lock:
            self._closed = True
            for job in self._jobs.values():
                if job["process"].poll() is None:
                    job["exit_code"] = exit_code_of(stop(job["process"]))
                    job["end_status"] = job["end_status"] or "killed"
            for pgid in list(self._lingering):
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass  # nothing left in the group
            self._lingering.clear()
        self._finalizer.detach()

    @property
    def alive(self) -> bool:
        """Whether the session still accepts commands."""
        return not self._closed

    @property
    def calls(self) -> int:
        """Commands started in this session, foreground and background alike."""
        return self._call_count
