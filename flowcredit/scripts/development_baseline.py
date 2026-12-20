"""Freeze or compare FCode's development files without modifying the Git index."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
ROOT_FILES = {".gitignore", "AGENTS.md", "CONTRIBUTING.md", "LICENSE", "README.md",
              "README.en.md", "mcp.json.example"}
PROJECT = set(""".github .gitignore GOVERNANCE.md README.md audit-rules audit.py
computer.json.example config demo.py desktop docs fixtures labs pyproject.toml
requirements-computer.txt scripts sft src tests viewer""".split())
# A historical relative link checked by check_docs.py, even in a restored tree.
DOC_PATCH = "flowcredit/work/chatgpt-dr06-20261209/FCode-UI-01-06-DR06-cumulative.patch"
# Public docs referenced by the root README; the historical prototype under
# archive/ and the committed benchmark evidence under flowcredit/artifacts/
# stay out of the snapshot except for these explicitly public entries.
PUBLIC_PATHS = {"archive/README.md", "flowcredit/artifacts/README.md"}
PUBLIC_PATHS.update("flowcredit/artifacts/runtime-benchmark/latest/" + name for name in (
    "summary.md", "summary.json", "run_manifest.json",
    "tasks/single-file-modify/workspace.diff", "tasks/single-file-modify/verifier.json",
    "tasks/model-success-verifier-reject/workspace.diff",
    "tasks/model-success-verifier-reject/verifier.json",
))
EXTENSIONS = set(""".css .example .html .js .json .md .mjs .patch .plist .png .py
.sh .spec .svg .toml .ts .txt .yaml .yml""".split())


def git(root, *args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=root).decode().strip("\n")


def allowed(name):
    path = Path(name)
    if (path.is_absolute() or not path.parts or ".." in path.parts or "\\" in name
            or path.as_posix() != name or ":" in name):
        return False
    if name in ROOT_FILES or name == DOC_PATCH or name in PUBLIC_PATHS:
        return True
    if not (path.parts[0] in {"desktop", "site", ".github"} or
            (len(path.parts) > 1 and path.parts[0] == "flowcredit" and path.parts[1] in PROJECT)):
        return False
    forbidden = {".git", "node_modules", "__pycache__", "runs", "test-results", "work",
                 "mcp.json", "computer.json", "chat-config.json", "credentials.json", "secrets.json"}
    if any(p.lower() in forbidden or p.lower().startswith((".env", ".aws", ".ssh"))
           or ".bak" in p.lower() for p in path.parts):
        return False
    return (path.suffix in EXTENSIONS or path.name in {".gitignore", "LICENSE"} or
            name == "flowcredit/fixtures/rea/demo-app/Contents/MacOS/evox")


def inventory(root):
    names = git(root, "ls-files", "-co", "--exclude-standard", "-z").split("\0")
    if (root / DOC_PATCH).exists():
        names.append(DOC_PATCH)
    result = {}
    for name in sorted(set(filter(allowed, names))):
        path = root / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"link in source: {name}")
        if path.exists():  # a tracked deletion stays absent
            if not path.is_file():
                raise ValueError(f"not a regular file: {name}")
            result[name] = (path.read_bytes(), bool(path.stat().st_mode & 0o111))
    return result


def describe(files):
    return {name: [hashlib.sha256(data).hexdigest(), executable]
            for name, (data, executable) in files.items()}


def difference(old, new):
    return {"added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k])}


def provenance(root):
    return {"head": git(root, "rev-parse", "HEAD"), "branch": git(root, "branch", "--show-current")}


def capture(root, output):
    origin = provenance(root)
    files = inventory(root)
    if "flowcredit/pyproject.toml" not in files or "flowcredit/src/flowagent/runtime/loop.py" not in files:
        raise ValueError("incomplete FCode root")
    manifest = dict(origin, version=1, files=describe(files))
    payload = io.BytesIO()
    with ZipFile(payload, "w") as archive:
        archive.writestr(ZipInfo("manifest.json"), json.dumps(manifest, sort_keys=True, indent=2))
        for name, (data, executable) in files.items():
            info = ZipInfo(name)
            info.external_attr = (0o100755 if executable else 0o100644) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    if origin != provenance(root) or files != inventory(root):
        raise ValueError("source changed during capture")
    with output.open("xb") as stream:
        stream.write(payload.getvalue())
    return hashlib.sha256(payload.getvalue()).hexdigest()


def read_snapshot(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("archive SHA-256 mismatch")
    with ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = archive.namelist()
        if (manifest["version"] != 1 or len(names) != len(set(names))
                or set(names) != {"manifest.json", *manifest["files"]}):
            raise ValueError("invalid archive inventory")
        files = {}
        for name in manifest["files"]:
            if not allowed(name):
                raise ValueError(f"unexpected path: {name}")
            files[name] = (archive.read(name), bool((archive.getinfo(name).external_attr >> 16) & 0o111))
        if describe(files) != manifest["files"]:
            raise ValueError("file digest or permissions mismatch")
    return manifest, files


def restore(files, target):
    target = target.absolute()
    if target.parent.resolve(strict=True) != target.parent:
        raise ValueError("use a physical destination directory")
    target.mkdir(mode=0o700)  # exclusive, including for empty directories
    for name, (data, executable) in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
        path.chmod(0o755 if executable else 0o644)
        if (path.read_bytes(), bool(path.stat().st_mode & 0o111)) != (data, executable):
            raise ValueError(f"restore mismatch: {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("capture", "verify", "compare", "restore"):
        cmd = commands.add_parser(action)
        cmd.add_argument("archive", type=Path)
        if action != "capture":
            cmd.add_argument("sha256")
        if action == "restore":
            cmd.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.action == "capture":
        print(capture(ROOT, args.archive))
        return 0
    manifest, files = read_snapshot(args.archive, args.sha256)
    if args.action == "compare":
        delta = difference(manifest["files"], describe(inventory(ROOT)))
        print(json.dumps(delta, indent=2))
        return int(any(delta.values()))
    if args.action == "restore":
        restore(files, args.destination)
    print(f"{args.action}: {len(files)} files, base commit {manifest['head']}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.CalledProcessError) as error:
        sys.exit(f"baseline: {error}")
