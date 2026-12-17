"""Bounded, isolated project workspaces and baseline-relative Git delivery.

The source checkout is never a tool working directory.  A run receives a copy
without repository metadata, credentials or symbolic links; the copy gets its
own Git baseline and every subsequent diff is relative to it.

Dependency directories are the one exception, and they are read-only by
construction: ``link_dependency_dirs`` puts the source project's installed
``node_modules`` / ``.venv`` / ``venv`` into the copy as **symbolic links**.
Without them a project that depends on anything cannot run its tests inside
the sandbox at all (the copy deliberately excludes them), so ``npm test`` or
``.venv/bin/pytest`` was impossible while the repository itself was verified
outside. The links are:

* never part of the patch (``_DEPENDENCY_LINKS`` is excluded from delivery),
* read-only in effect wherever the host can confine a process (the shell's
  Seatbelt profile denies writes outside the workspace, and a write through a
  link resolves to the source directory),
* skipped in subagent workspace copies and in the baseline hash snapshot.

``run_command`` has no OS-level sandbox — its confinement is the argv whitelist
— so a whitelisted program can still write through a link. That is not new:
the same programs could already write to any absolute path. The links make
dependency execution possible; they do not widen what a whitelisted program
may do.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from ...core.contracts import AgentError
from .sandbox import WorkspaceSandbox

__all__ = [
    "DEPENDENCY_DIRS",
    "MAX_PROJECT_BYTES",
    "MAX_PROJECT_FILES",
    "PROJECT_REPORT_PATH",
    "import_project",
    "link_dependency_dirs",
    "project_delivery",
    "validate_project_spec",
]

MAX_PROJECT_FILES = 2_000
MAX_PROJECT_BYTES = 32 * 1024 * 1024
PROJECT_REPORT_PATH = "FCODE_RESULT.md"

#: Installed dependency directories a run may reuse instead of reinstalling.
#: Copied projects exclude them; the links below put back the source's own.
DEPENDENCY_DIRS = ("node_modules", ".venv", "venv")

_EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", ".idea", ".vscode", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", ".tox", ".venv", "venv", "node_modules", "__pycache__",
    "dist", "build", "target", "coverage", "htmlcov", "work", "runs",
}
_EXCLUDED_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx", ".pyc", ".pyo"}
_SAFE_ENV_FILES = {".env.example", ".env.sample", ".env.template"}
_DELIVERY_EXCLUDES = (
    ".shell-home/", ".cache/",
    "__pycache__/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
    "node_modules/", "dist/", "build/", "target/",
    "*.pyc", "*.pyo",
)


def link_dependency_dirs(source: str | Path, workspace: WorkspaceSandbox | Path) -> list[dict[str, str]]:
    """Point the copy's dependency directories at the source project's own.

    Looks at the project root and one level below it (``web/node_modules``,
    ``backend/.venv``). A destination that already exists is left alone: the
    copy imported no dependency directories, so anything there was produced
    by the run and is the run's to keep or discard. Skips quietly when the
    source has no installed dependencies — that is a fact, not an error.

    Returns ``[{"path", "target"}]`` for ``project.json``; the caller records
    it so a human reading the delivery can see what the run reused.
    """
    root = Path(workspace.root if isinstance(workspace, WorkspaceSandbox) else workspace)
    source_root = Path(source).expanduser().resolve()
    linked: list[dict[str, str]] = []
    if not source_root.is_dir():
        return linked
    candidates = [source_root, *sorted(
        child for child in source_root.iterdir()
        if child.is_dir() and not child.is_symlink() and child.name not in _EXCLUDED_DIRS
    )]
    for parent in candidates:
        for name in DEPENDENCY_DIRS:
            target = parent / name
            if not target.is_dir() or target.is_symlink():
                continue
            relative = target.relative_to(source_root).as_posix()
            destination = root / relative
            if destination.exists() or destination.is_symlink():
                continue
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.symlink_to(target, target_is_directory=True)
            except OSError:
                continue  # a host that refuses links simply reinstalls
            linked.append({"path": relative, "target": str(target)})
    return linked


def _project_error(code: str, message: str) -> AgentError:
    return AgentError(code, message)


def validate_project_spec(project: Any) -> dict[str, str]:
    """Validate the operator's project declaration without reading its files."""
    if not isinstance(project, dict) or set(project) != {"path"}:
        raise ValueError("project must be an object containing only path")
    path = project["path"]
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("project.path must be a non-empty absolute directory path")
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        raise ValueError("project.path must be absolute")
    return {"path": str(candidate.resolve())}


