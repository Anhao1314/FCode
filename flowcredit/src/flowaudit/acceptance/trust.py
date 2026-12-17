"""Verifier admission: only a host-authorized verifier may decide ACCEPT.

The defect this closes (REFORM-01.1, P0-1): the acceptance command ran with
``cwd`` set to the candidate copy, so a candidate could edit the in-tree script
the command pointed at, leave the implementation broken, and still get ACCEPT.

The rule enforced here is deliberately small:

* the command is an argv list (no shell), interpreted by a known interpreter;
* the verifier entry is a *file* named on that argv list;
* that file must be an absolute path, inside a host-configured trusted root,
  and outside the baseline / candidate / target trees;
* its content is hashed before and after the run, together with explicitly
  declared dependency files;
* anything that cannot be admitted yields ``admitted=False`` and a stable
  reason code, and the runner turns that into UNKNOWN — never a silent
  fallback to the old permissive execution.

This is static entry-point admission, not an OS sandbox. It does not make it
safe to run arbitrary untrusted code; it only prevents a candidate from
silently becoming its own judge.
"""

from __future__ import annotations

import hashlib
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

__all__ = [
    "POLICY_VERSION",
    "TRUST_MODE_HOST_OWNED",
    "UNTRUSTED",
    "VerifierAdmission",
    "VerifierPolicy",
    "admit_verifier",
    "digest_file",
]

POLICY_VERSION = "fcode.verifier-policy/v1"
#: The only execution trust mode this product claims. Untrusted candidate code
#: has no mode: it is unsupported and must not be launched automatically.
TRUST_MODE_HOST_OWNED = "host-owned-verifier"
TRUSTED = "TRUSTED"
UNTRUSTED = "UNTRUSTED"

#: Interpreters whose first positional argument names a script we can admit.
_INTERPRETERS = {
    "python", "python3", "node",
}
#: Interpreter flags that consume the *next* argv item (so it is not the entry).
_FLAGS_WITH_VALUE = {
    "-W", "-X", "--require", "--loader", "--import",
}
#: Script suffixes we are willing to hash as a verifier entry.
_SCRIPT_SUFFIXES = {".py", ".mjs", ".js", ".cjs"}


def digest_file(path: Path) -> str:
    """SHA-256 over a file's bytes, or "" when it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _within(child: Path, root: Path) -> bool:
    try:
        child = child.resolve()
        root = root.resolve()
    except OSError:
        return False
    return child == root or root in child.parents


@dataclass(frozen=True)
class VerifierPolicy:
    """Host-owned trust configuration. Never derived from a patch or a model."""

    trusted_roots: tuple[Path, ...] = ()
    version: str = POLICY_VERSION
    allow_workspace_entry: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None,
                 *, default_root: Path | str | None = None) -> "VerifierPolicy":
        env = os.environ if env is None else env
        raw = str(env.get("FCODE_ACCEPTANCE_VERIFIER_ROOTS", "") or "").strip()
        roots = [
            Path(item).expanduser().resolve()
            for item in raw.split(os.pathsep) if item.strip()
        ]
        if not roots and default_root is not None:
            candidate = Path(default_root).expanduser()
            if candidate.is_dir():
                roots = [candidate.resolve()]
        allow_workspace = str(
            env.get("FCODE_ACCEPTANCE_ALLOW_WORKSPACE_VERIFIER", "") or ""
        ).strip().lower() in ("1", "true", "yes", "on")
        return cls(tuple(roots), allow_workspace_entry=allow_workspace)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "trusted_roots": [str(item) for item in self.trusted_roots],
            "allow_workspace_entry": bool(self.allow_workspace_entry),
        }


@dataclass(frozen=True)
class VerifierAdmission:
    """One command's admission decision, plus the digests it rests on."""

    admitted: bool
    status: str
    reason_code: str = ""
    reason: str = ""
    interpreter: str = ""
    entry: str = ""
    entry_digest: str = ""
    dependency_digests: dict[str, str] = field(default_factory=dict)
    policy_version: str = POLICY_VERSION
    execution_mode: str = "argv-file"
    limitations: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "admitted": bool(self.admitted),
            "reason_code": self.reason_code,
            "reason": self.reason,
            "interpreter": self.interpreter,
            "entry": self.entry,
            "entry_digest": self.entry_digest,
            "dependency_digests": dict(self.dependency_digests),
            "policy_version": self.policy_version,
            "execution_mode": self.execution_mode,
            "limitations": list(self.limitations),
        }


def _entry_argument(argv: list[str]) -> tuple[str, str]:
    """Return ``(interpreter, entry_argument)`` or raise for unsupported forms."""
    program = Path(argv[0]).name
    if program not in _INTERPRETERS:
        raise ValueError(
            f"unsupported verifier interpreter {program!r}; use one of "
            f"{sorted(_INTERPRETERS)} with a script file"
        )
    index = 1
    while index < len(argv):
        item = argv[index]
        if item in _FLAGS_WITH_VALUE:
            index += 2
            continue
        if item.startswith("-"):
            index += 1
            continue
        return program, item
    raise ValueError("verifier command names no script file")


