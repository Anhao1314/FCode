"""One explicit identity for the running FCode product.

The server historically overloaded --repo as workspace root, runtime source and
audit root, while the frontend was whatever directory contained server.py. A
viewer checkout could therefore claim "runtime from ..." while Python had
already imported `flowagent` from a sibling/other checkout.

This module makes the five roots explicit and computes deterministic source
digests from the files actually loaded. Identity verification is fail-closed:
callers refuse live mode when loaded `flowagent`/`flowaudit` modules do not
live under the expected runtime source root.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Any

__all__ = [
    "PACKAGE_NAMES",
    "build_identity",
    "loaded_package_records",
    "numeric_version",
    "package_mismatches",
    "read_product_version",
    "resolve_source_root",
]

#: The executable product runtime is flowagent. flowaudit is a separate audit
#: package that an auditor process may intentionally load from its own host
#: checkout while replaying a copied target; it is not part of the runtime
#: identity check.
PACKAGE_NAMES = ("flowagent",)
_KEY_MODULES = (
    "flowagent",
    "flowagent.chat_answer",
    "flowagent.chat",
    "flowagent.runtime.loop",
    "flowagent.tools.general.sandbox",
    "flowagent.tools.general.world",
)

_FRONTEND_SUFFIXES = {
    ".html", ".css", ".js", ".mjs", ".json", ".svg", ".png", ".woff2", ".ico",
}
_FRONTEND_SKIP_DIRS = {
    "node_modules", "__pycache__", "tests", "e2e", "docs", "runs", "work",
    "test-results", "memory",
}
_FRONTEND_SKIP_FILES = {
    "chat.sqlite", "artifacts.sqlite", "projects.sqlite", "scheduler.sqlite",
    "governance.sqlite", "governance-chat.sqlite", "chat-memory.sqlite",
    "governance-chat-memory.sqlite",
}


def resolve_source_root(root: str | Path) -> Path | None:
    """Find the checkout's `<...>/src` containing flowagent/__init__.py."""
    base = Path(root).expanduser().resolve()
    for candidate in (base / "flowcredit" / "src", base / "src", base):
        if (candidate / "flowagent" / "__init__.py").is_file():
            return candidate.resolve()
    return None


def read_product_version(root: str | Path) -> str:
    """Read the single product version from ``flowagent.__version__``.

    Used by the runtime identity, desktop shell and PyInstaller recipes so no
    second hardcoded version literal has to be kept in sync. Returns "" when
    the source tree or the declaration is unavailable (fail closed).
    """
    source = resolve_source_root(root)
    if source is None:
        return ""
    init = source / "flowagent" / "__init__.py"
    try:
        match = re.search(
            r"^__version__\s*=\s*['\"]([^'\"]+)['\"]",
            init.read_text(encoding="utf-8"), re.I | re.M,
        )
    except OSError:
        return ""
    return match.group(1) if match else ""


def numeric_version(version: str) -> str:
    """Dot-separated numeric form for Apple bundle metadata (``0.3.13``)."""
    match = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)(?:[-+][0-9A-Za-z.-]+)?", version or "")
    return match.group(1) if match else ""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_digest(
    root: Path,
    *,
    include=None,
    skip_dirs: set[str] | None = None,
    limit: int = 4_000,
) -> dict[str, Any]:
    """Deterministic digest over regular, non-symlink files under root."""
    root = Path(root)
    digest = hashlib.sha256()
    count = 0
    truncated = False
    skip = skip_dirs or set()
    if not root.is_dir():
        return {"digest": "", "fileCount": 0, "truncated": False}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in skip and not (Path(directory) / name).is_symlink()
        )
        for name in sorted(filenames):
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            if skip and any(part in skip for part in path.relative_to(root).parts[:-1]):
                continue
            relative = path.relative_to(root).as_posix()
            if include is not None and not include(relative, path):
                continue
            if count >= limit:
                truncated = True
                break
            try:
                file_hash = _sha256_file(path)
            except OSError:
                continue
            digest.update(f"{relative}\0{file_hash}\n".encode("utf-8"))
            count += 1
        if truncated:
            break
    return {"digest": digest.hexdigest(), "fileCount": count, "truncated": truncated}


def _runtime_file(relative: str, path: Path) -> bool:
    return path.suffix == ".py" and "__pycache__" not in path.parts


def _frontend_file(relative: str, path: Path) -> bool:
    if path.name in _FRONTEND_SKIP_FILES or path.suffix == ".sqlite":
        return False
    if path.name.startswith(".") and path.suffix not in {".well-known"}:
        return False
    return path.suffix.lower() in _FRONTEND_SUFFIXES


