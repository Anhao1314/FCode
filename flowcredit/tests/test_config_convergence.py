"""Project Convergence 01: one reachable provider config across product surfaces.

The desktop shell used to read ``Application Support/FCode/config/chat-config.json``
while the CLI/default path used ``Application Support/FixAccept/chat-config.json``;
an older DeepSeek block could sit in ``Application Support/FCode/chat-config.json``.
The completion contract is: normal desktop shares the canonical config path,
and legacy files are merged without overwriting explicit operator values.
"""

from __future__ import annotations

import json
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
from desktop.app import configure_desktop_environment  # noqa: E402


def _document(*providers: str, default: str = "kimi") -> dict:
    blocks = {}
    for key in providers:
        blocks[key] = {
            "api_key": f"key-{key}",
            "model": f"model-{key}" if key != "deepseek" else "deepseek-flash",
            "input_price_microusd_per_mtok": 100,
            "output_price_microusd_per_mtok": 200,
            "price_as_of": "2026-12-15",
            "price_source": "test",
        }
    return {"version": "fcode.chat-config/v1", "providers": blocks, "default_model": default}


@unittest.skipUnless(
    sys.platform == "darwin" or os.name == "nt",
    "legacy Application Support layout exists on macOS/Windows only",
)
class ProviderConfigConvergenceTests(unittest.TestCase):
    def test_existing_target_merges_missing_provider_without_overwriting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            legacy = home / "Library" / "Application Support" / "FCode"
            target_dir = home / "Library" / "Application Support" / "FixAccept"
            legacy.mkdir(parents=True)
            target_dir.mkdir(parents=True)
            # Desktop's old split: target only had Kimi, FCode root had DeepSeek.
            (legacy / "chat-config.json").write_text(
                json.dumps(_document("kimi", "deepseek", default="deepseek")), encoding="utf-8",
            )
            target = target_dir / "chat-config.json"
            target.write_text(
                json.dumps({
                    "version": "fcode.chat-config/v1",
                    "providers": {
                        "kimi": {"api_key": "operator-kimi", "model": "kimi-keep",
                                 "input_price_microusd_per_mtok": 11,
                                 "output_price_microusd_per_mtok": 22,
                                 "price_as_of": "2026-12-15", "price_source": "operator"},
                    },
                    "default_model": "kimi",
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"FCODE_SKIP_LEGACY_CONFIG_MIGRATION": "0"}), \
                    mock.patch("pathlib.Path.home", return_value=home):
                console_common._migrate_legacy_config(target_dir)
            merged = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(set(merged["providers"]), {"kimi", "deepseek"})
            self.assertEqual(merged["providers"]["kimi"]["api_key"], "operator-kimi")
            self.assertEqual(merged["providers"]["kimi"]["model"], "kimi-keep")
            self.assertEqual(
                merged["providers"]["deepseek"]["api_key"], "key-deepseek",
            )
            self.assertEqual(
                merged["providers"]["deepseek"]["model"], "deepseek-flash",
            )
            self.assertEqual(merged["default_model"], "kimi",
                             "an existing explicit default is not changed")
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_desktop_shares_canonical_config_and_portable_stays_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = pathlib.Path(tmp) / "state"
            env: dict[str, str] = {}
            configure_desktop_environment(state, env)
            self.assertEqual(env["FCODE_RUNS_DIR"], str(state / "runs"))
            self.assertNotIn("FCODE_CONFIG_DIR", env)
            portable: dict[str, str] = {"FCODE_DATA_DIR": str(state)}
            configure_desktop_environment(state, portable)
            self.assertEqual(portable["FCODE_CONFIG_DIR"], str(state / "config"))
            explicit: dict[str, str] = {
                "FCODE_DATA_DIR": str(state),
                "FCODE_CONFIG_DIR": str(state / "custom-config"),
            }
            configure_desktop_environment(state, explicit)
            self.assertEqual(explicit["FCODE_CONFIG_DIR"], str(state / "custom-config"))

    def test_skip_flag_never_merges_or_creates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp) / "home"
            legacy = home / "Library" / "Application Support" / "FCode"
            target_dir = home / "Library" / "Application Support" / "FixAccept"
            legacy.mkdir(parents=True)
            target_dir.mkdir(parents=True)
            (legacy / "chat-config.json").write_text(
                json.dumps(_document("deepseek")), encoding="utf-8",
            )
            target = target_dir / "chat-config.json"
            with mock.patch.dict(os.environ, {"FCODE_SKIP_LEGACY_CONFIG_MIGRATION": "1"}), \
                    mock.patch("pathlib.Path.home", return_value=home):
                console_common._migrate_legacy_config(target_dir)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
