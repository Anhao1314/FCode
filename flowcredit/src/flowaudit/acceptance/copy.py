"""Bounded, symlink-aware target copies for acceptance runs.

This is application-level isolation, not an OS sandbox. It keeps a candidate
from reading outside the source tree through a copied symlink, and it fails
before copying more than the configured file/byte cap. Commands still run as
the local user; the caller must only use trusted verification fixtures.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import platform
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "COPY_MAX_BYTES",
    "COPY_MAX_FILES",
    "CopyResult",
    "environment_fingerprint",
    "safe_copy_target",
    "tree_hash",
]

COPY_MAX_FILES = 5_000
COPY_MAX_BYTES = 100 * 1024 * 1024
_IGNORE_NAMES = {
    ".git", ".github", ".hg", ".svn", ".venv", "venv", "__pycache__",
    "node_modules", "work", "runs", "artifacts", ".fcode-artifacts",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "htmlcov",
    "dist", "build", ".cache",
}
_IGNORE_GLOBS = (
    "*.sqlite", "*.sqlite-wal", "*.sqlite-shm", "*.pyc", "*.pyo",
    "*.pem", "*.key", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "chat-config.json*", ".env", ".env.*", "*.log",
)


@dataclass(frozen=True)
class CopyResult:
    root: Path
    files: tuple[str, ...]
    bytes: int
    tree_hash: str
    limitations: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {
            "root": str(self.root),
            "files": list(self.files),
            "count": len(self.files),
            "bytes": self.bytes,
            "tree_hash": self.tree_hash,
            "limitations": list(self.limitations),
        }


def _ignored(name: str) -> bool:
    return name in _IGNORE_NAMES or any(fnmatch.fnmatch(name, pattern) for pattern in _IGNORE_GLOBS)


def _source_files(source: Path) -> tuple[list[Path], list[str]]:
    files: list[Path] = []
    limitations: list[str] = []
    for root, dirs, names in os.walk(source, followlinks=False):
        base = Path(root)
        dirs[:] = sorted(name for name in dirs if not _ignored(name))
        for name in sorted(names):
            if _ignored(name):
                continue
            path = base / name
            if path.is_symlink():
                # A copied symlink can point outside the target. Skip it and
                # make the limitation visible instead of silently following it.
                limitations.append(f"skipped symlink: {path.relative_to(source)}")
                continue
            if path.is_file():
                files.append(path)
    return files, limitations


def tree_hash(root: Path, relative_paths: list[str] | tuple[str, ...] | None = None) -> str:
    """SHA-256 over sorted relative paths and file bytes (no modes)."""
    root = Path(root)
    paths = [Path(item) for item in relative_paths] if relative_paths is not None else [
        path.relative_to(root) for path in _source_files(root)[0]
    ]
    digest = hashlib.sha256()
    for relative in sorted(paths, key=lambda item: item.as_posix()):
        path = root / relative
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def safe_copy_target(
    source: Path | str,
    destination: Path | str,
    *,
    max_files: int = COPY_MAX_FILES,
    max_bytes: int = COPY_MAX_BYTES,
) -> CopyResult:
    """Copy a tree with symlink, file-count and byte caps checked before copy."""
    source = Path(source).resolve()
    destination = Path(destination).resolve()
    if not source.is_dir():
        raise ValueError(f"target is not a directory: {source}")
    files, limitations = _source_files(source)
    if len(files) > max_files:
        raise ValueError(f"target has {len(files)} files; cap is {max_files}")
    total = 0
    for path in files:
        total += path.stat().st_size
        if total > max_bytes:
            raise ValueError(f"target exceeds {max_bytes} bytes")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)
    for path in files:
        relative = path.relative_to(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return CopyResult(
        root=destination,
        files=tuple(path.relative_to(source).as_posix() for path in files),
        bytes=total,
        tree_hash=tree_hash(destination),
        limitations=tuple(limitations),
    )


def environment_fingerprint() -> dict[str, str]:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "system": platform.system(),
        "executable": sys.executable,
    }
