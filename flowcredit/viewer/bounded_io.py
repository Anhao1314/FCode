"""Bounded file reads for HTTP-served artifacts and media.

``Path.stat().st_size`` followed by ``read_bytes()`` is not a bound: the file
can grow between the two calls, so the server would still allocate the whole
new file before rejecting it. This reader never asks for more than
``max_bytes + 1`` bytes and reports the actual number inspected.
"""

from __future__ import annotations

from pathlib import Path

CHUNK = 64 * 1024


class BoundedReadError(Exception):
    """The file is larger than the caller's ceiling."""

    def __init__(self, path: Path, max_bytes: int, bytes_read: int) -> None:
        super().__init__(f"{path} exceeds {max_bytes} bytes")
        self.path = path
        self.max_bytes = max_bytes
        self.bytes_read = bytes_read


def read_bounded(path: Path, max_bytes: int) -> bytes:
    """Read at most ``max_bytes + 1`` bytes; reject if the bound is crossed.

    The pre-read ``stat`` is only a fast refusal. The loop itself enforces the
    ceiling, so a file that grows after the stat cannot make this function read
    the whole file. A post-read ``stat`` catches growth at the exact boundary
    without reading any more bytes.
    """
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    reported = path.stat().st_size
    if reported > max_bytes:
        raise BoundedReadError(path, max_bytes, reported)

    data = bytearray()
    with path.open("rb") as handle:
        while len(data) <= max_bytes:
            chunk = handle.read(min(CHUNK, max_bytes + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
    if len(data) > max_bytes:
        raise BoundedReadError(path, max_bytes, len(data))

    # A growth race can land exactly on the boundary after the loop's last
    # read; the size check catches it without allocating the grown file.
    if path.stat().st_size > max_bytes:
        raise BoundedReadError(path, max_bytes, max_bytes + 1)
    return bytes(data)
