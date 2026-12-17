"""Bounded, local decode of original video bytes. No preview cache or vision claims."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

MAX_VIDEO_BYTES = 512 * 1024 * 1024
_MAX_FRAMES = 360
_DEMUXER = {"mp4": "mov", "mov": "mov", "webm": "matroska",
            "mkv": "matroska", "avi": "avi"}


def decoder() -> str:
    configured = os.environ.get("FCODE_FFMPEG", "").strip()
    candidates = [configured] if configured else [
        shutil.which("ffmpeg"), "/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg",
    ]
    for name in candidates:
        if name and Path(name).is_absolute() and Path(name).is_file() and os.access(name, os.X_OK):
            return name
    return ""


def inspect_frames(path: Path, fmt: str, timeout: float = 8.0) -> tuple[dict[str, Any], str]:
    """Sample decoded frames, reporting technical evidence only.

    Force a local demuxer and ignore cover art. Read only two numeric fields
    from the filter graph, never user-supplied container metadata or logs.
    """
    binary = decoder()
    if not binary:
        return {}, "未找到宿主 FFmpeg，无法验证视频画面"
    if timeout <= 0:
        return {}, "视频验证时间已用尽"
    # A limited-range luminance scale gives black a consistent value of 16.
    filters = (
        "scale=96:54:flags=area:out_range=tv,format=yuv420p,signalstats,"
        "metadata=print:key=lavfi.signalstats.YMAX:file=-,"
        "metadata=print:key=lavfi.signalstats.YDIF:file=-"
    )
    try:
        result = subprocess.run([
            binary, "-nostdin", "-v", "error", "-xerror", "-threads", "1",
            "-max_alloc", "134217728", "-protocol_whitelist", "file",
            "-f", _DEMUXER[fmt], "-i", str(path.resolve()), "-map", "0:V:0",
            "-an", "-sn", "-dn", "-vf", filters, "-frames:v", str(_MAX_FRAMES),
            "-vsync", "0", "-f", "null", "-",
        ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=min(8.0, timeout), check=False)
    except subprocess.TimeoutExpired:
        return {}, "视频解码超时，未能验证画面"
    except OSError:
        return {}, "宿主 FFmpeg 无法启动"
    if result.returncode:
        return {}, "视频无法完整解码采样，请重新编码并检查原文件"
    values: dict[bytes, list[float]] = {b"YMAX": [], b"YDIF": []}
    for line in result.stdout.splitlines():
        field, _, raw = line.partition(b"=")
        key = field.removeprefix(b"lavfi.signalstats.")
        if key in values:
            try:
                value = float(raw)
            except ValueError:
                return {}, "视频帧统计无效"
            if not math.isfinite(value) or not 0 <= value <= 255:
                return {}, "视频帧统计越界"
            values[key].append(value)
    peaks, changes = values[b"YMAX"], values[b"YDIF"]
    if not 2 <= len(peaks) <= _MAX_FRAMES or len(changes) != len(peaks):
        return {}, "未获得至少两帧有效视频画面"
    metrics = {"sampledFrames": len(peaks), "peakLuma": int(max(peaks)),
               "maxLumaDeltaMicros": round(max(changes[1:]) * 1_000_000), "scope": "decoded-sample"}
    if max(peaks) <= 19:
        return metrics, "视频采样画面全黑或接近全黑，请检查渲染与帧写入"
    if max(changes[1:]) < 0.05:
        return metrics, "视频采样帧未检测到明显变化，请检查动画和编码"
    return metrics, ""
