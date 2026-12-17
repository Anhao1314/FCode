"""Shared execution primitives for every command the general toolset launches.

``run_command``, the persistent ``terminal`` (foreground and background jobs)
and the declared verification command all do the same three things: launch a
process, read what it wrote until a deadline, and stop the whole process group
if it is still running then. Before this module each path carried its own copy
of that logic — and the persistent shell carried none. It read stdout with a
blocking ``readline()``, so a silent command sailed past its deadline and a
timed-out command kept running, its late output landing on whatever command
came next. Measured on that implementation: ``sleep 6`` with a 2-second
timeout returned after 6.01 seconds with exit code 0 and no timeout raised.

Two rules live here because they must be the same everywhere:

* **Output keeps both ends.** A test suite prints progress first and the
  failure summary last, and the model only ever sees the retained slice.
  Keeping just the head hid every failure line of a 6,983-character pytest
  log; the retained slice is now the first ``OUTPUT_HEAD_BYTES`` and the last
  ``OUTPUT_TAIL_BYTES``.
* **Host credentials never reach a command.** The environment is built by
  :func:`command_env` for every path, jailed or not, from an *allowlist*
  (:data:`ENV_ALLOWLIST`): PATH, locale, temp dirs, toolchain locators. It is
  not a copy of the host environment with known key names removed — a name the
  runtime has never heard of is left out too. A host whose tools need more
  names them explicitly (``FCODE_TOOL_ENV_ALLOW`` or ``envAllow`` in
  commands.json). The persistent shell still carries its *own* state from one
  command to the next (what a command exported stays exported).
* **A jailed shell cannot read the runtime's credentials.** Seatbelt denies
  reads under :func:`protected_read_paths` — the runtime's config directory
  and the user's standard credential stores — in addition to confining
  writes to the workspace. An allowlist of the environment plus a deny-list
  of known credential locations is defence in depth, **not** a sandbox
  boundary for file reads: ``run_command`` is unjailed by design (its model is
  the argv whitelist) and hosts without an OS sandbox get no read isolation.
"""

from __future__ import annotations

import os
import re
import selectors
import signal
import site
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from ...core.contracts import AgentError

__all__ = [
    "JOB_MAX_SECONDS",
    "KILL_GRACE_SECONDS",
    "MAX_OUTPUT_BYTES",
    "MAX_TIMEOUT_SECONDS",
    "DEFAULT_TIMEOUT_SECONDS",
    "OUTPUT_HEAD_BYTES",
    "OUTPUT_TAIL_BYTES",
    "Drain",
    "ENV_ALLOWLIST",
    "Launch",
    "build_launch",
    "command_env",
    "configure_env_allow",
    "jail_available",
    "kill_group",
    "protected_read_paths",
    "read_until",
    "seatbelt_profile",
    "stop",
]

#: A foreground command's deadline when the caller names none. Real test
#: suites and builds do not finish in the old 30 seconds.
DEFAULT_TIMEOUT_SECONDS = 120
#: The ceiling a caller may name. Beyond this a command belongs in the
#: background (``terminal(run_in_background=True)``), where it gets
#: ``JOB_MAX_SECONDS`` and does not hold the round open.
MAX_TIMEOUT_SECONDS = 900
#: Age at which a background job is stopped, whatever it is doing.
JOB_MAX_SECONDS = 30 * 60
#: Captured output is capped (and honestly marked truncated) so a chatty
#: command cannot blow up the observation, the event chain or the trace.
MAX_OUTPUT_BYTES = 64 * 1024
OUTPUT_HEAD_BYTES = 48 * 1024
OUTPUT_TAIL_BYTES = MAX_OUTPUT_BYTES - OUTPUT_HEAD_BYTES
#: On timeout the process group is killed; give the OS a beat to reap it.
KILL_GRACE_SECONDS = 3.0

_SANDBOX_EXEC = "/usr/bin/sandbox-exec"
#: Still stripped from every environment, including the persistent shell's own
#: captured state — defence in depth behind the allowlist, never the rule.
_PROVIDER_KEY_PREFIXES = ("KIMI_", "DEEPSEEK_", "OPENAI_", "ANTHROPIC_")

