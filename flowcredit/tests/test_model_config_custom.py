"""Custom model configuration: API vendors and local OpenAI-compatible models.

The settings page can add a custom model of kind ``api`` (a vendor endpoint
with key/prices) or ``local`` (a local server such as Ollama/LM Studio/vLLM).
Local-kind entries are honestly zero-cost and need no key or price date; both
kinds resolve through the same provider engine for Chat and Work.
"""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
VIEWER = ROOT / "viewer"
if str(VIEWER) not in sys.path:
    sys.path.insert(0, str(VIEWER))

from flowagent.chat import ChatService  # noqa: E402
from flowagent.chat_config import resolve_chat_provider  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.demo.fixtures import get_scenario  # noqa: E402
from flowagent.demo.provider_factory import build_provider  # noqa: E402
from flowagent.providers.catalog import (  # noqa: E402
    compat_settings_for,
    merged_env,
    provider_catalog,
    settings_as_env,
)


def find(entries, key):
    return next(entry for entry in entries if entry["key"] == key)


class CustomSettingsEnvTests(unittest.TestCase):
    def test_settings_as_env_carries_kind_and_capabilities(self) -> None:
        overlay = settings_as_env({"myapi": {
            "kind": "local",
            "label": "本机 vLLM",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "qwen3-32b",
            "supports_effort": "1",
            "completion_field": "max_tokens",
            "temperature_mode": "omit-unless-pinned",
            "json_mode": "0",
            "max_context_tokens": "65536",
            "max_output_tokens": "4096",
            "parallel_tools": "1",
            "reasoning": "1",
            "tools": "0",
            "tool_choice": "1",
        }})
        self.assertEqual(overlay["MYAPI_KIND"], "local")
        self.assertEqual(overlay["MYAPI_LABEL"], "本机 vLLM")
        self.assertEqual(overlay["MYAPI_SUPPORTS_EFFORT"], "1")
        self.assertEqual(overlay["MYAPI_COMPLETION_FIELD"], "max_tokens")
        self.assertEqual(overlay["MYAPI_TEMPERATURE_MODE"], "omit-unless-pinned")
        self.assertEqual(overlay["MYAPI_JSON_MODE"], "0")
        self.assertEqual(overlay["MYAPI_MAX_CONTEXT_TOKENS"], "65536")

    def test_local_kind_fills_zero_cost_audit_fields(self) -> None:
        overlay = settings_as_env({"mylocal": {
            "kind": "local",
            "base_url": "http://127.0.0.1:8080/v1",
            "model": "qwen3",
        }})
        self.assertEqual(overlay["MYLOCAL_INPUT_PRICE_MICROUSD_PER_MTOK"], "0")
        self.assertEqual(overlay["MYLOCAL_OUTPUT_PRICE_MICROUSD_PER_MTOK"], "0")
        self.assertEqual(overlay["MYLOCAL_PRICE_AS_OF"], "not-applicable")
        self.assertEqual(overlay["MYLOCAL_PRICE_SOURCE"], "local-not-billed")


class CustomProviderConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.service = ChatService(
            self.root / "chat.sqlite", self.root / "chat-config.json")
        self.addCleanup(self.service.close)

    def test_local_kind_saves_without_prices_and_resolves_zero_cost(self) -> None:
        snapshot = self.service.update_config(provider="mylocal", values={
            "kind": "local",
            "label": "本机 Ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen3:8b",
            "api_key": "",
            "max_completion_tokens": "4096",
        })
        stored = snapshot["config"]["providers"]["mylocal"]
        self.assertEqual(stored["kind"], "local")
        self.assertEqual(stored["input_price_microusd_per_mtok"], "0")
        self.assertEqual(stored["price_as_of"], "not-applicable")
        entry = find(snapshot["models"], "mylocal")
        self.assertTrue(entry["available"], entry["reason"])
        self.assertEqual(entry["kind"], "local")
        self.assertEqual(entry["label"], "本机 Ollama")
        self.assertEqual(entry["model"], "qwen3:8b")
        self.assertEqual(entry["price"]["inputMicrousdPerMtok"], 0)
        config = resolve_chat_provider("mylocal", self.service._overrides_for("mylocal"))
        self.assertEqual(config.input_price_microusd_per_mtok, 0)
        self.assertEqual(config.output_price_microusd_per_mtok, 0)
        self.assertEqual(config.price_source, "local-not-billed")
        self.assertEqual(config.base_url, "http://127.0.0.1:11434/v1")
        self.assertTrue(config.supports_tools, "custom local models keep chat tool loop")
        self.assertEqual(config.max_completion_tokens, 4096)

    def test_local_kind_can_enable_effort_and_request_shape(self) -> None:
        snapshot = self.service.update_config(provider="mylocal", values={
            "kind": "local",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "qwen3-thinking",
            "supports_effort": "1",
            "completion_field": "max_tokens",
            "temperature_mode": "omit-unless-pinned",
            "json_mode": "0",
        })
        entry = find(snapshot["models"], "mylocal")
        self.assertTrue(entry["available"], entry["reason"])
        self.assertTrue(entry["supportsEffort"])
        config, provider = self.service._provider("mylocal", "high")
        self.assertTrue(config.supports_effort)
        payload = provider._request_payload([], None)
        self.assertEqual(payload["reasoning_effort"], "high")

    def test_api_kind_still_requires_prices_and_has_api_kind(self) -> None:
        snapshot = self.service.update_config(provider="vendorx", values={
            "kind": "api",
            "label": "Vendor X",
            "base_url": "https://api.vendorx.example/v1",
            "model": "vx-1",
            "api_key": "sk-x-1234567890",
        })
        entry = find(snapshot["models"], "vendorx")
        self.assertFalse(entry["available"])
        self.assertIn("INPUT_PRICE", entry["reason"])
        self.assertEqual(entry["kind"], "api")
        snapshot = self.service.update_config(provider="vendorx", values={
            "input_price_microusd_per_mtok": "100",
            "output_price_microusd_per_mtok": "200",
            "price_as_of": "2026-12-01",
            "price_source": "vendor-published",
        })
        entry = find(snapshot["models"], "vendorx")
        self.assertTrue(entry["available"], entry["reason"])
        self.assertEqual(entry["kind"], "api")
        self.assertNotIn("sk-x-1234567890", str(snapshot))

    def test_local_kind_request_shape_reaches_work_settings(self) -> None:
        snapshot = self.service.update_config(provider="mylocal", values={
            "kind": "local",
            "base_url": "http://127.0.0.1:8000/v1",
            "model": "qwen3-thinking",
            "completion_field": "max_tokens",
            "temperature_mode": "omit-unless-pinned",
            "json_mode": "0",
            "supports_effort": "1",
        })
        self.assertTrue(find(snapshot["models"], "mylocal")["available"])
        overlay = settings_as_env(self.service._config["providers"])
        self.assertEqual(overlay["MYLOCAL_COMPLETION_FIELD"], "max_tokens")
        self.assertEqual(overlay["MYLOCAL_TEMPERATURE_MODE"], "omit-unless-pinned")
        self.assertEqual(overlay["MYLOCAL_JSON_MODE"], "0")
        env = merged_env(overlay, env={})
        settings = compat_settings_for("mylocal", env=env)
        self.assertEqual(settings.completion_field, "max_tokens")
        self.assertEqual(settings.temperature_mode, "omit-unless-pinned")
        self.assertFalse(settings.json_mode)
        self.assertTrue(settings.supports_effort)

    def test_unknown_kind_is_refused(self) -> None:
        with self.assertRaises(Exception) as caught:
            self.service.update_config(provider="badkind", values={
                "kind": "quantum", "base_url": "http://127.0.0.1:9/v1",
                "model": "m",
            })
        self.assertIn("kind", str(caught.exception))

    def test_builtin_local_keeps_supports_effort_after_reload(self) -> None:
        snapshot = self.service.update_config(provider="local", values={
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen3:8b",
            "supports_effort": "1",
        })
        stored = snapshot["config"]["providers"]["local"]
        self.assertEqual(stored.get("supports_effort"), "1")
        fresh = ChatService(self.root / "fresh.sqlite", self.root / "chat-config.json")
        self.addCleanup(fresh.close)
        overlay = settings_as_env(fresh._config.get("providers") or {})
        self.assertEqual(overlay.get("FCODE_LOCAL_SUPPORTS_EFFORT"), "1")
        self.assertEqual(overlay.get("FCODE_LOCAL_MODEL"), "qwen3:8b")
        config, _provider = fresh._provider("local", "high")
        self.assertTrue(config.supports_effort)
        entry = find(
            provider_catalog(
                settings_env=overlay, env={},
                local_endpoint="http://127.0.0.1:11434/v1",
                local_probe=lambda: True,
            ),
            "local",
        )
        self.assertTrue(entry["supportsEffort"])
        self.assertEqual(entry["label"], "本地模型")