def _inside_excluded_subtree(destination: Path, source: Path) -> bool:
    """目标位于源的某个排除目录之下（如 repo/work/runs/…）不算递归包含。

    复制遍历会跳过排除目录（work/runs/.git/node_modules…），工作区不会被
    再拷回自己——因此这种嵌套是安全的；这是「修复本仓库自身」的关键路径
    （运行目录就住在被修仓库的 work/runs 下）。普通嵌套仍然拒绝。
    """
    try:
        rel = destination.relative_to(source)
    except ValueError:
        return False
    return any(part in _EXCLUDED_DIRS for part in rel.parts)


def _is_sensitive(path: Path) -> bool:
    name = path.name.lower()
    if name.startswith(".env") and name not in _SAFE_ENV_FILES:
        return True
    if name in {"credentials", "credentials.json", "secrets", "secrets.json", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}:
        return True
    return path.suffix.lower() in _EXCLUDED_SUFFIXES


def import_project(
    source: str | Path,
    sandbox: WorkspaceSandbox,
    *,
    max_files: int = MAX_PROJECT_FILES,
    max_bytes: int = MAX_PROJECT_BYTES,
) -> dict[str, Any]:
    """Copy a bounded project into a fresh sandbox and commit its baseline."""
    source_root = Path(source).expanduser()
    try:
        resolved = source_root.resolve(strict=True)
    except OSError as error:
        raise _project_error("PROJECT_NOT_FOUND", f"project directory is not readable: {source_root}") from error
    if not resolved.is_dir():
        raise _project_error("PROJECT_NOT_DIRECTORY", "project.path must name a directory")
    destination = sandbox.root.resolve()
    if (destination == resolved or destination in resolved.parents
            or (resolved in destination.parents
                and not _inside_excluded_subtree(destination, resolved))):
        raise _project_error("PROJECT_COPY_RECURSIVE",
                             "project and run workspace must not contain one another")
    if sandbox.root.exists() and any(sandbox.root.iterdir()):
        raise _project_error("PROJECT_WORKSPACE_NOT_EMPTY", "a project can only be imported into an empty run workspace")

    sandbox.root.mkdir(parents=True, exist_ok=True)
    copied_files = 0
    copied_bytes = 0
    skipped_dirs = 0
    skipped_files = 0
    skipped_links = 0
    try:
        for current, directories, filenames in os.walk(resolved, topdown=True, followlinks=False):
            current_path = Path(current)
            kept: list[str] = []
            for name in directories:
                child = current_path / name
                if child.is_symlink():
                    skipped_links += 1
                elif name.lower() in _EXCLUDED_DIRS:
                    skipped_dirs += 1
                else:
                    kept.append(name)
                    (destination / child.relative_to(resolved)).mkdir(parents=True, exist_ok=True)
            directories[:] = kept
            for name in filenames:
                child = current_path / name
                relative = child.relative_to(resolved)
                if child.is_symlink():
                    skipped_links += 1
                    continue
                if _is_sensitive(child):
                    skipped_files += 1
                    continue
                if not child.is_file():
                    skipped_files += 1
                    continue
                size = child.stat().st_size
                copied_files += 1
                copied_bytes += size
                if copied_files > max_files or copied_bytes > max_bytes:
                    raise _project_error(
                        "PROJECT_TOO_LARGE",
                        f"project exceeds the import limit ({max_files} files / {max_bytes} bytes)",
                    )
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(child, target, follow_symlinks=False)
    except AgentError:
        raise
    except OSError as error:
        raise _project_error("PROJECT_IMPORT_FAILED", f"cannot copy project: {error}") from error
    if copied_files == 0:
        raise _project_error("PROJECT_EMPTY", "project contains no importable files")

    sandbox.ensure()
    exclude = sandbox.root / ".git" / "info" / "exclude"
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write("\n# FixAccept run-internal and generated files\n")
        for pattern in _DELIVERY_EXCLUDES:
            stream.write(f"{pattern}\n")
        # The dependency links are inside the workspace but not the run's
        # work; the patch-path exclusion above is the authority, this keeps
        # ``git status`` readable while the run works.
        for name in DEPENDENCY_DIRS:
            stream.write(f"{name}\n")
    sandbox._git(sandbox.root, "add", "-A", "--", ".")
    sandbox._git(sandbox.root, "commit", "--quiet", "-m", "fcode: imported project baseline")
    baseline = sandbox._git(sandbox.root, "rev-parse", "HEAD").strip()
    return {
        "source": str(resolved),
        "name": resolved.name,
        "files": copied_files,
        "bytes": copied_bytes,
        "skipped": {"directories": skipped_dirs, "files": skipped_files, "symlinks": skipped_links},
        "baselineCommit": baseline,
        "isolatedCopy": True,
    }


