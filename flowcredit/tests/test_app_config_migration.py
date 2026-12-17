"""Config-directory migration: renaming the product must not orphan providers.

``app_config_dir()`` changed its macOS/Windows directory name from FCode to
FixAccept in the brand rename. Existing installs keep their providers (API
keys, prices, default model) in ``chat-config.json`` under the old directory,
so the new location migrates it once: owner-only copy, no overwrite, and the
contents are never echoed.
"""

from __future__ import annotations

import os
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "viewer"))

import console_common  # noqa: E402


@unittest.skipUnless(
    sys.platform == "darwin" or os.name == "nt",
    "the legacy config directory only exists on macOS/Windows; Linux kept ~/.config/fcode",
)
class ConfigMigrationTests(unittest.TestCase):
    def _legacy_dir(self, home: pathlib.Path) -> pathlib.Path:
        legacy = home / "Library" / "Application Support" / "FCode"
        legacy.mkdir(parents=True, exist_ok=True)
        return legacy

    def test_legacy_chat_config_is_migrated_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            legacy = self._legacy_dir(home)
            payload = '{"version": 1, "providers": {}, "default_model": "deepseek"}'
            (legacy / "chat-config.json").write_text(payload, encoding="utf-8")

            target = pathlib.Path(tmp) / "new-config"
            with mock.patch.dict(os.environ, {"FCODE_CONFIG_DIR": str(target)}), \
                    mock.patch("pathlib.Path.home", return_value=home):
                base = console_common.app_config_dir()

            migrated = base / "chat-config.json"
            self.assertTrue(migrated.is_file())
            self.assertEqual(migrated.read_text(encoding="utf-8"), payload)
            self.assertEqual(stat.S_IMODE(migrated.stat().st_mode), 0o600)

    def test_skip_flag_prevents_migration_for_isolated_test_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            legacy = self._legacy_dir(home)
            (legacy / "chat-config.json").write_text('{"real": true}', encoding="utf-8")

            target = pathlib.Path(tmp) / "new-config"
            with mock.patch.dict(os.environ, {
                "FCODE_CONFIG_DIR": str(target),
                "FCODE_SKIP_LEGACY_CONFIG_MIGRATION": "1",
            }), mock.patch("pathlib.Path.home", return_value=home):
                base = console_common.app_config_dir()

            self.assertFalse((base / "chat-config.json").exists(),
                             "an isolated config dir must not import real provider keys")

    def test_existing_target_is_never_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            legacy = self._legacy_dir(home)
            (legacy / "chat-config.json").write_text('{"old": true}', encoding="utf-8")

            target = pathlib.Path(tmp) / "new-config"
            target.mkdir(parents=True)
            (target / "chat-config.json").write_text('{"new": true}', encoding="utf-8")

            with mock.patch.dict(os.environ, {"FCODE_CONFIG_DIR": str(target)}), \
                    mock.patch("pathlib.Path.home", return_value=home):
                console_common.app_config_dir()

            self.assertEqual(
                (target / "chat-config.json").read_text(encoding="utf-8"),
                '{"new": true}',
            )

    def test_no_legacy_directory_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            home.mkdir()
            target = pathlib.Path(tmp) / "new-config"
            with mock.patch.dict(os.environ, {"FCODE_CONFIG_DIR": str(target)}), \
                    mock.patch("pathlib.Path.home", return_value=home):
                base = console_common.app_config_dir()
            self.assertFalse((base / "chat-config.json").exists())


if __name__ == "__main__":
    unittest.main()
