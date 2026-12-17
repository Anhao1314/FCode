"""Host-side preview transcoding for browser-incompatible deliverables.

The workspace file stays byte-identical (and keeps its verified hash). A
browser-playable MP4 preview is written under ``runs/<id>/media-previews/``,
keyed by the source content SHA-256, and served only to the same origin.

FFmpeg is an optional host tool: set ``FCODE_FFMPEG`` or have ``ffmpeg`` on
PATH / in Homebrew's usual locations. When absent, the preview endpoint returns
an explicit 415 and the UI falls back to the original-file link; it never
pretends an unplayable file is playable.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import threading
from pathlib import Path

__all__ = [
    "BROWSER_VIDEO_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "ensure_preview",
    "ffmpeg_executable",
    "preview_path",
]

#: Browsers play these containers directly; no host transcoding is needed.
BROWSER_VIDEO_EXTENSIONS = frozenset({".mp4", ".webm"})
#: Deliverable video containers that get a derived browser preview.
VIDEO_EXTENSIONS = frozenset({".mp4", ".webm", ".mov", ".m4v", ".mkv", ".avi"})
PREVIEW_CACHE_DIR = "media-previews"
_PREVIEW_LOCK = threading.Lock()
_FFMPEG_CANDIDATES = (
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
)


def ffmpeg_executable() -> str:
    """Resolve a local ffmpeg; an explicit invalid FCODE_FFMPEG fails closed."""
    configured = os.environ.get("FCODE_FFMPEG", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return ""
    found = shutil.which("ffmpeg")
    if found:
        return found
    for candidate in _FFMPEG_CANDIDATES:
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def preview_path(run_dir: Path, source: Path) -> Path:
    """Stable derived-file path for one workspace video."""
    return run_dir / PREVIEW_CACHE_DIR / f"{_file_sha256(source)}.mp4"


def _encode(source: Path, destination: Path, ffmpeg: str) -> tuple[bool, str]:
    # Hardware H.264 first (fast on macOS, available in compact builds); x264
    # is the portable fallback. Preview audio is optional because many generated
    # clips have no audio stream.
    attempts = (
        ["-c:v", "h264_videotoolbox", "-b:v", "2M"],
        ["-c:v", "libx264", "-crf", "23"],
    )
    temp = destination.with_name(f"{destination.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    errors: list[str] = []
    for encode_args in attempts:
        command = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source),
            *encode_args,
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            "-f", "mp4",
            str(temp),
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=180,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(str(error)[:200])
            continue
        if result.returncode == 0 and temp.is_file() and temp.stat().st_size > 0:
            os.replace(temp, destination)
            return True, ""
        detail = (result.stderr or result.stdout or f"ffmpeg exited {result.returncode}").strip()
        errors.append(detail[:240])
        try:
            temp.unlink()
        except OSError:
            pass
    return False, "; ".join(error for error in errors if error)[:500]


def ensure_preview(run_dir: Path, source: Path) -> tuple[bool, Path | str]:
    """Return ``(ok, preview_path | error_message)`` for a workspace video."""
    try:
        destination = preview_path(run_dir, source)
    except OSError as error:
        return False, f"无法读取视频: {error}"
    with _PREVIEW_LOCK:
        if destination.is_file() and destination.stat().st_size > 0:
            return True, destination
        ffmpeg = ffmpeg_executable()
        if not ffmpeg:
            return False, "未配置 ffmpeg（设置 FCODE_FFMPEG 或将 ffmpeg 加入 PATH）"
        destination.parent.mkdir(parents=True, exist_ok=True)
        ok, error = _encode(source, destination, ffmpeg)
        if ok:
            return True, destination
        return False, error or "视频转码失败"
