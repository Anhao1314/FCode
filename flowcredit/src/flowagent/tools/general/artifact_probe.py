"""Host-side probes for user-requested deliverables.

The runtime does not trust a filename or a model sentence as proof. A deliverable
passes only when the host can read the file inside the workspace and its bytes
match the requested kind: a real video container, a decodable image header, a
non-empty document, valid JSON/CSV, parseable HTML markup, or an existing file.
Video verification also requires a local FFmpeg decode of the original file.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from .video_probe import MAX_VIDEO_BYTES, inspect_frames

__all__ = [
    "CLASSIFY_EXTENSIONS",
    "evaluate_goal_deliverables",
    "probe_artifact",
]

_KIND_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "video": ("mp4", "webm", "mov", "mkv", "avi", "m4v"),
    "audio": ("mp3", "wav", "ogg", "m4a", "flac", "aac"),
    "image": ("png", "jpg", "jpeg", "webp", "bmp", "gif", "svg"),
    "document": ("md", "markdown", "txt", "pdf", "docx", "rtf"),
    "data": ("csv", "tsv", "json", "jsonl", "xlsx", "xls"),
    "web": ("html", "htm"),
}
_EXT_TO_KIND = {
    ext: kind for kind, exts in _KIND_EXTENSIONS.items() for ext in exts
}
CLASSIFY_EXTENSIONS = dict(_EXT_TO_KIND)

_SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", ".venv", "venv", "env", "test-results",
    "memory", "runs", "quality-frames", "project-copy",
}
_MAX_SCAN_FILES = 800
_MAX_HEAD = 8192
_MAX_JSON_BYTES = 4 * 1024 * 1024
_CANDIDATE_PROBE_LIMIT = 24


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(root: Path, relative: str) -> Path | None:
    text = str(relative or "").strip().replace("\\", "/")
    if not text or "\x00" in text:
        return None
    while text.startswith("./"):
        text = text[2:]
    posix = PurePosixPath(text)
    if (posix.is_absolute() or not posix.parts or text.startswith("~")
            or any(part in ("", ".", "..") for part in posix.parts)):
        return None
    target = root
    for part in posix.parts:
        target = target / part
        if target.is_symlink():
            return None
    try:
        resolved = target.resolve()
        root_resolved = root.resolve()
    except OSError:
        return None
    if root_resolved not in resolved.parents:
        return None
    return resolved


def _visible_files(root: Path) -> list[str]:
    root = Path(root)
    if not root.is_dir():
        return []
    found: list[str] = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        dirnames[:] = sorted(
            name for name in dirnames
            if name not in _SKIP_DIRS
            and not (current / name).is_symlink()
            and not name.startswith(".")
        )
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = current / name
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            found.append(rel)
            if len(found) >= _MAX_SCAN_FILES:
                return found
    return found


def _text_head(path: Path, limit: int = _MAX_HEAD) -> str:
    try:
        return path.read_bytes()[:limit].decode("utf-8", errors="replace")
    except OSError:
        return ""


def _probe_kind(path: Path, kind: str) -> tuple[bool, str, str]:
    """Return (verified, format, reason) for one file and requested kind."""
    try:
        size = path.stat().st_size
    except OSError as error:
        return False, "", f"无法读取文件: {error.strerror or error}"
    if size <= 0:
        return False, "", "文件为空"
    try:
        with path.open("rb") as handle:
            head = handle.read(_MAX_HEAD)
    except OSError as error:
        return False, "", f"无法读取文件: {error.strerror or error}"
    ext = path.suffix.lower().lstrip(".")

    if kind == "video":
        if ext in ("mp4", "m4v") and len(head) >= 12 and head[4:8] == b"ftyp":
            return True, "mp4", ""
        if ext == "mov" and len(head) >= 12 and (head[4:8] == b"ftyp" or head[4:8] == b"moov"):
            return True, "mov", ""
        if ext in ("webm", "mkv") and head.startswith(b"\x1a\x45\xdf\xa3"):
            return True, ext, ""
        if ext == "avi" and head[:4] == b"RIFF" and head[8:12] == b"AVI ":
            return True, "avi", ""
        return False, "", f"不是可识别的视频容器（.{ext or '无扩展名'} 文件头不匹配）"

    if kind == "audio":
        if ext == "mp3" and (head.startswith(b"ID3") or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)):
            return True, "mp3", ""
        if ext == "wav" and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return True, "wav", ""
        if ext == "ogg" and head.startswith(b"OggS"):
            return True, "ogg", ""
        if ext == "flac" and head.startswith(b"fLaC"):
            return True, "flac", ""
        if ext in ("m4a", "aac") and len(head) >= 12 and head[4:8] == b"ftyp":
            return True, ext, ""
        if ext == "aac" and len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF0) == 0xF0:
            return True, "aac", ""
        return False, "", f"不是可识别的音频格式（.{ext or '无扩展名'} 文件头不匹配）"

    if kind == "image":
        if ext == "png" and head.startswith(b"\x89PNG\r\n\x1a\n"):
            return True, "png", ""
        if ext in ("jpg", "jpeg") and head.startswith(b"\xff\xd8\xff"):
            return True, "jpeg", ""
        if ext == "gif" and (head.startswith(b"GIF87a") or head.startswith(b"GIF89a")):
            return True, "gif", ""
        if ext == "webp" and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
            return True, "webp", ""
        if ext == "bmp" and head[:2] == b"BM":
            return True, "bmp", ""
        if ext == "svg":
            text = head.decode("utf-8", errors="replace").lower()
            if "<svg" in text:
                return True, "svg", ""
            return False, "", "SVG 文件缺少 <svg> 根元素"
        return False, "", f"不是可识别的图片（.{ext or '无扩展名'} 文件头不匹配）"

    if kind == "document":
        if ext == "pdf":
            return (True, "pdf", "") if head.startswith(b"%PDF-") else (False, "", "PDF 文件头不匹配")
        if ext == "docx":
            return (True, "docx", "") if head.startswith(b"PK\x03\x04") else (False, "", "DOCX 容器文件头不匹配")
        if ext in ("md", "markdown", "txt", "rtf"):
            text = _text_head(path)
            if not text.strip():
                return False, "", "文档内容为空"
            return True, ext, ""
        return False, "", f"不是可识别的文档格式（.{ext or '无扩展名'}）"

    if kind == "data":
        if ext == "json":
            if size > _MAX_JSON_BYTES:
                return True, "json", ""
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False, "", "JSON 无法解析"
            return True, "json", ""
        if ext == "jsonl":
            first = next((line for line in _text_head(path).splitlines() if line.strip()), "")
            if not first:
                return False, "", "JSONL 内容为空"
            try:
                json.loads(first)
            except ValueError:
                return False, "", "JSONL 首行不是合法 JSON"
            return True, "jsonl", ""
        if ext in ("csv", "tsv"):
            text = _text_head(path)
            if not text.strip():
                return False, "", "数据文件内容为空"
            return True, ext, ""
        if ext == "xlsx":
            return (True, "xlsx", "") if head.startswith(b"PK\x03\x04") else (False, "", "XLSX 容器文件头不匹配")
        if ext == "xls":
            return (True, "xls", "") if head.startswith(b"\xd0\xcf\x11\xe0") else (False, "", "XLS 文件头不匹配")
        return False, "", f"不是可识别的数据文件（.{ext or '无扩展名'}）"

    if kind == "web":
        text = _text_head(path).lower()
        if ext not in ("html", "htm"):
            return False, "", f"不是 HTML 网页（.{ext or '无扩展名'}）"
        if not text.strip():
            return False, "", "网页内容为空"
        if any(marker in text for marker in ("<html", "<!doctype", "<body", "<script", "<svg")):
            return True, "html", ""
        return False, "", "HTML 文件缺少可解析的页面标记"

    if kind == "file":
        return True, ext or "file", ""
    return False, "", f"未知交付物类型: {kind}"


def probe_artifact(root: str | Path, relative: str, kind: str = "", *, deadline: float | None = None) -> dict[str, Any]:
    """Probe one workspace-relative artifact without following symlinks."""
    root_path = Path(root)
    target = _inside(root_path, relative)
    if target is None or not target.is_file() or target.is_symlink():
        return {
            "path": str(relative or ""), "kind": kind, "bytes": 0, "sha256": "",
            "verified": False, "format": "", "probe": "host",
            "reason": "文件不存在或不在工作区内",
        }
    ext = target.suffix.lower().lstrip(".")
    effective_kind = kind or _EXT_TO_KIND.get(ext, "file")
    try:
        size = target.stat().st_size
        if effective_kind == "video" and size > MAX_VIDEO_BYTES:
            return {"path": relative, "kind": "video", "bytes": size, "sha256": "",
                    "verified": False, "format": "", "probe": "host",
                    "reason": "原视频超过 512 MiB 验收上限"}
        digest = _sha256(target)
    except OSError as error:
        return {
            "path": str(relative or ""), "kind": effective_kind, "bytes": 0,
            "sha256": "", "verified": False, "format": "", "probe": "host",
            "reason": f"无法读取文件: {error.strerror or error}",
        }
    verified, fmt, reason = _probe_kind(target, effective_kind)
    details = {}
    if verified and effective_kind == "video":
        timeout = deadline - time.monotonic() if deadline is not None else 8.0
        metrics, reason = inspect_frames(target, fmt, timeout)
        try:
            if _inside(root_path, relative) != target or _sha256(target) != digest:
                reason = "验收期间视频内容发生变化，请重新验证"
        except OSError:
            reason = "视频在验收期间变为不可读"
        verified = not reason
        details = {"probe": "host-video-frames", "video": metrics}
    return {
        "path": str(relative or ""),
        "kind": effective_kind,
        "bytes": size,
        "sha256": digest,
        "verified": bool(verified),
        "format": fmt,
        "probe": "host-header",
        **details,
        "reason": reason,
    }


def _artifact_summary(root: Path, files: Iterable[str]) -> list[dict[str, Any]]:
    artifacts: list[dict[str, Any]] = []
    for rel in list(files)[:12]:
        target = _inside(root, rel)
        if target is None or not target.is_file() or target.is_symlink():
            continue
        try:
            size = target.stat().st_size
        except OSError:
            continue
        ext = target.suffix.lower().lstrip(".")
        kind = _EXT_TO_KIND.get(ext, "file" if ext else "")
        artifacts.append({"path": rel, "kind": kind, "bytes": size})
    return artifacts


def evaluate_goal_deliverables(
    root: str | Path,
    contract: dict[str, Any] | None,
    *,
    ignore_kinds: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Evaluate every required deliverable against the live workspace.

    Returns a chain-safe status object with ``satisfied``, per-deliverable
    verdicts, missing list, a concise summary and an inventory of workspace
    artifacts (so intermediate outputs stay visible without being mistaken for
    the requested result).
    """
    if not isinstance(contract, dict) or not contract.get("deliverables"):
        return None
    root_path = Path(root)
    ignored = {str(item) for item in ignore_kinds}
    files = _visible_files(root_path)
    required_rows: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    verified_rows: list[dict[str, Any]] = []
    all_active_satisfied = True
    deadline = time.monotonic() + 12.0

    for item in contract.get("deliverables") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "file")
        path_hint = str(item.get("path") or "")
        label = str(item.get("label") or kind)
        entry = {
            "id": str(item.get("id") or kind),
            "kind": kind,
            "label": label,
            "path": path_hint,
            "required": bool(item.get("required", True)),
        }
        if kind in ignored:
            entry.update({
                "status": "delegated",
                "reason": "由对应专项校验器独立验收",
                "evidence": None,
            })
            required_rows.append(entry)
            continue
        extensions = tuple(
            str(ext).lower().lstrip(".")
            for ext in (item.get("extensions") or _KIND_EXTENSIONS.get(kind, ()))
        )
        candidates: list[str]
        if path_hint:
            direct = _inside(root_path, path_hint)
            candidates = (
                [path_hint] if direct is not None and direct.is_file() and not direct.is_symlink()
                else []
            )
        else:
            candidates = [
                rel for rel in files
                if rel.rsplit(".", 1)[-1].lower() in extensions
            ]
        probes: list[dict[str, Any]] = []
        chosen: dict[str, Any] | None = None
        for rel in candidates[:_CANDIDATE_PROBE_LIMIT]:
            if kind == "video" and time.monotonic() >= deadline:
                break
            probe = probe_artifact(root_path, rel, kind, deadline=deadline)
            probes.append(probe)
            if probe["verified"]:
                chosen = probe
                break
        if chosen is not None:
            entry.update({
                "status": "verified",
                "reason": "",
                "evidence": {
                    "path": chosen["path"],
                    "kind": chosen["kind"],
                    "bytes": chosen["bytes"],
                    "sha256": chosen["sha256"],
                    "format": chosen["format"],
                    "probe": chosen["probe"],
                    **({"video": chosen["video"]} if "video" in chosen else {}),
                },
            })
            required_rows.append(entry)
            verified_rows.append(dict(entry))
            continue
        all_active_satisfied = False
        if candidates:
            detail = probes[0].get("reason") if probes else "候选文件无法校验"
            entry.update({
                "status": "unverified",
                "reason": str(detail or "候选文件未通过宿主校验"),
                "evidence": probes[0] if probes else None,
            })
            message = (
                f"{label}候选文件未通过宿主校验：{candidates[0]}（{detail}）"
            )
        else:
            ext_text = "/".join(extensions) if extensions else kind
            where = f" {path_hint}" if path_hint else ""
            entry.update({
                "status": "missing",
                "reason": "工作区内没有匹配该交付物的文件",
                "evidence": None,
            })
            message = f"缺少必需交付物：{label}{where}（可接受格式 {ext_text}）"
        missing.append({
            "id": entry["id"],
            "kind": kind,
            "label": label,
            "path": path_hint,
            "status": entry["status"],
            "message": message,
        })
        required_rows.append(entry)

    artifacts = _artifact_summary(root_path, files)
    available_paths = [item["path"] for item in artifacts[:8]]
    if not missing:
        verified_text = "、".join(
            str((row.get("evidence") or {}).get("path") or row["label"])
            for row in verified_rows
        ) or "无额外交付物"
        summary = f"用户目标已通过宿主校验：{verified_text}"
    else:
        missing_text = "、".join(str(item["label"]) for item in missing)
        summary = f"用户目标尚未完成：缺少 {missing_text}"
        if any(item["status"] == "unverified" for item in missing):
            summary = "用户目标尚未完成：" + "；".join(item["message"] for item in missing)
        if available_paths:
            summary += f"；工作区已有 { '、'.join(available_paths[:5]) }（未验收为最终交付物）"
    return {
        "version": str(contract.get("version") or ""),
        "statement": str(contract.get("statement") or ""),
        "satisfied": bool(all_active_satisfied and not missing),
        "required": required_rows,
        "verified": verified_rows,
        "missing": missing,
        "artifacts": artifacts,
        "artifact_count": len(files),
        "summary": summary[:600],
    }
