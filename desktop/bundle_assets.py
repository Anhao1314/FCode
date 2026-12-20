"""Collect the desktop's read-only runtime and browser assets."""
from __future__ import annotations

import ast
import os
import shutil
import sys
from pathlib import Path

from runtime_identity import numeric_version

_EXCLUDE = {
    "__pycache__", "node_modules", "tests", "e2e", "docs", "test-results",
    "playwright-report", "work", "runs", "traces", "config",
    "secrets", "logs", "fixtures", "coverage", "venv",
}
_WEB = {
    ".html", ".js", ".mjs", ".css", ".svg", ".ico", ".png", ".webp",
    ".jpg", ".jpeg", ".gif", ".woff", ".woff2", ".ttf", ".wasm",
}


def stage_repo(root: Path, destination: Path) -> None:
    """Start fresh. Never copy the viewer wholesale: it may contain local state."""
    root = root.resolve()
    destination.mkdir(parents=True, exist_ok=False)
    for area in ("src", "viewer"):
        base = root / "flowcredit" / area
        if base.is_symlink() or not base.is_dir() or base.resolve() != base.absolute():
            raise ValueError(f"expected a physical source directory: {base}")
        for directory, dirs, names in os.walk(base):
            folder = Path(directory)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                             and d.lower() not in _EXCLUDE
                             and not (area == "viewer" and d.lower() == "memory")
                             and not (folder / d).is_symlink())
            for name in sorted(names):
                source = folder / name
                if name.startswith((".", "playwright.config.")) or source.is_symlink() or not source.is_file():
                    continue
                relative = source.relative_to(base)
                if area == "src":
                    if source.suffix != ".py":
                        continue
                elif not (source.suffix.lower() in _WEB
                          or (folder == base and source.suffix == ".py")
                          or relative.as_posix() == "icons/doodle/LICENSE"):
                    continue
                target = destination / "flowcredit" / area / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)


def stdlib_imports(staged: Path) -> list[str]:
    """PyInstaller cannot see the imports of Python sources shipped as data."""
    modules = set()
    for path in staged.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
                modules.add(node.module)
    return sorted(m for m in modules if m.split(".")[0] in sys.stdlib_module_names)


def windows_version(version: str) -> str:
    """Create a PyInstaller VERSIONINFO resource from the product version."""
    numeric = numeric_version(version)
    if not numeric:
        raise ValueError("Invalid FCode version")
    nums = (*map(int, numeric.split(".")), 0)
    if max(nums) > 65535:
        raise ValueError("Windows version component out of range")
    return f"""VSVersionInfo(
        ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0,
                          OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
        kids=[StringFileInfo([StringTable('040904B0', [
            StringStruct('ProductName', 'FCode'),
            StringStruct('FileDescription', 'FCode'),
            StringStruct('FileVersion', {version!r}),
            StringStruct('ProductVersion', {version!r})])]),
            VarFileInfo([VarStruct('Translation', [1033, 1200])])])"""
