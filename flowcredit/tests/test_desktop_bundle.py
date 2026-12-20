"""Exercise the same resource collector used by the desktop build."""
import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop"))
sys.path.insert(0, str(ROOT / "flowcredit/viewer"))
from bundle_assets import stage_repo, windows_version
from runtime_identity import numeric_version, read_product_version


class DesktopBundleTests(unittest.TestCase):
    def test_staged_entry_points_and_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "repo"
            stage_repo(ROOT, stage)
            for path in (ROOT / "flowcredit/src").rglob("*.py"):
                if not path.is_symlink() and "__pycache__" not in path.parts:
                    self.assertTrue((stage / path.relative_to(ROOT)).is_file(), path)
            viewer = stage / "flowcredit/viewer"
            self.assertTrue((viewer / "index.html").is_file())
            for name in ("app/review.js", "app/chat-ui.js", "audit/audit-view.js", "server.py"):
                self.assertTrue((viewer / name).is_file(), name)
            for module in viewer.rglob("*.js"):
                for ref in re.findall(r"""(?:from\s*|import\s*\(?\s*)["'](\.{1,2}/[^"'?#]+)""",
                                      module.read_text(encoding="utf-8")):
                    self.assertTrue((module.parent / ref).is_file(), f"{module.name} -> {ref}")
            version = read_product_version(stage)
            self.assertEqual(version, read_product_version(ROOT))
            self.assertTrue(version)
            self.assertIn(f"filevers=({version.replace('.', ', ')}, 0)", windows_version(version))
            spec = importlib.util.spec_from_file_location("desktop_shell", ROOT / "desktop/app.py")
            app = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(app)
            app.repo_root = lambda: stage
            self.assertEqual(app.Bridge().version(), version)

    def test_collect_new_modules_without_local_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tree = base / "source/flowcredit"
            include = ("src/flowagent/__init__.py", "viewer/new/sub/view.mjs",
                       "viewer/new/icon.svg", "viewer/new/layout.css", "viewer/app/lazy.js")
            exclude = ("viewer/chat-config.json", "viewer/runs/x/app.js", "viewer/.env",
                       "viewer/node_modules/x/mod.js", "viewer/tests/fixture.js",
                       "viewer/e2e/fake.html", "viewer/work/cache.js", "viewer/private.sqlite",
                       "viewer/.hidden/asset.js", "src/private.json", "src/extra.pyc")
            for name in include + exclude:
                f = tree / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(b"fixture")
            if sys.platform != "win32":
                (tree / "viewer/external.js").symlink_to(tree / "viewer/.env")
            out = base / "repo"
            stage_repo(tree.parent, out)
            actual = {f.relative_to(out / "flowcredit").as_posix() for f in out.rglob("*") if f.is_file()}
            self.assertEqual(actual, set(include))

    def test_invalid_version_cannot_turn_into_release_numbers(self):
        for value in ("", "unknown99", "3.2", "1.2.x3"):
            self.assertEqual(numeric_version(value), "")
            with self.assertRaises(ValueError):
                windows_version(value)
