"""Shared precondition semantics for write/edit approval previews.

An approval preview is more than display text: it binds the approved operation
to the exact file state and proposed bytes it was computed against. Chat and
Work both use these helpers so a failed preview can never authorize a write and
a drifted target is refused before dispatch.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "PREVIEW_ERROR_KEYS",
    "preview_failure",
    "preview_matches",
    "preview_problem",
]

PREVIEW_ERROR_KEYS = ("preview_error", "error")


def _is_sha256(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value.lower()))


def preview_failure(preview: Any) -> str:
    """The preview's own refusal message, if any (empty = none)."""
    if not isinstance(preview, dict):
        return "预览不可用"
    for key in PREVIEW_ERROR_KEYS:
        value = preview.get(key)
        if value:
            return str(value)
    return ""


def preview_problem(preview: Any) -> str:
    """Why a preview cannot bind a pre-state (empty string = valid).

    Both ``write_file`` and ``edit_file`` previews must carry a
    ``precondition`` (tool, normalized path, exists flag, before-digest) and
    the proposed ``content_sha256``. A preview with a refusal or missing
    precondition is not an approval basis.
    """
    if not isinstance(preview, dict):
        return "预览不可用"
    failure = preview_failure(preview)
    if failure:
        return failure
    precondition = preview.get("precondition")
    if not isinstance(precondition, dict):
        return "预览未记录文件前置状态"
    if precondition.get("kind") not in ("write_file", "edit_file"):
        return "预览前置操作类型无效"
    path = precondition.get("path")
    if (not isinstance(path, str) or not path or path.startswith("/")
            or any(part in ("", ".", "..") for part in path.split("/"))):
        return "预览前置路径无效"
    exists = precondition.get("exists")
    if not isinstance(exists, bool):
        return "预览前置存在标记无效"
    before = precondition.get("sha256_before")
    fingerprint = precondition.get("fingerprint")
    if exists and not _is_sha256(before):
        return "预览缺少生效前文件摘要"
    if not exists and before not in (None, ""):
        return "新建文件的前置摘要应为空"
    if exists:
        if (not isinstance(fingerprint, dict)
                or not all(isinstance(fingerprint.get(key), int)
                           for key in ("ino", "size", "mtime_ns", "ctime_ns"))):
            return "预览缺少生效前文件标识"
    elif fingerprint is not None:
        return "新建文件不应带生效前文件标识"
    if not _is_sha256(preview.get("content_sha256")):
        return "预览缺少写入后内容摘要"
    return ""


def preview_matches(first: Any, second: Any) -> bool:
    """Same target identity, pre-state and proposed content?"""
    if preview_problem(first) or preview_problem(second):
        return False
    left = first["precondition"]
    right = second["precondition"]
    if any(left.get(key) != right.get(key)
           for key in ("kind", "path", "exists", "sha256_before", "fingerprint")):
        return False
    return (str(first.get("content_sha256") or "")
            == str(second.get("content_sha256") or ""))
