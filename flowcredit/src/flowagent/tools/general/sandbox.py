"""The per-run workspace sandbox: path-jailed, git-versioned, hash-receipted.

Three properties, all enforced *here* — never in the UI, never in a prompt:

* **Path jail.** Every path is normalised and resolved before use. Absolute
  paths, ``..`` components and symlink escapes are refused with a stable code.
  ``Path.resolve()`` follows symlinks, so a link planted inside the sandbox
  that points outside resolves outside and fails the containment check.

* **Versioned writes.** The sandbox root is a git repository (created lazily).
  Every ``write`` commits, so the approval dialog can show a real diff and an
  auditor can replay the file history next to the event chain. Git is invoked
  with an inline identity, so no global git config is read or required.

* **Hash receipts.** Writes record the file's sha256 before and after. The
  domain verifier recomputes the after-hash from disk; the recorded numbers
  are never taken on the tool's word.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ...core.contracts import AgentError

__all__ = ["WorkspaceSandbox", "MAX_WRITE_CHARS", "MAX_EDIT_LINES", "DIFF_PREVIEW_LINES"]

#: One write is bounded well below the 96 KiB plan-argument ceiling, so a
#: proposal can never smuggle a payload the tool would refuse after approval.
MAX_WRITE_CHARS = 65_536
#: One edit is bounded in *changed lines* (additions + removals from the
#: unified diff), not bytes: a bounded, reviewable change is the whole point
#: of edit_file. Larger refactors must be split into separate proposals.
MAX_EDIT_LINES = 200
#: The approval dialog shows the head of the diff; the chain keeps everything.
DIFF_PREVIEW_LINES = 240
_READ_CHUNK = 64 * 1024

#: Source-level bounds for inventories/searches. A chat workspace may be a
#: repository root with hundreds of thousands of files; listings and searches
#: stop at explicit entry/byte/time ceilings and report truncation honestly.
MAX_LS_ENTRIES = 500
MAX_LS_SCAN_BYTES = 32 * 1024 * 1024
MAX_LS_SECONDS = 5.0
MAX_WALK_ENTRIES = 20_000
MAX_WALK_SECONDS = 5.0
MAX_READ_RANGE_BYTES = 16 * 1024 * 1024
MAX_READ_RANGE_SECONDS = 5.0
MAX_READ_LINE_CHARS = 4_000
MAX_EDIT_SOURCE_BYTES = 2 * 1024 * 1024
MAX_PREVIEW_SOURCE_BYTES = 512 * 1024


def _read_limited(target: Path, relative: str, max_bytes: int) -> bytes:
    """Read a file without ever asking for more than ``max_bytes + 1`` bytes.

    A pre-read ``stat`` is only a fast refusal: a writer can grow the file
    between the stat and the read. The loop enforces the ceiling itself, so the
    race can no longer make the host allocate the whole grown file. The digest
    returned by ``read`` is computed over exactly these bounded bytes.
    """
    try:
        reported = target.stat().st_size
    except OSError:
        raise AgentError(
            "SANDBOX_FILE_NOT_FOUND",
            f"{relative!r} does not exist in the workspace",
        ) from None
    if reported > max_bytes:
        raise AgentError(
            "SANDBOX_FILE_TOO_LARGE",
            f"{relative!r} is larger than {max_bytes} bytes",
            details={"path": relative, "bytes": reported, "max_bytes": max_bytes},
        )
    data = bytearray()
    with target.open("rb") as handle:
        while len(data) <= max_bytes:
            chunk = handle.read(min(_READ_CHUNK, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
    if len(data) > max_bytes:
        raise AgentError(
            "SANDBOX_FILE_TOO_LARGE",
            f"{relative!r} is larger than {max_bytes} bytes",
            details={"path": relative, "bytes": len(data), "max_bytes": max_bytes},
        )
    if target.stat().st_size > max_bytes:
        raise AgentError(
            "SANDBOX_FILE_TOO_LARGE",
            f"{relative!r} is larger than {max_bytes} bytes",
            details={
                "path": relative,
                "bytes": max_bytes + 1,
                "max_bytes": max_bytes,
            },
        )
    return bytes(data)


_GIT_IDENTITY = [
    "-c", "user.name=fcode-runtime",
    "-c", "user.email=runtime@fcode.local",
]

#: Runtime-private files that must not appear as project content in tools or
#: the UI. `.shell-home` is the HOME overlay used to strip credentials; Python
#: and test caches are execution residue, not the operator's source tree.
_INTERNAL_PARTS = {".shell-home", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_INTERNAL_SUFFIXES = (".pyc", ".pyo")


def _is_internal(relative: str) -> bool:
    parts = relative.split("/")
    return (
        any(part in _INTERNAL_PARTS for part in parts)
        or relative.endswith(_INTERNAL_SUFFIXES)
    )


#: Root-level files only the host edits. ``commands.json`` is the argv
#: whitelist; ``mcp.json`` names server processes and the credentials each may use.
HOST_REVIEWED_CONFIG = frozenset({"mcp.json", "commands.json"})


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_fingerprint(target: Path) -> dict[str, Any] | None:
    """Identity of the file inode/version, to catch delete+recreate in a wait."""
    try:
        stat = target.stat()
    except OSError:
        return None
    return {
        "ino": int(getattr(stat, "st_ino", 0) or 0),
        "size": int(stat.st_size),
        "mtime_ns": int(getattr(stat, "st_mtime_ns", 0) or 0),
        "ctime_ns": int(getattr(stat, "st_ctime_ns", 0) or 0),
    }


class WorkspaceSandbox:
    """One run's workspace directory, jailed at ``root``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ layout

    def ensure(self) -> None:
        """Create the directory and its git repository (idempotent)."""
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            if not (self.root / ".git").exists():
                self._git(self.root, "init", "--quiet", "--initial-branch=main")

    def _git(self, cwd: Path, *args: str) -> str:
        try:
            completed = subprocess.run(
                ["git", *_GIT_IDENTITY, *args],
                cwd=str(cwd),
                capture_output=True,
                text=True,
                timeout=30,
            )
        except FileNotFoundError as error:
            raise AgentError(
                "SANDBOX_UNAVAILABLE",
                "git is required for the workspace sandbox but was not found",
            ) from error
        except subprocess.TimeoutExpired as error:
            raise AgentError("SANDBOX_UNAVAILABLE", f"git {args[0]} timed out") from error
        if completed.returncode != 0:
            raise AgentError(
                "SANDBOX_UNAVAILABLE",
                f"git {args[0]} failed: {completed.stderr.strip()[:200]}",
            )
        return completed.stdout

    # -------------------------------------------------------------- path jail

    def resolve(self, path: str) -> tuple[Path, str]:
        """Normalise, jail and return ``(absolute, relative_posix)``.

        Refused before any filesystem touch: absolute paths, ``~``-escapes,
        ``..`` components, empty components, NUL bytes, backslashes (kept out
        so a Windows-shaped path can never smuggle a separator past the jail).
        ``symlink escapes`` are refused by the resolve-then-contain check.
        """
        from pathlib import PurePosixPath

        if not isinstance(path, str) or not path.strip():
            raise AgentError("SANDBOX_PATH_DENIED", "path must be a non-empty relative path")
        if "\x00" in path or "\\" in path:
            raise AgentError("SANDBOX_PATH_DENIED", f"path {path!r} contains a forbidden character")
        candidate = PurePosixPath(path)
        if candidate.is_absolute() or path.startswith("/") or path.startswith("~"):
            raise AgentError(
                "SANDBOX_PATH_DENIED",
                f"path {path!r} must be relative to the workspace root",
            )
        parts = candidate.parts
        if any(part in ("..", ".") for part in parts):
            raise AgentError(
                "SANDBOX_PATH_DENIED",
                f"path {path!r} must not contain '.' or '..' components",
            )
        if any(part == "" for part in path.split("/")):
            raise AgentError("SANDBOX_PATH_DENIED", f"path {path!r} has an empty component")
        if not parts:
            raise AgentError("SANDBOX_PATH_DENIED", "path must name a file")
        relative = "/".join(parts)
        # 只拒绝名为 .git 的路径组件（元数据目录 / gitfile）。不能用子串判断：
        # ".gitignore"、".gitattributes" 是普通可读文件，子串会把全仓 grep 打死。
        if ".git" in parts:
            raise AgentError("SANDBOX_PATH_DENIED", "the sandbox metadata directory is not addressable")
        # 宿主审阅过的运行时配置（命令白名单、MCP 服务器及其凭据授权）：模型可写
        # 就等于给自己扩权——多一个程序、或一个不受沙箱约束的服务器进程。
        if len(parts) == 1 and parts[0] in HOST_REVIEWED_CONFIG:
            raise AgentError(
                "SANDBOX_PATH_DENIED",
                f"{relative} is host-reviewed runtime configuration and is not addressable by tools",
            )

        root_resolved = self.root.resolve()
        target = (root_resolved / relative).resolve()
        if target != root_resolved and root_resolved not in target.parents:
            raise AgentError(
                "SANDBOX_PATH_DENIED",
                f"path {path!r} resolves outside the workspace sandbox",
            )
        return target, relative

    # ------------------------------------------------------------------- reads

    def _iter_inventory(self, *, deadline: float | None = None):
        """Walk project files in deterministic order, pruning metadata.

        Pruning happens before descending so a repository root's ``.git``,
        caches and symlinks are never traversed. The deadline check bounds a
        hostile/deep tree even before the entry cap is reached.
        """
        self.ensure()
        root = self.root

        def walk(directory: Path):
            if deadline is not None and time.monotonic() > deadline:
                return
            try:
                children = sorted(directory.iterdir(), key=lambda item: item.name)
            except OSError:
                return
            for path in children:
                if deadline is not None and time.monotonic() > deadline:
                    return
                if path.is_symlink():
                    continue
                name = path.name
                if name == ".git" or name in _INTERNAL_PARTS:
                    continue
                try:
                    if path.is_dir():
                        yield from walk(path)
                        continue
                    if not path.is_file():
                        continue
                    relative = path.relative_to(root).as_posix()
                except OSError:
                    continue
                if self._is_metadata(path) or _is_internal(relative):
                    continue
                yield path, relative

        yield from walk(root)

    @staticmethod
    def _file_entry(path: Path, relative: str) -> dict[str, Any]:
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(_READ_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
        return {"path": relative, "bytes": size, "sha256": digest.hexdigest()}

    def ls(
        self,
        limit: int | None = None,
        *,
        max_bytes: int | None = None,
        max_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        """List files (never ``.git``) with size and content hash.

        Defaults preserve historical callers; model/UI callers must use the
        bounded ``ls_inventory``/``list_files_bounded`` methods.
        """
        if limit is not None and limit <= 0:
            return []
        deadline = time.monotonic() + max_seconds if max_seconds is not None else None
        out: list[dict[str, Any]] = []
        scanned = 0
        for path, relative in self._iter_inventory(deadline=deadline):
            if limit is not None and len(out) >= limit:
                break
            try:
                size = path.stat().st_size
                if max_bytes is not None and scanned + size > max_bytes:
                    break
                entry = self._file_entry(path, relative)
            except OSError:
                continue
            scanned += entry["bytes"]
            out.append(entry)
        return out

    def ls_inventory(
        self,
        max_entries: int = MAX_LS_ENTRIES,
        *,
        max_bytes: int = MAX_LS_SCAN_BYTES,
        max_seconds: float = MAX_LS_SECONDS,
    ) -> dict[str, Any]:
        """Bounded inventory for model/UI consumption with honest truncation."""
        ceiling = max(1, int(max_entries))
        if float(max_seconds) <= 0:
            return {
                "entries": [], "count": 0, "truncated": True,
                "truncated_reason": "time_limit",
                "note": "workspace inventory skipped: time budget was zero",
            }
        deadline = time.monotonic() + float(max_seconds)
        entries: list[dict[str, Any]] = []
        truncated = False
        reason = ""
        scanned_bytes = 0
        for path, relative in self._iter_inventory(deadline=deadline):
            if len(entries) >= ceiling:
                truncated, reason = True, "entry_limit"
                break
            if time.monotonic() > deadline:
                truncated, reason = True, "time_limit"
                break
            try:
                size = path.stat().st_size
                if scanned_bytes + size > max_bytes:
                    truncated, reason = True, "byte_limit"
                    break
                entry = self._file_entry(path, relative)
            except OSError:
                continue
            scanned_bytes += entry["bytes"]
            entries.append(entry)
        result: dict[str, Any] = {
            "entries": entries,
            "count": len(entries),
            "truncated": truncated,
        }
        if truncated:
            result["truncated_reason"] = reason
            result["note"] = (
                f"workspace inventory truncated ({reason}) at {ceiling} files; "
                "use find_files, grep_workspace or read_file on a narrower path"
            )
        return result

    def list_files_bounded(
        self,
        *,
        max_entries: int = MAX_WALK_ENTRIES,
        max_seconds: float = MAX_WALK_SECONDS,
    ) -> dict[str, Any]:
        """List path+size only (no content hashing) with entry/time bounds."""
        if float(max_seconds) <= 0:
            return {"entries": [], "count": 0, "truncated": True,
                    "truncated_reason": "time_limit"}
        deadline = time.monotonic() + float(max_seconds)
        entries: list[dict[str, Any]] = []
        truncated = False
        reason = ""
        for path, relative in self._iter_inventory(deadline=deadline):
            if len(entries) >= max_entries:
                truncated, reason = True, "entry_limit"
                break
            if time.monotonic() > deadline:
                truncated, reason = True, "time_limit"
                break
            try:
                size = path.stat().st_size
            except OSError:
                continue
            entries.append({"path": relative, "bytes": size})
        return {
            "entries": entries,
            "count": len(entries),
            "truncated": truncated,
            "truncated_reason": reason,
        }

    def read(self, path: str, *, max_bytes: int | None = None) -> dict[str, Any]:
        target, relative = self.resolve(path)
        if not target.exists() or target.is_dir():
            raise AgentError("SANDBOX_FILE_NOT_FOUND", f"{relative!r} does not exist in the workspace")
        # Attachment and artifact readers must be bounded *before* the bytes
        # enter memory: a client-side cap cannot protect the host. The default
        # stays unbounded for tools that need a whole file.
        data = (_read_limited(target, relative, max_bytes)
                if max_bytes is not None else target.read_bytes())
        return {
            "path": relative,
            "content": data.decode("utf-8", errors="replace"),
            "sha256": _sha256(data),
            "bytes": len(data),
        }

    def read_lines(
        self,
        path: str,
        *,
        start: int = 1,
        count: int = 200,
        max_line_chars: int = MAX_READ_LINE_CHARS,
        max_bytes: int = MAX_READ_RANGE_BYTES,
        max_seconds: float = MAX_READ_RANGE_SECONDS,
    ) -> dict[str, Any]:
        """Stream a 1-based line range without loading the whole file at once.

        The file digest is computed over the bytes actually scanned, so a range
        response stays evidence-bound without an unbounded memory read.
        """
        target, relative = self.resolve(path)
        if not target.exists() or target.is_dir():
            raise AgentError("SANDBOX_FILE_NOT_FOUND", f"{relative!r} does not exist in the workspace")
        deadline = time.monotonic() + max(0.0, float(max_seconds))
        digest = hashlib.sha256()
        total_lines = 0
        scanned = 0
        selected: list[str] = []
        line_truncated = False
        wanted_first = max(1, int(start))
        wanted_last = wanted_first + max(0, int(count)) - 1
        try:
            with target.open("rb") as handle:
                for raw in handle:
                    if time.monotonic() > deadline:
                        raise AgentError(
                            "READ_RANGE_TOO_LARGE",
                            f"line scan for {relative!r} exceeded {max_seconds:.0f}s; read a smaller file",
                        )
                    scanned += len(raw)
                    if scanned > max_bytes:
                        raise AgentError(
                            "READ_RANGE_TOO_LARGE",
                            f"line scan for {relative!r} exceeded {max_bytes} bytes",
                            details={"path": relative, "max_bytes": max_bytes},
                        )
                    digest.update(raw)
                    total_lines += 1
                    if wanted_first <= total_lines <= wanted_last:
                        text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        if len(text) > max_line_chars:
                            text = text[:max_line_chars] + f"…[+{len(text)-max_line_chars} chars]"
                            line_truncated = True
                        selected.append(text)
        except OSError as error:
            raise AgentError("SANDBOX_FILE_NOT_FOUND", f"cannot read {relative!r}: {error}") from error
        slice_text = "\n".join(selected)
        result: dict[str, Any] = {
            "path": relative,
            "content": slice_text,
            "sha256": _sha256(slice_text.encode("utf-8")),
            "bytes": len(slice_text.encode("utf-8")),
            "file_sha256": digest.hexdigest(),
            "start_line": wanted_first,
            "end_line": wanted_first + len(selected) - 1 if selected else wanted_first - 1,
            "total_lines": total_lines,
            "range": True,
        }
        if line_truncated:
            result["line_truncated"] = True
        return result

    def status(self) -> dict[str, Any]:
        """Read-only git query: branch, pending changes, recent commits.

        The sandbox root is a git repository (one commit per write), so this
        is the honest answer to "what state am I in" — no side effect.
        """
        self.ensure()
        try:
            branch = self._git(self.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
        except AgentError:
            # 空仓库（零 commit）没有 HEAD——如实报告而非崩溃
            return {
                "branch": "(no commits yet)",
                "changes": [],
                "change_count": 0,
                "commits": [],
                "commit_count": 0,
            }
        porcelain = self._git(self.root, "status", "--porcelain")
        changes = []
        for line in porcelain.splitlines():
            if not line.strip():
                continue
            changes.append({"status": line[:2].strip(), "path": line[3:].strip()})
        commits = []
        for line in self._git(self.root, "log", "--oneline", "-10").splitlines():
            sha, _, subject = line.partition(" ")
            if sha:
                commits.append({"sha": sha[:12], "subject": subject[:120]})
        return {
            "branch": branch,
            "changes": changes,
            "change_count": len(changes),
            "commits": commits,
            "commit_count": len(commits),
        }

    # ------------------------------------------------------------------ writes

    def effective_write_content(
        self, path: str, content: str, *, append: bool = False,
    ) -> dict[str, Any]:
        """The exact bytes a ``write_file`` call will produce.

        One rule shared by the approval preview and the handler, so what the
        operator approves is what gets written. ``append=True`` on an existing
        file concatenates the existing text and the chunk literally (no
        separator is inserted — unchanged semantics). Refusals use the same
        error codes and messages the execution path raises, so an approval card
        can show ``preview_error`` instead of advertising a change that
        execution would reject (over-cap append, directory, oversized file).
        ``sha256_before`` / ``created`` are the precondition an approved call is
        checked against before dispatch. Reads nothing when ``append`` is false
        beyond the existing-file digest.
        """
        if not isinstance(content, str):
            raise AgentError("SANDBOX_WRITE_DENIED", "content must be a string")
        target, relative = self.resolve(path)
        if target.exists() and target.is_dir():
            raise AgentError("SANDBOX_WRITE_DENIED", f"{relative!r} is a directory")
        exists = target.is_file()
        before: str | None = None
        fingerprint: dict[str, Any] | None = None
        if exists:
            digest = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(_READ_CHUNK), b""):
                    digest.update(chunk)
            before = digest.hexdigest()
            fingerprint = _file_fingerprint(target)
        effective = content
        if append and exists:
            try:
                existing = self.read(relative, max_bytes=MAX_WRITE_CHARS)["content"]
            except AgentError as error:
                if error.code == "SANDBOX_FILE_TOO_LARGE":
                    raise AgentError(
                        "WRITE_TOO_LARGE_USE_EDIT",
                        f"{relative!r} is already too large to append within the "
                        f"{MAX_WRITE_CHARS}-character write cap; use edit_file for a bounded change",
                    ) from None
                raise
            effective = existing + content
        if len(effective) > MAX_WRITE_CHARS:
            raise AgentError(
                "SANDBOX_WRITE_DENIED",
                f"content exceeds {MAX_WRITE_CHARS} characters",
            )
        return {
            "path": relative,
            "content": effective,
            "created": not exists,
            "sha256_before": before,
            "sha256_after": _sha256(effective.encode("utf-8")),
            "precondition": {
                "kind": "write_file",
                "path": relative,
                "exists": exists,
                "sha256_before": before,
                "fingerprint": fingerprint,
            },
        }

    def write(self, path: str, content: str) -> dict[str, Any]:
        """Write one file atomically and commit it.

        The before/after hashes are the write's receipt; the commit makes the
        change replayable next to the event chain. A rewrite with identical
        content produces no commit (git has nothing to record) — the receipt
        still carries both hashes, so the no-op is visible, not silent.
        """
        if not isinstance(content, str):
            raise AgentError("SANDBOX_WRITE_DENIED", "content must be a string")
        if len(content) > MAX_WRITE_CHARS:
            raise AgentError(
                "SANDBOX_WRITE_DENIED",
                f"content exceeds {MAX_WRITE_CHARS} characters",
            )
        self.ensure()
        target, relative = self.resolve(path)
        if target.exists() and target.is_dir():
            raise AgentError("SANDBOX_WRITE_DENIED", f"{relative!r} is a directory")
        before: str | None = None
        if target.exists():
            digest = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(_READ_CHUNK), b""):
                    digest.update(chunk)
            before = digest.hexdigest()
        after = _sha256(content.encode("utf-8"))
        # Preserve the same bounded, host-computed diff shown at approval time
        # in the executed observation. The review thread can then render the
        # actual before/after change rather than inferring one from metadata.
        preview = self.diff_preview(relative, content)
        target.parent.mkdir(parents=True, exist_ok=True)
        # A predictable PID-only name let a pre-planted symlink redirect the
        # write before replace(). mkstemp creates a random file with O_EXCL in
        # the already-jailed parent, so an existing link is never followed.
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.tmp-", dir=target.parent,
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(content)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

        commit = ""
        changed = before != after
        if changed:
            with self._lock:
                self._git(self.root, "add", "-A", "--", relative)
                # --allow-empty is deliberately absent: an unchanged rewrite
                # must not fabricate history.
                self._git(self.root, "commit", "--quiet", "-m", f"write_file: {relative}", "--", relative)
                head = self._git(self.root, "rev-parse", "--short", "HEAD").strip()
                commit = head
        return {
            "path": relative,
            "bytes": len(content.encode("utf-8")),
            "sha256_before": before,
            "sha256_after": after,
            "commit": commit,
            "changed": changed,
            "diff": preview["diff"],
            "truncated": preview["truncated"],
        }

    # ------------------------------------------------------------------- edit

    def effective_edit(self, path: str, old_text: str, new_text: str) -> dict[str, Any]:
        """The exact edit ``edit_file`` would apply, shared with its preview.

        The pre-state is the raw file digest and the proposed bytes are the
        post-anchor content, so an approval binds both target identity and
        content. Refusals (missing target, bad/ambiguous anchor, oversized
        change) are the same errors the handler raises.
        """
        target, relative = self.resolve(path)
        if not target.exists() or target.is_dir():
            raise AgentError("SANDBOX_EDIT_TARGET_MISSING", f"{relative!r} does not exist; edits never create files")
        raw = _read_limited(target, relative, MAX_EDIT_SOURCE_BYTES)
        current = raw.decode("utf-8", errors="replace")
        new_content, changed_lines, _candidates = self._apply_anchor(current, old_text, new_text, relative)
        if changed_lines > MAX_EDIT_LINES:
            raise AgentError(
                "SANDBOX_EDIT_TOO_LARGE",
                f"this edit changes {changed_lines} lines; the cap is {MAX_EDIT_LINES} — split it into smaller edits",
            )
        if len(new_content) > MAX_WRITE_CHARS:
            raise AgentError(
                "SANDBOX_WRITE_DENIED",
                f"content exceeds {MAX_WRITE_CHARS} characters",
            )
        additions, removals, _total = self._diff_stat(current, new_content)
        before = _sha256(raw)
        after = _sha256(new_content.encode("utf-8"))
        return {
            "path": relative,
            "content": new_content,
            "created": False,
            "sha256_before": before,
            "sha256_after": after,
            "additions": additions,
            "removals": removals,
            "changed_lines": changed_lines,
            "precondition": {
                "kind": "edit_file",
                "path": relative,
                "exists": True,
                "sha256_before": before,
                "fingerprint": _file_fingerprint(target),
            },
        }

    def edit(self, path: str, old_text: str, new_text: str) -> dict[str, Any]:
        """Replace one unique anchor block; commit and receipt like a write.

        The anchor must match exactly once — a fuzzy or many-way match would
        make the *approval* (which shows the diff for this exact edit) a lie.
        Missing files are refused here: creating is ``write_file``'s contract,
        and blurring the two would let an "edit" smuggle a new file.
        """
        prepared = self.effective_edit(path, old_text, new_text)
        record = self.write(prepared["path"], prepared["content"])
        record.update({"lines_added": prepared["additions"], "lines_removed": prepared["removals"]})
        return record

    def edit_preview(self, path: str, old_text: str, new_text: str) -> dict[str, Any]:
        """The approval-side twin of :meth:`edit`: nothing is written.

        Returns the diff of the edit this proposal would make plus the
        precondition (file digest) and proposed content digest, or the refusal
        the execution would get (missing file, no match, ambiguous anchor,
        oversized change) so the operator approves exactly what can run.
        """
        try:
            prepared = self.effective_edit(path, old_text, new_text)
            preview = self.diff_preview(prepared["path"], prepared["content"])
            preview.update({
                "edit": True,
                "content_chars": len(prepared["content"]),
                "content_sha256": prepared["sha256_after"],
                "sha256_before": prepared["sha256_before"],
                "precondition": prepared["precondition"],
            })
            return preview
        except AgentError as error:
            message = f"{error.code}: {error.message}"
            return {"path": path, "created": False, "additions": 0, "removals": 0,
                    "truncated": False, "diff": "", "error": message,
                    "preview_error": message}

    def _apply_anchor(
        self, current: str, old_text: str, new_text: str, relative: str
    ) -> tuple[str, int, list[int]]:
        """Locate the anchor, enforce uniqueness, return the new content."""
        if not old_text:
            raise AgentError("SANDBOX_EDIT_ANCHOR_INVALID", "old_text must be a non-empty anchor block")
        occurrences: list[int] = []
        start = 0
        while True:
            found = current.find(old_text, start)
            if found < 0:
                break
            occurrences.append(found)
            start = found + 1  # overlapping anchors count separately: they are still ambiguous
            if len(occurrences) > 8:
                break
        if not occurrences:
            line = self._nearest_line_hint(current, old_text)
            hint = f" (nearest anchor starts near line {line})" if line else ""
            raise AgentError(
                "SANDBOX_EDIT_ANCHOR_NOT_FOUND",
                f"old_text does not appear in {relative!r}{hint}",
            )
        if len(occurrences) > 1:
            lines = [current.count("\n", 0, offset) + 1 for offset in occurrences[:8]]
            raise AgentError(
                "SANDBOX_EDIT_ANCHOR_AMBIGUOUS",
                f"old_text matches {len(occurrences)} places in {relative!r} "
                f"(first at lines {lines}); make the anchor unique",
            )
        new_content = current.replace(old_text, new_text, 1)
        return new_content, self._diff_stat(current, new_content)[2], occurrences

    @staticmethod
    def _nearest_line_hint(current: str, old_text: str) -> int | None:
        """Best-effort line hint from the anchor's first surviving line."""
        first_line = next((line.strip() for line in old_text.splitlines() if line.strip()), "")
        if not first_line:
            return None
        offset = current.find(first_line)
        if offset < 0:
            return None
        return current.count("\n", 0, offset) + 1

    @staticmethod
    def _diff_stat(current: str, new_content: str) -> tuple[int, int, int]:
        """(additions, removals, total changed lines) from a unified diff."""
        diff_lines = list(difflib.unified_diff(
            current.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            n=0,
        ))
        additions = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
        removals = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
        return additions, removals, additions + removals

    # ----------------------------------------------------------------- preview

    def diff_preview(self, path: str, content: str) -> dict[str, Any]:
        """The unified diff the approval dialog shows *before* execution.

        Host-side by construction: it compares the proposed content with the
        file's current state. It is a preview of exactly what ``write`` would
        do — same normalisation, same jail — nothing is executed.
        """
        target, relative = self.resolve(path)
        current = ""
        exists = target.exists() and not target.is_dir()
        source_truncated = False
        if exists:
            try:
                current = _read_limited(
                    target, relative, MAX_PREVIEW_SOURCE_BYTES,
                ).decode("utf-8", errors="replace")
            except AgentError:
                current = "[existing file is too large to include in the diff preview]"
                source_truncated = True
        diff_lines = list(difflib.unified_diff(
            current.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        ))
        preview = "".join(diff_lines[:DIFF_PREVIEW_LINES])[:64_000]
        truncated = len(diff_lines) > DIFF_PREVIEW_LINES or len("".join(diff_lines[:DIFF_PREVIEW_LINES])) > 64_000
        additions = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
        removals = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
        result = {
            "path": relative,
            "created": not exists,
            "additions": additions,
            "removals": removals,
            "truncated": truncated,
            "diff": preview,
        }
        if source_truncated:
            result["source_truncated"] = True
        return result

    # ----------------------------------------------------------------- private

    def _is_metadata(self, path: Path) -> bool:
        return ".git" in path.relative_to(self.root).parts