def admit_verifier(
    command: str,
    *,
    workspace: Path,
    policy: VerifierPolicy,
    protected_roots: Iterable[Path] = (),
) -> VerifierAdmission:
    """Decide whether one acceptance command may act as an independent judge.

    ``workspace`` is the tree the command will run in (baseline or candidate).
    ``protected_roots`` are trees a verifier may never live in (target, baseline,
    candidate) even if the operator's trusted root happens to contain them.
    """
    try:
        argv = shlex.split(str(command or ""))
    except ValueError as error:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_COMMAND_UNSUPPORTED",
            reason=f"command could not be parsed: {error}"[:300],
        )
    if not argv:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_COMMAND_UNSUPPORTED", reason="command is empty",
        )
    try:
        interpreter, entry_arg = _entry_argument(argv)
    except ValueError as error:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_COMMAND_UNSUPPORTED", reason=str(error),
        )

    entry = Path(entry_arg)
    lexical = entry
    if not entry.is_absolute():
        if not policy.allow_workspace_entry:
            return VerifierAdmission(
                admitted=False, status=UNTRUSTED,
                reason_code="VERIFIER_UNTRUSTED",
                reason=(
                    f"verifier entry {entry_arg!r} is workspace-relative; a candidate "
                    "could edit it, so it cannot serve as an independent judge"
                ),
                interpreter=interpreter,
            )
        entry = (Path(workspace) / entry).resolve()
    lexical = lexical.expanduser()
    entry = entry.expanduser().resolve()

    # A symlink may resolve into a trusted root while its declared location is
    # outside it; the target could then be repointed between admission and
    # execution. Require the declared parent to be trusted as well.
    lexical_parent = lexical.parent.resolve()
    if policy.trusted_roots and not any(
        _within(lexical_parent, root) for root in policy.trusted_roots
    ):
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_UNTRUSTED",
            reason=(
                f"verifier entry is declared at {lexical_parent}, outside the "
                "host-configured roots; a symlink alias cannot launder trust"
            ),
            interpreter=interpreter, entry=str(entry),
        )

    for root in protected_roots:
        if _within(entry, Path(root)):
            return VerifierAdmission(
                admitted=False, status=UNTRUSTED,
                reason_code="VERIFIER_UNTRUSTED",
                reason=(
                    f"verifier entry {entry} is inside the candidate/target tree "
                    f"{Path(root)}; it must live in a host-owned root"
                ),
                interpreter=interpreter,
                entry=str(entry),
            )
    if not policy.trusted_roots:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_UNTRUSTED",
            reason=(
                "no host verifier root is configured; set "
                "FCODE_ACCEPTANCE_VERIFIER_ROOTS to a host-owned directory"
            ),
            interpreter=interpreter,
            entry=str(entry),
        )
    if not any(_within(entry, root) for root in policy.trusted_roots):
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_UNTRUSTED",
            reason=(
                f"verifier entry {entry} is outside the host-configured roots "
                f"{[str(item) for item in policy.trusted_roots]}"
            ),
            interpreter=interpreter,
            entry=str(entry),
        )
    if entry.suffix.lower() not in _SCRIPT_SUFFIXES:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_COMMAND_UNSUPPORTED",
            reason=f"verifier entry {entry.name!r} is not a script file",
            interpreter=interpreter,
            entry=str(entry),
        )
    digest = digest_file(entry)
    if not digest:
        return VerifierAdmission(
            admitted=False, status=UNTRUSTED,
            reason_code="VERIFIER_INTEGRITY_VIOLATION",
            reason=f"verifier entry {entry} could not be read for hashing",
            interpreter=interpreter,
            entry=str(entry),
        )

    dependencies: dict[str, str] = {}
    raw_deps = os.environ.get("FCODE_ACCEPTANCE_VERIFIER_DEPS", "")
    for item in raw_deps.split(os.pathsep):
        item = item.strip()
        if not item:
            continue
        path = Path(item).expanduser()
        if not path.is_absolute():
            path = entry.parent / path
        path = path.resolve()
        if not any(_within(path, root) for root in policy.trusted_roots):
            return VerifierAdmission(
                admitted=False, status=UNTRUSTED,
                reason_code="VERIFIER_UNTRUSTED",
                reason=f"declared verifier dependency {path} is outside trusted roots",
                interpreter=interpreter, entry=str(entry), entry_digest=digest,
            )
        dependency_digests[str(path)] = digest_file(path)

    return VerifierAdmission(
        admitted=True,
        status=TRUSTED,
        interpreter=interpreter,
        entry=str(entry),
        entry_digest=digest,
        dependency_digests=dependencies,
        policy_version=policy.version,
        limitations=(
            "static entry-point admission; does not sandbox runtime execution",
            "host-owned verifier content is trusted, not verified as correct",
        ),
    )