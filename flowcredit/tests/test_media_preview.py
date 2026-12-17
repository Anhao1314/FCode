"""Host-side preview transcoding: derived MP4 only, source stays byte-identical."""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "viewer"))

import media_preview  # noqa: E402


def _fake_ffmpeg(root: pathlib.Path) -> pathlib.Path:
    script = root / "fake-ffmpeg"
    script.write_text(
        "#!/bin/sh\n"
        "for last in \"$@\"; do :; done\n"
        "printf 'FAKE-MP4' > \"$last\"\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


class MediaPreviewTests(unittest.TestCase):
    def test_explicit_ffmpeg_path_is_honoured_and_invalid_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            script = _fake_ffmpeg(root)
            with mock.patch.dict(os.environ, {"FCODE_FFMPEG": str(script)}):
                self.assertEqual(media_preview.ffmpeg_executable(), str(script))
            with mock.patch.dict(os.environ, {"FCODE_FFMPEG": str(root / "missing")}):
                self.assertEqual(media_preview.ffmpeg_executable(), "")

    def test_preview_is_derived_and_source_is_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            script = _fake_ffmpeg(root)
            run_dir = root / "run-1"
            workspace = run_dir / "workspace"
            workspace.mkdir(parents=True)
            source = workspace / "rendered.avi"
            original = b"RIFF-original-avi"
            source.write_bytes(original)
            with mock.patch.dict(os.environ, {"FCODE_FFMPEG": str(script)}):
                ok, result = media_preview.ensure_preview(run_dir, source)
            self.assertTrue(ok, result)
            preview = pathlib.Path(result)
            self.assertTrue(preview.is_file())
            self.assertEqual(preview.read_bytes(), b"FAKE-MP4")
            self.assertEqual(preview.parent, run_dir / "media-previews")
            self.assertEqual(source.read_bytes(), original)

    def test_missing_ffmpeg_reports_unavailable_without_touching_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            run_dir = root / "run-1"
            workspace = run_dir / "workspace"
            workspace.mkdir(parents=True)
            source = workspace / "rendered.avi"
            source.write_bytes(b"RIFF-original-avi")
            with mock.patch.dict(os.environ, {"FCODE_FFMPEG": str(root / "missing")}):
                ok, error = media_preview.ensure_preview(run_dir, source)
            self.assertFalse(ok)
            self.assertIn("ffmpeg", str(error))
            self.assertEqual(source.read_bytes(), b"RIFF-original-avi")
            self.assertFalse((run_dir / "media-previews").exists())


if __name__ == "__main__":
    unittest.main()