def _runtime_tree(root: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    count = 0
    version = ""
    for package in PACKAGE_NAMES:
        base = root / package
        if not base.is_dir():
            continue
        if package == "flowagent":
            version = read_product_version(root)
        tree = _tree_digest(base, include=_runtime_file)
        digest.update(f"{package}\0{tree['digest']}\n".encode("utf-8"))
        count += int(tree["fileCount"])
    return {"digest": digest.hexdigest(), "fileCount": count, "version": version}


def loaded_package_records(
    package_names: tuple[str, ...] | list[str] = PACKAGE_NAMES,
    *,
    modules: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Return every loaded package module's actual source file."""
    source = modules if modules is not None else sys.modules
    records: list[dict[str, str]] = []
    for name in sorted(source):
        if name not in package_names and not any(
            name.startswith(package + ".") for package in package_names
        ):
            continue
        module = source[name]
        filename = getattr(module, "__file__", None)
        if not isinstance(filename, str) or not filename:
            continue
        try:
            resolved = str(Path(filename).resolve())
        except OSError:
            resolved = filename
        records.append({"name": name, "file": resolved})
    return records


def package_mismatches(
    runtime_src: Path | None,
    records: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Records whose actual loaded file is outside the expected runtime source."""
    if runtime_src is None:
        return [dict(record, expected="") for record in records]
    root = Path(runtime_src).resolve()
    mismatches: list[dict[str, str]] = []
    for record in records:
        try:
            actual = Path(record["file"]).resolve()
            inside = actual == root or root in actual.parents
        except OSError:
            inside = False
        if not inside:
            mismatches.append({**record, "expected": str(root)})
    return mismatches


def _state_roots(runs_dir: Path, config_dir: Path) -> dict[str, str]:
    state_root = Path(runs_dir).expanduser().resolve().parent
    return {
        "state": str(state_root),
        "runs": str(Path(runs_dir).expanduser().resolve()),
        "config": str(Path(config_dir).expanduser().resolve()),
        "memory": str(state_root / "memory"),
        "audit": str(state_root / "audit"),
        "evolution": str(state_root / "evolution"),
    }


def build_identity(
    *,
    workspace_root: str | Path | None,
    runtime_root: str | Path | None,
    frontend_root: str | Path,
    runs_dir: str | Path,
    config_dir: str | Path,
    loaded_modules: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Build the health/startup identity from expected and actually loaded code."""
    requested_runtime = str(Path(runtime_root).expanduser().resolve()) if runtime_root else ""
    expected_src = resolve_source_root(runtime_root) if runtime_root else None
    records = loaded_modules if loaded_modules is not None else loaded_package_records()
    mismatches = package_mismatches(expected_src, records)
    pkg_record = next((item for item in records if item["name"] == "flowagent"), {})
    actual_package_file = pkg_record.get("file", "")
    loaded_files = {item["name"]: item["file"] for item in records}
    key_modules = [
        {"name": name, "file": loaded_files.get(name, "")}
        for name in _KEY_MODULES if loaded_files.get(name)
    ]
    if mismatches:
        status = "mismatch"
    elif expected_src is not None and pkg_record:
        status = "ok"
    else:
        status = "unavailable"
    runtime_tree = _runtime_tree(expected_src) if expected_src is not None else {
        "digest": "", "fileCount": 0, "version": "",
    }
    frontend = Path(frontend_root).expanduser().resolve()
    frontend_tree = _tree_digest(
        frontend, include=_frontend_file, skip_dirs=_FRONTEND_SKIP_DIRS,
    )
    # The HTTP handlers and governance services live alongside the static app.
    # They are not part of flowagent or the browser asset digest.
    server_tree = _tree_digest(
        frontend, include=_runtime_file, skip_dirs=_FRONTEND_SKIP_DIRS,
    )
    # flowaudit runs in a child process, outside the loaded-module check.
    audit_tree = _tree_digest(expected_src / "flowaudit", include=_runtime_file) if expected_src else {}
    runtime_summary = {
        "requested": requested_runtime,
        "resolved": str(expected_src) if expected_src is not None else "",
        "packageFile": actual_package_file,
        "version": runtime_tree["version"],
        "digest": runtime_tree["digest"],
        "fileCount": runtime_tree["fileCount"],
        "loadedModuleCount": len(records),
        "keyModules": key_modules,
    }
    frontend_summary = {
        "path": str(frontend),
        "entry": str(frontend / "server.py"),
        "digest": frontend_tree["digest"],
        "fileCount": frontend_tree["fileCount"],
        "truncated": frontend_tree["truncated"],
    }
    workspace = str(Path(workspace_root).expanduser().resolve()) if workspace_root else ""
    build_digest = hashlib.sha256(
        f"{workspace}\0{runtime_summary['digest']}\0{frontend_summary['digest']}\0"
        f"{server_tree['digest']}\0{audit_tree.get('digest', '')}\0{runtime_summary['version']}".encode("utf-8")
    ).hexdigest()
    return {
        "schemaVersion": 1,
        "status": status,
        "workspaceRoot": workspace,
        "runtimeRoot": runtime_summary,
        "frontendRoot": frontend_summary,
        "serverRoot": {"path": str(frontend), **server_tree},
        "auditRuntime": audit_tree,
        "stateRoot": _state_roots(Path(runs_dir), Path(config_dir)),
        "build": {
            "id": build_digest[:32],
            "digest": build_digest,
            "product": "FCode",
            "version": runtime_summary["version"],
        },
        "mismatches": mismatches,
    }


def mismatch_summary(identity: dict[str, Any]) -> str:
    mismatches = identity.get("mismatches") or []
    if not mismatches:
        return ""
    sample = mismatches[0]
    return (
        f"loaded {sample.get('name')} from {sample.get('file')} outside expected "
        f"{sample.get('expected') or '(unknown runtime root)'}"
    )
