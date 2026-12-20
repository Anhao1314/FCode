"""Regression checks for development snapshots, using disposable sources only."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import development_baseline as baseline


class DevelopmentBaselineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "sample.zip"
        self.code = self.root / "flowcredit/src/flowagent/runtime/loop.py"
        self.code.parent.mkdir(parents=True)
        self.code.write_bytes(b"original\n")
        self.code.chmod(0o755)
        (self.root / "flowcredit/pyproject.toml").write_text("")
        self.names = ["flowcredit/pyproject.toml", self.code.relative_to(self.root).as_posix()]
        git = patch.object(baseline, "git", side_effect=lambda _, op, *args:
                           "\0".join(self.names) if op == "ls-files" else "fixed")
        git.start()
        self.addCleanup(git.stop)

    def test_deterministic_roundtrip_and_no_overwrite(self):
        digest = baseline.capture(self.root, self.archive)
        self.assertEqual(digest, baseline.capture(self.root, self.root / "two.zip"))
        with self.assertRaises(FileExistsError):
            baseline.capture(self.root, self.archive)
        self.code.write_text("later")
        manifest, files = baseline.read_snapshot(self.archive, digest)
        self.assertEqual(manifest["files"], baseline.describe(files))
        output = self.root / "restored"
        baseline.restore(files, output)
        self.assertEqual(baseline.inventory(output), files)
        self.assertTrue((output / self.names[1]).stat().st_mode & 0o111)
        with self.assertRaises(FileExistsError):
            baseline.restore(files, output)

    def test_snapshot_preserves_root_instructions_without_local_handoffs(self):
        guide = "FCode 协作约定\n".encode("utf-8")
        (self.root / "AGENTS.md").write_bytes(guide)
        work = self.root / "flowcredit/work"
        work.mkdir()
        (work / "ACTIVE.md").write_text("local")
        self.names.extend(["AGENTS.md", "flowcredit/work/ACTIVE.md"])
        digest = baseline.capture(self.root, self.archive)
        _, files = baseline.read_snapshot(self.archive, digest)
        self.assertNotIn("flowcredit/work/ACTIVE.md", files)
        output = self.root / "restored"
        baseline.restore(files, output)
        self.assertEqual((output / "AGENTS.md").read_bytes(), guide)

    def test_modified_archive(self):
        digest = baseline.capture(self.root, self.archive)
        self.archive.write_bytes(self.archive.read_bytes() + b"extra")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            baseline.read_snapshot(self.archive, digest)

    def test_unsafe_or_local_paths(self):
        for name in ("../x", "/x", "flowcredit/src/../x.py", "site/..\\evil.py",
                     "flowcredit/config/.env.json", "flowcredit/viewer/runs/1/meta.json",
                     "flowcredit/config/mcp.json", "flowcredit/viewer/chat.sqlite",
                     "flowcredit/work/candidate/tool.py", "AGENTS.md.bak-6.2"):
            self.assertFalse(baseline.allowed(name), name)

    def test_public_docs_and_artifacts_are_self_contained_but_bounded(self):
        for name in ("CONTRIBUTING.md", "README.en.md", "archive/README.md",
                     "flowcredit/artifacts/README.md",
                     "flowcredit/artifacts/runtime-benchmark/latest/summary.md",
                     "flowcredit/artifacts/runtime-benchmark/latest/run_manifest.json",
                     "flowcredit/artifacts/runtime-benchmark/latest/tasks/single-file-modify/workspace.diff",
                     "flowcredit/artifacts/runtime-benchmark/latest/tasks/model-success-verifier-reject/verifier.json"):
            self.assertTrue(baseline.allowed(name), name)
        for name in ("archive/node-prototype/AGENTS.md", "archive/node-prototype/package.json",
                     "flowcredit/artifacts/unreviewed.json", "flowcredit/artifacts/notes.diff",
                     "flowcredit/artifacts/runtime-benchmark/latest/private.json",
                     "flowcredit/artifacts/.env", "flowcredit/artifacts/node_modules/a.js",
                     "flowcredit/artifacts/runs/run-1/meta.json", "flowcredit/artifacts/work/x.md",
                     "flowcredit/artifacts/chat.sqlite", "flowcredit/artifacts/credentials.json"):
            self.assertFalse(baseline.allowed(name), name)

    def test_linked_source_rejected(self):
        link = self.code.with_name("alias.py")
        link.symlink_to(self.code)
        self.names.append(link.relative_to(self.root).as_posix())
        with self.assertRaisesRegex(ValueError, "link"):
            baseline.capture(self.root, self.archive)
        self.assertFalse(self.archive.exists())

    def test_concurrent_change_cannot_seal(self):
        files = baseline.inventory(self.root)
        with patch.object(baseline, "inventory", side_effect=[files, {}]):
            with self.assertRaisesRegex(ValueError, "changed"):
                baseline.capture(self.root, self.archive)
        self.assertFalse(self.archive.exists())

    def test_delta_includes_mode_additions_and_deletions(self):
        before = baseline.describe(baseline.inventory(self.root))
        self.code.chmod(0o644)
        self.names.remove("flowcredit/pyproject.toml")
        self.names.append("README.md")
        (self.root / "README.md").write_text("new")
        after = baseline.describe(baseline.inventory(self.root))
        self.assertEqual(baseline.difference(before, after), {
            "added": ["README.md"], "removed": ["flowcredit/pyproject.toml"],
            "changed": [self.names[0]],
        })