#: The only host variables a tool process starts from. Names, not patterns:
#: anything absent here does not pass, whatever it is called. Proxies, git
#: helpers, agent sockets, cloud and registry credentials are deliberately
#: absent — a host that needs one names it explicitly.
ENV_ALLOWLIST = (
    # process start-up and temp space
    "PATH", "HOME", "TMPDIR", "TMP", "TEMP", "TEMPDIR",
    # locale and encoding
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_COLLATE", "LC_MESSAGES", "LC_NUMERIC", "LC_TIME",
    # terminal shape
    "TERM", "COLORTERM", "NO_COLOR", "FORCE_COLOR", "CI",
    # identity that is not a credential
    "USER", "LOGNAME", "TZ",
    # trust anchors are paths, not secrets
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS", "NIX_SSL_CERT_FILE",
    # common non-credential runtime switches
    "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
    "NODE_PATH", "NODE_OPTIONS", "NODE_ENV", "NVM_DIR", "VIRTUAL_ENV", "CONDA_PREFIX",
    "JAVA_HOME", "GOPATH", "GOROOT", "DOTNET_ROOT", "ANDROID_HOME", "ANDROID_SDK_ROOT",
    # process start-up on Windows
    "SystemRoot", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE",
    "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMDATA",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    # macOS
    "__CF_USER_TEXT_ENCODING", "COMMAND_MODE",
)
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
#: ``envAllow`` from commands.json — set once by the host when it loads the file.
_configured_env_allow: tuple[str, ...] = ()
_CONFIG_EXT = re.compile(r"[,;\s]+")


def configure_env_allow(names: Iterable[str]) -> None:
    """Record the host's ``commands.json`` ``envAllow`` list (valid names only)."""
    global _configured_env_allow
    _configured_env_allow = tuple(
        dict.fromkeys(name for name in names if isinstance(name, str) and _ENV_NAME.match(name))
    )


def allowed_env_names() -> tuple[str, ...]:
    """The allowlist in force: built-in, plus what the host named explicitly."""
    extra = [item for item in _CONFIG_EXT.split(os.environ.get("FCODE_TOOL_ENV_ALLOW", "")) if item]
    return tuple(dict.fromkeys(ENV_ALLOWLIST + _configured_env_allow + tuple(
        name for name in extra if _ENV_NAME.match(name))))