def _ensure_dependency_excludes(sandbox: WorkspaceSandbox) -> None:
    """Make sure the repo-local exclude file names every dependency dir.

    The pattern is the bare name, not ``name/``: a trailing slash matches
    directories only, and the linked dependency dir is a **symlink** — git
    treats it as a file. ``import_project`` writes these at creation; this
    re-checks at delivery so a workspace created before the rule existed still
    cannot leak a link into a patch.
    """
    exclude = sandbox.root / ".git" / "info" / "exclude"
    try:
        lines = set(exclude.read_text(encoding="utf-8").splitlines())
    except OSError:
        return
    missing = [name for name in DEPENDENCY_DIRS if name not in lines]
    if missing:
        try:
            with exclude.open("a", encoding="utf-8") as stream:
                stream.write("\n# FixAccept dependency links (not run work)\n")
                for name in missing:
                    stream.write(f"{name}\n")
        except OSError:
            pass


def project_delivery(sandbox: WorkspaceSandbox, project: dict[str, Any]) -> dict[str, Any]:
    """Return metadata plus a binary-safe patch of code changes only."""
    baseline = str(project.get("baselineCommit") or "")
    if not baseline:
        raise _project_error("PROJECT_BASELINE_MISSING", "project baseline is unavailable")
    sandbox.ensure()
    # Include agent-created source files, but neither the result report nor the
    # dependency links. The links are kept out through ``info/exclude`` rather
    # than a ``:(exclude)`` pathspec: naming an *ignored* path in a pathspec
    # makes ``git add`` fail outright, and ``-f`` would then also drag in the
    # operator's own ignored build output.
    _ensure_dependency_excludes(sandbox)
    pathspec = [".", f":(exclude){PROJECT_REPORT_PATH}"]
    sandbox._git(sandbox.root, "add", "-A", "--", *pathspec)
    patch = sandbox._git(
        sandbox.root, "diff", "--cached", "--binary", "--full-index", baseline, "--", *pathspec,
    )
    names = sandbox._git(sandbox.root, "diff", "--cached", "--name-status", baseline, "--", *pathspec)
    stat = sandbox._git(sandbox.root, "diff", "--cached", "--stat", baseline, "--", *pathspec).strip()
    files = []
    for line in names.splitlines():
        status, _, path = line.partition("\t")
        files.append({"status": status, "path": path})
    return {
        **{key: value for key, value in project.items() if key != "patch"},
        "filesChanged": files,
        "stat": stat,
        "patchBytes": len(patch.encode("utf-8")),
        "patch": patch,
        "reportExcluded": PROJECT_REPORT_PATH,
    }
