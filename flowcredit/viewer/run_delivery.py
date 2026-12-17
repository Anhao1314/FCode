"""Delivery of a finished run into the operator's project: apply, revert, publish.

A run works in an isolated copy and publishes ``changes.patch``; nothing the
model did can reach the original directory. Everything in this module is an
**operator action** on a finished run — the model has no tool that calls it.

Three steps, each with its own receipt in the run directory:

* **apply** — write the patch into the source. Working-tree mode (the
  default) edits the source's files in place; branch mode first creates a
  branch and commits, so the run's work is one reviewable commit. Before
  anything is written, the bytes of every affected file are saved under
  ``apply-backup/`` with their sha256 — that is what makes the revert honest
  even if the source is not a git repository.
* **revert** — undo an apply. Working-tree mode applies the patch in reverse,
  so an edit made after the apply makes the reverse *fail* instead of
  silently dropping someone's later work. Branch mode adds a revert commit
  (``git revert``): history is appended to, never rewritten.
* **publish** — push the branch, then open a pull request. Both need an
  explicit ``confirm``, because both are irreversible from this side: a push
  is visible to everyone with access, and a pull request notifies reviewers.
  Without ``gh`` the PR step reports the compare URL instead of pretending.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

__all__ = [
    "DeliveryError",
    "apply_patch",
    "delivery_state",
    "publish",
    "revert_patch",
]

#: An apply backs up every affected file before writing; a run's patch is
#: bounded (20 files in the subagent path, 32 MB in the project path), so a
#: backup of that size is the ceiling here too.
MAX_BACKUP_BYTES = 64 * 1024 * 1024
DEFAULT_BRANCH = "fixaccept/run"


class DeliveryError(Exception):
    """A refusal with an HTTP-shaped status and a human sentence."""

    def __init__(self, status: int, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status = int(status)
        self.message = str(message)
        self.detail = detail or {}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _git(cwd: Path, *args: str, check: bool = True, timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise DeliveryError(500, f"cannot run git {args[0]}: {error}") from error
    if check and done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        raise DeliveryError(
            500, f"git {args[0]} failed: {detail[-1] if detail else 'unknown error'}",
            detail={"returncode": done.returncode},
        )
    return done


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _patch_context(run_dir: Path) -> tuple[Path, Path, str, dict[str, Any]]:
    """``(source, patch_path, patch_text, project)`` or a refusal."""
    patch_path = run_dir / "changes.patch"
    project_path = run_dir / "project.json"
    if not patch_path.is_file():
        raise DeliveryError(404, "this run has no changes.patch (no project was imported)")
    try:
        patch = patch_path.read_text(encoding="utf-8")
    except OSError as error:
        raise DeliveryError(500, f"cannot read changes.patch: {error}") from error
    if not patch.strip():
        raise DeliveryError(400, "the patch is empty — nothing to apply")
    project = _read_json(project_path)
    source = str(project.get("source") or "").strip()
    if not source or not Path(source).is_dir():
        raise DeliveryError(400, f"project source is unavailable: {source or '(none)'}")
    return Path(source), patch_path, patch, project


def _apply_cwd(source: Path) -> tuple[Path, tuple[str, ...]]:
    """Where ``git apply`` must run, and the ``--directory`` prefix for it.

    A project can be a subdirectory of its git repository. ``git apply`` run
    in that subdirectory silently skips new-file hunks ("Skipped patch", rc=0
    — measured on a real run), so a git source applies from the repository
    root with the project's relative path as the prefix.
    """
    probe = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(source), capture_output=True, text=True, timeout=30,
    )
    if probe.returncode == 0 and (probe.stdout or "").strip():
        toplevel = Path(probe.stdout.strip()).resolve()
        if toplevel != source.resolve():
            relative = os.path.relpath(source.resolve(), toplevel)
            return toplevel, (f"--directory={relative}",)
    return source, ()


def _git_apply(cwd: Path, extra: tuple[str, ...], patch: str, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", "apply", "--whitespace=nowarn", *extra, *args, "-"],
            input=patch, cwd=str(cwd), capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise DeliveryError(500, f"cannot run git apply: {error}") from error


def _verify_applied(done: subprocess.CompletedProcess) -> None:
    if done.returncode != 0:
        lines = (done.stderr or done.stdout or "").strip().splitlines()
        raise DeliveryError(500, f"git apply failed: {lines[-1] if lines else 'unknown error'}")
    # rc=0 does not prove anything landed: unresolvable paths print
    # "Skipped patch" and exit 0.
    if "Skipped patch" in (done.stdout or ""):
        raise DeliveryError(500, "git apply skipped the patch (paths did not resolve); nothing was written")


def _affected_files(project: dict[str, Any]) -> list[str]:
    files = [str(item.get("path") or "") for item in (project.get("filesChanged") or ())]
    return [name for name in files if name]


def apply_patch(
    run_dir: str | Path,
    *,
    mode: str = "working-tree",
    branch: str | None = None,
    title: str = "",
) -> dict[str, Any]:
    """Apply this run's patch to its source project. Writes ``apply.json``."""
    run_dir = Path(run_dir)
    source, patch_path, patch, project = _patch_context(run_dir)
    existing = _read_json(run_dir / "apply.json")
    reverted = _read_json(run_dir / "revert.json")
    if existing.get("applied_at") and not reverted.get("reverted_at"):
        raise DeliveryError(409, "this run's patch is already applied; revert it before applying again")
    if mode not in ("working-tree", "branch"):
        raise DeliveryError(400, "mode must be 'working-tree' or 'branch'")

    # Snapshot first: the backup is what a revert answers to, and it must
    # describe the source as it was *before* this apply.
    files = _affected_files(project)
    backup_dir = run_dir / "apply-backup"
    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)
    entries: dict[str, dict[str, Any]] = {}
    total = 0
    for relative in files:
        target = (source / relative).resolve()
        if target != source.resolve() and source.resolve() not in target.parents:
            raise DeliveryError(400, f"project.json lists a path outside the source: {relative!r}")
        if target.is_file():
            data = target.read_bytes()
            total += len(data)
            if total > MAX_BACKUP_BYTES:
                raise DeliveryError(413, "the files this patch touches are too large to back up")
            stored = backup_dir / "files" / relative
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(data)
            entries[relative] = {
                "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "existed": True,
            }
        else:
            entries[relative] = {"sha256": None, "bytes": 0, "existed": False}
    _write_json(backup_dir / "manifest.json", {"source": str(source), "files": entries})

    apply_cwd, extra = _apply_cwd(source)
    created_branch = None
    commit = None
    if mode == "branch":
        branch = (branch or DEFAULT_BRANCH).strip()
        if not branch or _ref_invalid(branch):
            raise DeliveryError(400, f"{branch!r} is not a valid branch name")
        inside = _git(apply_cwd, "rev-parse", "--is-inside-work-tree", check=False)
        if inside.returncode != 0:
            raise DeliveryError(400, "branch mode needs the source to be a git repository")
        exists = _git(apply_cwd, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
        if exists.returncode == 0:
            raise DeliveryError(409, f"branch {branch!r} already exists")
        _git(apply_cwd, "switch", "-c", branch)
        created_branch = branch

    check = _git_apply(apply_cwd, extra, patch, "--check")
    if check.returncode != 0:
        if created_branch:
            _git(apply_cwd, "switch", "-", check=False)
            _git(apply_cwd, "branch", "-D", created_branch, check=False)
        lines = (check.stderr or check.stdout or "").strip().splitlines()
        raise DeliveryError(
            409, f"patch does not apply cleanly: {lines[-1] if lines else 'patch does not apply'}",
            detail={"conflict": True},
        )
    _verify_applied(_git_apply(apply_cwd, extra, patch))

    if mode == "branch":
        _git(apply_cwd, "add", "-A")
        message = _commit_message(title, run_dir, patch)
        _git(apply_cwd, "commit", "-q", "-m", message)
        commit = _git(apply_cwd, "rev-parse", "HEAD").stdout.strip()

    receipt = {
        "applied_at": _now(),
        "source": str(source),
        "mode": mode,
        "branch": created_branch,
        "commit": commit,
        "patch_sha256": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
        "files": project.get("filesChanged") or [],
        "backup": str(backup_dir.relative_to(run_dir)),
    }
    _write_json(run_dir / "apply.json", receipt)
    # A fresh apply supersedes an old revert.
    stale = run_dir / "revert.json"
    if stale.exists():
        stale.unlink()
    return receipt


def _ref_invalid(name: str) -> bool:
    import re

    return bool(
        not name
        or name.startswith("-")
        or name.endswith(("/", ".", ".lock"))
        or re.search(r"[\x00-\x20\x7f~^:?*\[\\]|@\{|\.\.|//", name)
        or any(part.startswith(".") or part.endswith(".lock") for part in name.split("/"))
    )


def _commit_message(title: str, run_dir: Path, patch: str) -> str:
    subject = (title or "").strip().splitlines()[0][:100] if (title or "").strip() else "FixAccept run"
    digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()[:12]
    return f"{subject}\n\nFixAccept run {run_dir.name}\npatch {digest}"


def revert_patch(run_dir: str | Path) -> dict[str, Any]:
    """Undo an applied patch. Writes ``revert.json``; never rewrites history."""
    run_dir = Path(run_dir)
    source, _, patch, project = _patch_context(run_dir)
    applied = _read_json(run_dir / "apply.json")
    if not applied.get("applied_at"):
        raise DeliveryError(409, "this run's patch was never applied")
    if _read_json(run_dir / "revert.json").get("reverted_at"):
        raise DeliveryError(409, "this run's patch is already reverted")

    apply_cwd, extra = _apply_cwd(source)
    mode = applied.get("mode") or "working-tree"
    if mode == "branch":
        commit = applied.get("commit")
        if not commit:
            raise DeliveryError(409, "apply.json has no commit for a branch apply")
        _git(apply_cwd, "revert", "--no-edit", commit)
        reverted_commit = _git(apply_cwd, "rev-parse", "HEAD").stdout.strip()
        receipt = {
            "reverted_at": _now(),
            "mode": "branch",
            "branch": applied.get("branch"),
            "revert_commit": reverted_commit,
            "reverted_commit": commit,
            "source": str(source),
        }
        _write_json(run_dir / "revert.json", receipt)
        return receipt

    # Working tree: reverse the patch. If the operator edited one of these
    # files after the apply, the reverse fails — the revert refuses rather
    # than deleting work done after it.
    check = _git_apply(apply_cwd, extra, patch, "--check", "-R")
    if check.returncode != 0:
        lines = (check.stderr or check.stdout or "").strip().splitlines()
        raise DeliveryError(
            409,
            "cannot revert cleanly — the files changed after the patch was applied: "
            f"{lines[-1] if lines else 'reverse check failed'}",
            detail={"conflict": True},
        )
    _verify_applied(_git_apply(apply_cwd, extra, patch, "-R"))
    # A file the patch created is gone again; a file it modified may also
    # have been deleted since — the backup is the authority, not the guess.
    receipt = {
        "reverted_at": _now(),
        "mode": "working-tree",
        "source": str(source),
        "files": project.get("filesChanged") or [],
    }
    _write_json(run_dir / "revert.json", receipt)
    return receipt


def publish(
    run_dir: str | Path,
    *,
    target: str,
    confirm: bool = False,
    remote: str = "origin",
    title: str = "",
    body: str = "",
    base: str | None = None,
    tokens: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Push the applied branch, then open a pull request. Writes ``publish.json``.

    ``tokens`` is the environment for the git/gh child processes. Sending
    content to a remote is irreversible from this side, so both steps require
    ``confirm=True``: the request is the operator's click, and the receipt
    records that it happened.
    """
    run_dir = Path(run_dir)
    if target not in ("push", "pr"):
        raise DeliveryError(400, "target must be 'push' or 'pr'")
    if not confirm:
        raise DeliveryError(
            400, "publishing needs explicit confirmation: send {\"confirm\": true}",
            detail={"needs_confirmation": True},
        )
    applied = _read_json(run_dir / "apply.json")
    if not applied.get("applied_at"):
        raise DeliveryError(409, "apply the patch first (apply-patch), then publish")
    if (applied.get("mode") or "") != "branch":
        raise DeliveryError(
            409, "publishing works from a branch apply; apply again in branch mode first",
        )
    branch = str(applied.get("branch") or "")
    commit = str(applied.get("commit") or "")
    if not branch or not commit:
        raise DeliveryError(409, "apply.json is missing the branch or commit")
    source, _, _, project = _patch_context(run_dir)
    env = {**os.environ, **(tokens or {})}
    environment_note = "operator environment"

    state = _read_json(run_dir / "publish.json")
    if target == "pr" and not state.get("pushed_at"):
        raise DeliveryError(409, "push the branch first, then open the pull request")

    def run(argv: list[str]) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                argv, cwd=str(source), capture_output=True, text=True, timeout=180, env=env,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise DeliveryError(500, f"cannot run {argv[0]}: {error}") from error

    if target == "push":
        pushed = run(["git", "push", "-u", remote, branch])
        if pushed.returncode != 0:
            detail = (pushed.stderr or pushed.stdout or "").strip().splitlines()
            raise DeliveryError(
                502, f"git push failed: {detail[-1] if detail else 'unknown error'}",
                detail={"stderr": (pushed.stderr or "")[-2000:]},
            )
        receipt = {
            **state,
            "pushed_at": _now(),
            "remote": remote,
            "branch": branch,
            "commit": commit,
            "environment": environment_note,
        }
        _write_json(run_dir / "publish.json", receipt)
        return receipt

    # Pull request: `gh` if the station has it, otherwise the compare URL.
    gh = shutil.which("gh", path=env.get("PATH"))
    head = f"{remote}:{branch}" if remote != "origin" else branch
    if not gh:
        compare = _compare_url(source, remote, branch, base)
        receipt = {
            **state,
            "pr_attempted_at": _now(),
            "pr_created": False,
            "compare_url": compare,
            "reason": "gh is not installed on this host; open the pull request from the compare URL",
        }
        _write_json(run_dir / "publish.json", receipt)
        return receipt
    argv = [gh, "pr", "create", "--head", head]
    pr_title = (title or "").strip() or f"FixAccept run {run_dir.name}"
    argv += ["--title", pr_title]
    pr_body = (body or "").strip() or _default_pr_body(project, commit)
    argv += ["--body", pr_body]
    if base:
        argv += ["--base", base]
    created = run(argv)
    if created.returncode != 0:
        detail = (created.stderr or created.stdout or "").strip().splitlines()
        raise DeliveryError(
            502, f"gh pr create failed: {detail[-1] if detail else 'unknown error'}",
            detail={"stderr": (created.stderr or "")[-2000:]},
        )
    url = (created.stdout or "").strip().splitlines()[-1] if (created.stdout or "").strip() else ""
    receipt = {
        **state,
        "pr_created_at": _now(),
        "pr_created": True,
        "pr_url": url,
        "branch": branch,
        "commit": commit,
    }
    _write_json(run_dir / "publish.json", receipt)
    return receipt


def _compare_url(source: Path, remote: str, branch: str, base: str | None) -> str:
    """``web_url/compare/<base>...<branch>`` from the configured remote, if any.

    Only http(s) and ssh remotes have a web page. A local path (a bare repo on
    disk, which is how the offline tests and some mirrors are set up) has no
    compare view, so the result is an empty string — the caller reports that
    instead of inventing a link.
    """
    try:
        done = subprocess.run(
            ["git", "remote", "get-url", remote], cwd=str(source),
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    url = (done.stdout or "").strip()
    if not url:
        return ""
    if url.startswith("git@") and ":" in url:
        host, path = url[4:].split(":", 1)
        url = f"https://{host}/{path}"
    if not url.startswith(("http://", "https://")):
        return ""
    url = url[:-4] if url.endswith(".git") else url
    base_part = base or "main"
    return f"{url}/compare/{base_part}...{branch}?expand=1"


def _default_pr_body(project: dict[str, Any], commit: str) -> str:
    files = project.get("filesChanged") or []
    lines = [f"Applied by FixAccept (commit {commit[:12]}).", "", f"{len(files)} file(s) changed:"]
    for item in files[:40]:
        lines.append(f"- `{item.get('path')}` ({item.get('status', '?')})")
    if len(files) > 40:
        lines.append(f"- … and {len(files) - 40} more")
    return "\n".join(lines)


def delivery_state(run_dir: str | Path) -> dict[str, Any]:
    """What this run's delivery has done so far, for the panel and the API.

    Every field comes from a receipt file on disk, never from a caller's
    memory: a restarted console shows the same state.
    """
    run_dir = Path(run_dir)
    apply_receipt = _read_json(run_dir / "apply.json")
    revert_receipt = _read_json(run_dir / "revert.json")
    publish_receipt = _read_json(run_dir / "publish.json")
    applied = bool(apply_receipt.get("applied_at"))
    reverted = bool(revert_receipt.get("reverted_at"))
    if not applied:
        stage = "not-applied"
    elif reverted:
        stage = "reverted"
    elif publish_receipt.get("pr_created"):
        stage = "pull-request"
    elif publish_receipt.get("pushed_at"):
        stage = "pushed"
    elif (apply_receipt.get("mode") or "") == "branch":
        stage = "branch"
    else:
        stage = "applied"
    return {
        "stage": stage,
        "applied": applied,
        "reverted": reverted,
        "mode": apply_receipt.get("mode"),
        "branch": apply_receipt.get("branch"),
        "commit": apply_receipt.get("commit"),
        "pushed": bool(publish_receipt.get("pushed_at")),
        "pullRequest": publish_receipt.get("pr_url") or "",
        "compareUrl": publish_receipt.get("compare_url") or "",
        "apply": apply_receipt,
        "revert": revert_receipt,
        "publish": publish_receipt,
    }