def command_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a command runs in.

    ``base`` is ``None`` when a process tree starts (``run_command``, the
    first terminal command, background jobs): it begins from an *allowlist*
    of the host environment, never a copy of it. Plus the same git identity
    the sandbox's own commits use — so ``git commit`` through the terminal
    works on hosts with no global git config, and lands as the same author.

    The persistent shell passes the environment it captured after the previous
    command as ``base``: what that command exported stays exported (an
    ``unset`` stays unset), because that state is the shell's own, not the
    host's. Provider-key prefixes are stripped from it regardless.
    """
    if base is None:
        allowed = {name.upper() if os.name == "nt" else name for name in allowed_env_names()}
        key = (lambda name: name.upper()) if os.name == "nt" else (lambda name: name)
        env = {name: value for name, value in os.environ.items() if key(name) in allowed}
    else:
        env = dict(base)
    for name in list(env):
        if name.startswith(_PROVIDER_KEY_PREFIXES):
            del env[name]
    env.setdefault("GIT_AUTHOR_NAME", "fcode-runtime")
    env.setdefault("GIT_AUTHOR_EMAIL", "runtime@fcode.local")
    env.setdefault("GIT_COMMITTER_NAME", "fcode-runtime")
    env.setdefault("GIT_COMMITTER_EMAIL", "runtime@fcode.local")
    return env


def jail_available() -> bool:
    """True when this host can confine a shell with an OS-level sandbox.

    A bare ``sandbox-exec`` existence check is not enough: a hardened parent
    can refuse ``sandbox_apply`` while the binary is present. The probe runs a
    trivial program under the same deny-default profile the shell uses, so
    "available" means "it actually worked once". It needs ``allow process*`` —
    without it ``sandbox-exec`` cannot exec its argument and every Mac would
    look unjailable.
    """
    if sys.platform != "darwin" or not os.access(_SANDBOX_EXEC, os.X_OK):
        return False
    try:
        probe = subprocess.run(
            [_SANDBOX_EXEC, "-p",
             "(version 1)(deny default)(allow file-read*)(allow process*)",
             "/usr/bin/true"],
            capture_output=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


#: The user's standard credential stores, relative to the real home directory.
#: A deny-list of known locations — defence in depth, not the boundary.
_CREDENTIAL_LOCATIONS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure",
    ".netrc", ".git-credentials", ".npmrc", ".pypirc",
    ".config/gh", ".config/gcloud", ".config/sops", ".config/doctl",
)


def _runtime_config_dir() -> Path | None:
    """Where the runtime keeps its own settings (the model credentials)."""
    try:
        from ...chat_config import default_chat_config_path

        return default_chat_config_path().parent
    except Exception:  # noqa: BLE001 - unknown location is simply not protected
        return None


def protected_read_paths() -> tuple[Path, ...]:
    """Paths a jailed shell must not read: the runtime's config directory and
    the user's standard credential stores.

    Every path is canonical (``resolve()``): a Seatbelt ``subpath`` filter is
    matched against the kernel's path, so ``/tmp/…`` would never match a file
    the kernel knows as ``/private/tmp/…``. Paths that do not exist are
    skipped. Never the whole home directory — interpreters and toolchains
    live there.
    """
    candidates: list[Path] = []
    config = _runtime_config_dir()
    if config is not None:
        candidates.append(config)
    home = Path.home()
    candidates.extend(home / name for name in _CREDENTIAL_LOCATIONS)
    protected: list[Path] = []
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            if not resolved.exists() or resolved == home.resolve():
                continue
        except OSError:
            continue
        if resolved not in protected:
            protected.append(resolved)
    return tuple(protected)


def _quote(path: Path) -> str:
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def seatbelt_profile(root: Path, *, deny_read: Iterable[Path] = ()) -> str:
    """macOS Seatbelt: write only under the workspace; read everywhere except
    ``deny_read`` (see :func:`protected_read_paths`).

    A shell can carry ``cd /abs`` and absolute paths. A run must not edit the
    original project through it (that would bypass the isolated copy and the
    apply receipt). Reads stay broad so interpreters and toolchains keep
    working; writes are the line. Denied reads are canonical paths: Seatbelt
    matches them against the kernel's path and follows symlink aliases.
    """
    resolved = root.resolve()
    lines = [
        "(version 1)",
        "(deny default)",
        "(allow process*)",
        "(allow file-read*)",
        f'(allow file-write* (subpath "{_quote(resolved)}") (literal "/dev/null"))',
        "(allow sysctl-read)",
        "(allow mach-lookup)",
    ]
    for path in deny_read:
        canonical = Path(path).resolve()
        quoted = _quote(canonical)
        lines.append(f'(deny file-read* (subpath "{quoted}") (literal "{quoted}"))')
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class Launch:
    """Everything needed to start one process: argv, environment, jail fact."""

    argv: tuple[str, ...]
    env: dict[str, str]
    jailed: bool


def build_launch(
    argv: list[str] | tuple[str, ...],
    root: Path,
    *,
    jail: bool,
    env: dict[str, str] | None = None,
    deny_read: Iterable[Path] | None = None,
) -> Launch:
    """Wrap ``argv`` in the workspace jail when asked to.

    ``jail=True`` on a host that cannot confine a process is a refused
    request, never a silent downgrade: the caller decides whether that is an
    error (:func:`jail_available` first) or passes ``jail=False`` on purpose.
    A jailed launch denies reads under :func:`protected_read_paths` unless
    the caller names the paths itself.
    """
    environment = command_env(env)
    if not jail:
        return Launch(tuple(argv), environment, False)
    if not jail_available():
        raise AgentError(
            "JAIL_UNAVAILABLE",
            "this host cannot confine a shell: no OS-level sandbox is available",
        )
    resolved = root.resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    home = resolved / ".shell-home"
    tmp = resolved / ".shell-tmp"
    home.mkdir(exist_ok=True)
    tmp.mkdir(exist_ok=True)
    # ``site`` resolves the user site from HOME, so read it before HOME is
    # redirected. Without this, a package installed in the operator's user
    # site imports under run_command but vanishes inside the jail.
    user_sites = site.getusersitepackages()
    if isinstance(user_sites, str):
        user_sites = [user_sites]
    python_path = [
        part for part in (environment.get("PYTHONPATH") or "").split(os.pathsep)
        if part
    ]
    for path in user_sites:
        if path and os.path.isdir(path) and path not in python_path:
            python_path.append(path)
    if python_path:
        environment["PYTHONPATH"] = os.pathsep.join(python_path)
    # Keep caches and temp files inside the writable jail; otherwise tools
    # write to $HOME and fail with EPERM.
    environment["HOME"] = str(home)
    environment["TMPDIR"] = str(tmp)
    protected = protected_read_paths() if deny_read is None else deny_read
    return Launch((_SANDBOX_EXEC, "-p", seatbelt_profile(resolved, deny_read=protected), *argv),
                  environment, True)


class Drain:
    """One file descriptor's retained bytes: a head and a rolling tail.

    Everything past the two windows is still read (a full pipe would wedge
    the command and turn it into an unknown) and counted, just not kept.
    """

    def __init__(self, head_limit: int, tail_limit: int = 0) -> None:
        self.head_limit = int(head_limit)
        self.tail_limit = int(tail_limit)
        self._head = bytearray()
        self._tail = bytearray()
        self.total = 0
        self.eof = False

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        room = self.head_limit - len(self._head)
        if room > 0:
            self._head.extend(chunk[:room])
        if self.tail_limit:
            self._tail.extend(chunk)
            excess = len(self._tail) - self.tail_limit
            if excess > 0:
                del self._tail[:excess]

    def data(self) -> tuple[bytes, bool]:
        """The retained slice and whether anything was dropped."""
        head, tail = bytes(self._head), bytes(self._tail)
        if self.total <= len(head):
            return head, False
        if self.total <= self.head_limit + self.tail_limit:
            # The windows overlap: the tail starts before the head ends.
            return head + tail[len(head) + len(tail) - self.total:], False
        omitted = self.total - len(head) - len(tail)
        return head + f"\n… [{omitted} bytes omitted] …\n".encode("utf-8") + tail, True


def read_until(
    drains: dict[int, Drain],
    *,
    timeout: float,
    finished: Callable[[], bool],
    quiet: float = 0.0,
    poll: float | None = None,
) -> str:
    """Read every fd until ``finished()`` holds (plus ``quiet`` seconds to
    flush what is still buffered), every fd reaches EOF, or the deadline
    passes. Returns ``"finished"`` or ``"timeout"``.

    Reads the raw fd — ``os.read`` returns whatever is available. A buffered
    text read would block trying to fill its buffer and blow past the
    deadline, which is exactly how the old shell lost its timeouts.

    ``quiet`` is a total window, not an idle one: once ``finished()`` holds
    the reader stops at ``quiet`` seconds even if an orphan the command left
    behind keeps writing. ``poll`` caps how long one wait may block and is
    for conditions that are not fd events (a process exiting): a silent
    command would otherwise hold the selector until the deadline.
    """
    selector = selectors.DefaultSelector()
    for fd in drains:
        selector.register(fd, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout
    done_at: float | None = None
    outcome = "timeout"
    try:
        while True:
            if done_at is None and finished():
                done_at = time.monotonic()
            if done_at is not None and (quiet <= 0 or time.monotonic() - done_at >= quiet):
                outcome = "finished"
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            wait = remaining
            if done_at is not None:
                wait = min(wait, max(0.0, quiet - (time.monotonic() - done_at)))
            if poll is not None:
                wait = min(wait, poll)
            events = selector.select(wait)
            if not events:
                continue
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, 65536)
                except OSError:
                    chunk = b""
                if chunk:
                    drains[key.fd].feed(chunk)
                else:
                    drains[key.fd].eof = True
                    selector.unregister(key.fd)
            if all(drain.eof for drain in drains.values()):
                outcome = "finished"
                break
    finally:
        selector.close()
    return outcome


def kill_group(process: subprocess.Popen) -> None:
    """SIGKILL the whole process group the command started in."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            process.kill()
        except OSError:  # pragma: no cover - already gone
            pass