class CustomCatalogAndWorkTests(unittest.TestCase):
    def test_catalog_annotates_kind_for_every_entry(self) -> None:
        env = {
            "KIMI_API_KEY": "sk-x",
            "KIMI_INPUT_PRICE_MICROUSD_PER_MTOK": "1",
            "KIMI_OUTPUT_PRICE_MICROUSD_PER_MTOK": "2",
            "KIMI_PRICE_AS_OF": "d",
            "DEEPSEEK_API_KEY": "sk-y",
            "DEEPSEEK_INPUT_PRICE_MICROUSD_PER_MTOK": "1",
            "DEEPSEEK_OUTPUT_PRICE_MICROUSD_PER_MTOK": "2",
            "DEEPSEEK_PRICE_AS_OF": "d",
            "FCODE_OPENAI_COMPAT_PROVIDERS": "MYLOCAL,MYAPI",
            "MYLOCAL_KIND": "local",
            "MYLOCAL_BASE_URL": "http://127.0.0.1:11434/v1",
            "MYLOCAL_MODEL": "qwen3:8b",
            "MYLOCAL_INPUT_PRICE_MICROUSD_PER_MTOK": "0",
            "MYLOCAL_OUTPUT_PRICE_MICROUSD_PER_MTOK": "0",
            "MYLOCAL_PRICE_AS_OF": "not-applicable",
            "MYAPI_BASE_URL": "https://api.example/v1",
            "MYAPI_MODEL": "m",
        }
        entries = provider_catalog(env=env)
        self.assertEqual(find(entries, "mock")["kind"], "mock")
        self.assertEqual(find(entries, "local")["kind"], "local")
        self.assertEqual(find(entries, "kimi")["kind"], "api")
        self.assertEqual(find(entries, "deepseek")["kind"], "api")
        self.assertEqual(find(entries, "mylocal")["kind"], "local")
        self.assertEqual(find(entries, "myapi")["kind"], "api")
        # Missing prices for an api-kind custom endpoint stay fail-closed.
        self.assertFalse(find(entries, "myapi")["available"])
        self.assertTrue(find(entries, "mylocal")["available"])

    def test_work_builds_a_local_kind_custom_provider_without_explicit_prices(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        store = TaskStore(root / "task.sqlite")
        self.addCleanup(store.close)
        overlay = settings_as_env({"mylocal": {
            "kind": "local",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "qwen3:8b",
        }})
        env = merged_env(overlay, env={})
        settings = compat_settings_for("mylocal", env=env)
        self.assertIsNotNone(settings)
        self.assertEqual(settings.base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(settings.model, "qwen3:8b")
        self.assertEqual(settings.price.input_microusd_per_mtok, 0)
        provider = build_provider(
            "mylocal",
            scenario=get_scenario("full"),
            receipts=ReceiptStore(store),
            env=env,
        )
        self.assertEqual(provider.model, "qwen3:8b")


if __name__ == "__main__":
    unittest.main()
