"""Documentation freshness checks.

This is deliberately small: it catches the failures that make a README
lie without turning documentation into a second test suite.

* relative Markdown links must resolve;
* the root AGENTS.md must fit the runtime instruction loader;
* current product docs must mention the REA artifact adapter and the audit
  console;
* stale counts/claims that survived a migration are refused.

It does not execute the test suite. The maintained test-count convention
is to update the count after `python -m unittest discover -s tests -q`;
that command remains the source of truth.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _label(path: Path) -> str:
    """A fetchable name for paths both inside ROOT and at the monorepo root."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        try:
            return "../" + str(path.relative_to(ROOT.parent))
        except ValueError:
            return str(path)


GUIDE = ROOT.parent / "AGENTS.md"
CURRENT_DOCS = [
    ROOT.parent / "README.md",
    ROOT / "README.md",
    ROOT / "viewer" / "README.md",
    ROOT / "docs" / "integration-rea.md",
    ROOT / "docs" / "threat-model.md",
    ROOT / "docs" / "audit-methodology.md",
    ROOT / "docs" / "capability-map.md",
    ROOT / "docs" / "architecture-map.md",
]
MARKDOWN_FILES = sorted(
    {GUIDE, *CURRENT_DOCS, *ROOT.glob("docs/**/*.md"), ROOT / "audit-rules" / "README.md"}
)
LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
STALE = (
    "765 项",
    "唯一已实现",
    "审计台设计稿",
    "审计控制台 UI",
    "targets/repo.py` | **唯一",
)
REQUIRED = {
    ROOT.parent / "README.md": ("--adapter rea", "#/audit"),
    ROOT / "README.md": ("--adapter rea", "#/audit"),
    ROOT / "viewer" / "README.md": ("/api/audit/bundles", "/api/audit/rea/", "#/audit"),
}


def _relative_links(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        print(f"{path}: cannot read: {error}")
        return []
    links: list[str] = []
    for raw in LINK.findall(text):
        target = raw.strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        if not target or target.startswith(("#", "http://", "https://", "mailto:", "tel:")):
            continue
        target = target.split("#", 1)[0]
        if not target or target.startswith("/"):
            continue
        links.append(target.replace("%20", " "))
    return links


def check_links() -> list[str]:
    errors: list[str] = []
    for path in MARKDOWN_FILES:
        if path == GUIDE and (path.is_symlink() or not path.is_file()):
            continue  # check_project_guide reports this without following the link
        for target in _relative_links(path):
            resolved = (path.parent / target).resolve()
            if not resolved.exists():
                errors.append(f"{_label(path)}: missing link target {target}")
    return errors


def check_stale_claims() -> list[str]:
    errors: list[str] = []
    for path in CURRENT_DOCS:
        text = path.read_text(encoding="utf-8")
        for marker in STALE:
            if marker in text:
                errors.append(f"{_label(path)}: stale claim {marker!r}")
    return errors


def check_required_surface() -> list[str]:
    errors: list[str] = []
    for path, phrases in REQUIRED.items():
        text = path.read_text(encoding="utf-8")
        for phrase in phrases:
            if phrase not in text:
                errors.append(f"{_label(path)}: missing current surface {phrase!r}")
    rules = json.loads((ROOT / "audit-rules" / "index.json").read_text(encoding="utf-8"))
    if int(rules.get("version", 0)) < 7:
        errors.append("audit-rules/index.json: version must be >= 7 (REA + sidecar + OSV + runtime install + VIBE rules)")
    return errors


def check_project_guide(path: Path = GUIDE) -> list[str]:
    """Exercise the production reader without traversing local state or archives."""
    sys.path.insert(0, str(ROOT / "viewer"))
    try:
        from project_instructions import MAX_FILE_CHARS, collect_project_instructions
    finally:
        sys.path.pop(0)

    if path.is_symlink() or not path.is_file():
        return ["AGENTS.md: expected a regular file at the repository root"]
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "AGENTS.md").write_bytes(path.read_bytes())
        loaded = collect_project_instructions(tmp)
    if not loaded:
        return ["AGENTS.md: the runtime skipped the file"]
    if loaded[0].truncated:
        return [f"AGENTS.md: runtime truncates the guide (limit {MAX_FILE_CHARS} characters)"]
    return []


def main() -> int:
    errors = [*check_project_guide(), *check_links(), *check_stale_claims(), *check_required_surface()]
    if errors:
        for error in errors:
            print(error)
        print(f"documentation check failed: {len(errors)} issue(s)")
        return 1
    print(f"documentation check passed: {len(MARKDOWN_FILES)} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