def stop(process: subprocess.Popen, *, grace: float = KILL_GRACE_SECONDS, interrupt: bool = False) -> int | None:
    """Reap the process, escalating to SIGKILL if it is still running.

    ``interrupt=True`` offers SIGINT first, so a test runner or build tool can
    print its summary and clean up before it is killed. Returns the exit code
    (negative when a signal ended it), or ``None`` if even SIGKILL was not
    reaped within the grace period.
    """
    if interrupt and process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGINT)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        return process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    kill_group(process)
    try:
        return process.wait(timeout=grace)
    except subprocess.TimeoutExpired:  # pragma: no cover - uninterruptible D-state
        return None


def exit_code_of(code: int | None) -> int:
    """A shell-style exit code: 128 + signal when a signal ended the process."""
    if code is None:
        return 1
    if code < 0:
        return 128 - code
    return code


def decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def tail_of_file(path: Path, *, chars: int, window: int = 32 * 1024) -> dict[str, Any]:
    """The last ``chars`` characters of a still-growing log file."""
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            if size > window:
                stream.seek(size - window)
            raw = stream.read()
    except OSError:
        return {"tail": "", "truncated": False, "bytes": 0}
    text = decode(raw)
    return {
        "tail": text[-chars:] if len(text) > chars else text,
        "truncated": size > len(raw) or len(text) > chars,
        "bytes": size,
    }
