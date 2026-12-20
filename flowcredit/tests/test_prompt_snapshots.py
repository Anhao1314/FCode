"""Prompt assets are versioned, byte-snapshotted and indexed.

A prompt change is a behaviour change: it must bump the profile version, update
this file's golden constants in the same commit, and be reflected in
``docs/prompt-catalog.md``. This is the non-finance counterpart of the finance
SFT golden hash in ``test_domain_prompt.py``.
"""

from __future__ import annotations

import hashlib
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import CHAT_SYSTEM_PROMPT  # noqa: E402
from flowagent.providers.prompt import PROMPT_PROFILES  # noqa: E402

#: key -> (version, utf-8 byte length, sha256)
EXPECTED = {
    "finance": (
        "fcode.prompt/v10", 726,
        "ec0ba6d412b34fbb60682a0bd07bb8d4d233e3b0b728863a1f1cdc5b69693408",
    ),
    "general": (
        # v17: evidence is optional and must be omitted unless a real read sha256 exists.
        "fcode.prompt/general-v17", 4369,
        "84ee08ca6baeb00456dbc8825945484224dbcb9b5d033f0524737962f0e3dc8f",
    ),
    "general-fast": (
        "fcode.prompt/general-fast-v9", 5015,
        "387c44c6cf049ea99d2a83b69a262e829a529cd6c45fecc7d3d6a2035a87e34f",
    ),
    "general-fast-native": (
        "fcode.prompt/general-fast-native-v9", 5073,
        "6ac70c7d4149b74359a6b9635df78a18680a2b358ab0d1998587cbe3b850b348",
    ),
    "motion-render": (
        "fcode.prompt/motion-render-v14", 3287,
        "2af7f3f639d8977bca6f072a5ee8a6cb85d658107193f705390d441fe723ae23",
    ),
    "motion-canvas": (
        "fcode.prompt/motion-canvas-v1", 1308,
        "5657f3dfbfdc343b8be8ee4027e0746716911c428a17099bb520526510cff8cf",
    ),
    "capability-motion": (
        "fcode.prompt/capability-motion-v7", 2647,
        "7762372f56ee7ade397dbdfad2f7b4b3765cd39bbfde091271d57d69f7115dd7",
    ),
}

CHAT_SHA256 = "625dda385e8ebc9a9008ea5a24c11f3b17b1a47313d9a9684f5658b23090a13b"
CHAT_BYTES = 2610


class PromptSnapshotTests(unittest.TestCase):
    def test_profile_versions_and_bytes_are_pinned(self) -> None:
        self.assertEqual(set(PROMPT_PROFILES), set(EXPECTED))
        for key, (version, size, digest) in EXPECTED.items():
            profile = PROMPT_PROFILES[key]
            data = profile.system.encode("utf-8")
            self.assertEqual(profile.version, version, key)
            self.assertEqual(len(data), size, key)
            self.assertEqual(hashlib.sha256(data).hexdigest(), digest, key)

    def test_chat_prompt_bytes_are_pinned(self) -> None:
        data = CHAT_SYSTEM_PROMPT.encode("utf-8")
        self.assertEqual(len(data), CHAT_BYTES)
        self.assertEqual(hashlib.sha256(data).hexdigest(), CHAT_SHA256)

    def test_catalog_lists_every_profile(self) -> None:
        catalog = (ROOT / "docs" / "prompt-catalog.md").read_text(encoding="utf-8")
        for key, (version, _, _) in EXPECTED.items():
            self.assertIn(f"`{key}`", catalog)
            self.assertIn(version, catalog)

    def test_general_contract_no_longer_calls_additions_fatal(self) -> None:
        system = PROMPT_PROFILES["general"].system
        self.assertNotIn("不要使用 additions", system)
        self.assertIn("部分接受", system)
        self.assertIn("additions", system)

    def test_chat_contract_matches_approval_tools(self) -> None:
        self.assertNotIn("不能写文件", CHAT_SYSTEM_PROMPT)
        self.assertIn("审批", CHAT_SYSTEM_PROMPT)
        self.assertIn("写文件", CHAT_SYSTEM_PROMPT)
        self.assertIn("执行提案", CHAT_SYSTEM_PROMPT)
        self.assertIn("mcp__", CHAT_SYSTEM_PROMPT)
        self.assertIn("不能联网", CHAT_SYSTEM_PROMPT)

    def test_chat_prompt_declares_the_read_only_component_protocol(self) -> None:
        # The renderer accepts exactly these four types and fields. A model
        # cannot discover a protocol that the prompt never names; an undeclared
        # renderer is dead UI, and an over-broad prompt becomes a spoofing
        # channel. Both sides stay pinned here and in the Node renderer tests.
        self.assertIn("fcode-ui", CHAT_SYSTEM_PROMPT)
        self.assertIn("不执行 HTML/JS", CHAT_SYSTEM_PROMPT)
        for token in ('"version"', '"type"', '"title"', "table", "bar",
                      "progress", "evidence", "columns", "rows", "items",
                      "value", "max", "reference", "summary"):
            self.assertIn(token, CHAT_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()