"""Server-side read bounds for artifact and attachment paths.

The browser caps artifact responses at 512 KiB, but a client-side cap cannot
protect the host: the server used to call ``Path.read_bytes()`` first and check
the size afterwards (or not at all). These tests pin the bound at the sandbox
boundary and through the real HTTP route.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from server_harness import ConsoleServer, request  # noqa: E402
from bounded_io import BoundedReadError, read_bounded  # noqa: E402
from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.tools.general.sandbox import (  # noqa: E402
    WorkspaceSandbox,
    _read_limited,
)

LIMIT = 512 * 1024


class BoundedReaderRaceTests(unittest.TestCase):
    """A stat that lies small must not make the reader copy the whole file."""

    def _lying_stat(self, target: pathlib.Path):
        real_stat = pathlib.Path.stat

        def fake(path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            if path == target:
                return SimpleNamespace(st_size=1)
            return real_stat(path, *args, **kwargs)

        return mock.patch.object(pathlib.Path, "stat", fake)

    def test_shared_reader_reads_at_most_max_plus_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "big.bin"
            target.write_bytes(b"x" * (2 * 1024 * 1024))
            with self._lying_stat(target), mock.patch.object(
                pathlib.Path, "read_bytes",
                side_effect=AssertionError("unbounded read_bytes used"),
            ):
                with self.assertRaises(BoundedReadError) as raised:
                    read_bounded(target, 1024)
            self.assertEqual(raised.exception.bytes_read, 1025)
            self.assertEqual(raised.exception.max_bytes, 1024)

    def test_sandbox_reader_reads_at_most_max_plus_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "big.txt"
            target.write_bytes(b"x" * (2 * 1024 * 1024))
            with self._lying_stat(target), mock.patch.object(
                pathlib.Path, "read_bytes",
                side_effect=AssertionError("unbounded read_bytes used"),
            ):
                with self.assertRaises(AgentError) as raised:
                    _read_limited(target, "big.txt", 1024)
            self.assertEqual(raised.exception.code, "SANDBOX_FILE_TOO_LARGE")
            self.assertEqual(raised.exception.details["bytes"], 1025)
            self.assertEqual(raised.exception.details["max_bytes"], 1024)

    def test_small_file_still_reads_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "small.bin"
            target.write_bytes(b"hello")
            self.assertEqual(read_bounded(target, 1024), b"hello")


class SandboxReadBoundTests(unittest.TestCase):
    def test_bound_refuses_before_reading_and_default_stays_unbounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "big.txt").write_text("x" * (LIMIT + 1), encoding="utf-8")
            sandbox = WorkspaceSandbox(root)
            with self.assertRaises(AgentError) as raised:
                sandbox.read("big.txt", max_bytes=LIMIT)
            self.assertEqual(raised.exception.code, "SANDBOX_FILE_TOO_LARGE")
            self.assertEqual(raised.exception.details["bytes"], LIMIT + 1)
            # The default is unchanged for tools that intentionally read a
            # whole file; the bounded path is an explicit opt-in.
            record = sandbox.read("big.txt")
            self.assertEqual(record["bytes"], LIMIT + 1)


class ServerArtifactBoundTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = pathlib.Path(cls.tmp.name)
        runs = root / "runs"
        run_dir = runs / "run-artifact"
        (run_dir / "workspace").mkdir(parents=True)
        (run_dir / "meta.json").write_text(json.dumps({
            "id": "run-artifact",
            "template": "full",
            "objective": "artifact boundary",
            "status": "succeeded",
            "created": "2026-12-09T00:00:00Z",
            "rounds": 0,
            "events": 0,
        }), encoding="utf-8")
        (run_dir / "workspace" / "small.txt").write_text("ok\n", encoding="utf-8")
        (run_dir / "workspace" / "big.txt").write_text(
            "x" * (LIMIT + 1), encoding="utf-8")
        cls.server = ConsoleServer(
            runs_dir=runs, config_dir=root / "config", timeout=30)
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)

    def test_workspace_artifact_over_limit_is_refused_without_body(self) -> None:
        status, text = request(
            self.server.url("/api/runs/run-artifact/workspace/big.txt"))
        self.assertEqual(status, 413, text[:200])
        payload = json.loads(text)
        self.assertEqual(payload["error"], "SANDBOX_FILE_TOO_LARGE")
        self.assertEqual(payload["max_bytes"], LIMIT)
        self.assertNotIn("x" * 4096, text, "超限文件内容不得进入响应")

    def test_workspace_artifact_within_limit_still_reads(self) -> None:
        status, text = request(
            self.server.url("/api/runs/run-artifact/workspace/small.txt"))
        self.assertEqual(status, 200, text[:200])
        self.assertEqual(json.loads(text)["content"], "ok\n")


if __name__ == "__main__":
    unittest.main()
