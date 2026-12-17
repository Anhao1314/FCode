"""vision_inspect: host roots, evidence copies, budget and audit.

The tool is read-only but not free: every call reserves a model call before the
network, settles the reported usage afterwards, and leaves an auditable
``vision_called`` event. Image bytes never enter the result, the chain or the
audit detail.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.core.contracts import AgentError  # noqa: E402
from flowagent.providers.openai_compat import (  # noqa: E402
    CompatSettings,
    PriceSnapshot,
)
from flowagent.providers.vision import VisionSettings, tiny_png  # noqa: E402
from flowagent.tools.general.vision import (  # noqa: E402
    VisionRuntime,
    build_vision_tools,
    summarize_vision_inspect,
)


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def inspect(self, image, media_type, *, questions, kind="free", choices=None, detail=None):
        self.calls.append({
            "bytes": len(image), "media_type": media_type,
            "questions": questions, "kind": kind, "choices": choices,
        })
        return {
            "summary": "红色纯色图",
            "answers": [{
                "index": 1, "question": questions[0],
                "answer": "yes", "confidence": 90, "matched": True,
            }],
            "kind": kind,
            "choices": choices or [],
            "usage": {
                "prompt_tokens": 100, "completion_tokens": 10,
                "total_tokens": 110, "cost_microusd": 12,
            },
            "request_id": "r1",
            "request_sha256": "a" * 64,
            "image_sha256": "b" * 64,
            "confidence_reported": True,
        }


class _Budget:
    """Stand-in for ``runtime.budget.Budget``: the real class now also carries
    call identities and records transport attempts, so the fake accepts them."""

    def __init__(self) -> None:
        self.charged: tuple[int, int] | None = None
        self.settled: dict | None = None
        self.requests: list[dict] = []

    def charge_call(self, *, tokens: int, cost_microusd: int, **kwargs) -> None:
        self.charged = (tokens, cost_microusd)

    def settle_call(self, **kwargs) -> None:
        self.settled = kwargs

    def settle_usage(self, facts, **kwargs):
        """The real Budget settles through the shared rule; record the decision."""
        from flowagent.runtime.budget import Settlement

        self.settled = dict(kwargs, status=facts.status)
        self.facts = facts
        known_tokens = facts.tokens if facts.status in ("present", "partial") else None
        known_cost = facts.cost_microusd if facts.status in ("present", "partial") else None
        return Settlement(
            status=facts.status,
            reserved_tokens=kwargs["reserved_tokens"],
            reserved_cost_microusd=kwargs["reserved_cost_microusd"],
            known_tokens=known_tokens, known_cost_microusd=known_cost,
            token_delta=(0 if known_tokens is None
                         else known_tokens - kwargs["reserved_tokens"]),
            cost_delta=(0 if known_cost is None
                        else known_cost - kwargs["reserved_cost_microusd"]),
            retained_tokens=(kwargs["reserved_tokens"] if known_tokens is None else 0),
            retained_cost_microusd=(kwargs["reserved_cost_microusd"]
                                    if known_cost is None else 0),
            source=facts.source,
        )

    def record_provider_request(self, **kwargs) -> None:
        self.requests.append(kwargs)


class _ExhaustedBudget(_Budget):
    def charge_call(self, *, tokens: int, cost_microusd: int, **kwargs) -> None:
        raise AgentError("BUDGET_EXCEEDED", "call budget exhausted")


def _settings() -> VisionSettings:
    return VisionSettings(
        compat=CompatSettings(
            label="vision", api_key_env="X", api_key="",
            base_url="http://127.0.0.1:1/v1", model="fake-vl",
            price=PriceSnapshot(1_000_000, 2_000_000, "2026-11-30"),
        ),
        max_image_bytes=10 * 1024 * 1024,
    )


class RuntimeTests(unittest.TestCase):
    def _runtime(self, tmp: pathlib.Path, *, client=None, budget=None):
        workspace = tmp / "ws"
        workspace.mkdir(exist_ok=True)
        browser = tmp / "browser"
        browser.mkdir(exist_ok=True)
        run = tmp / "run"
        run.mkdir(exist_ok=True)
        (workspace / "shot.png").write_bytes(tiny_png())
        return (
            VisionRuntime(
                workspace_root=workspace,
                browser_root=browser,
                run_root=run,
                run_id="run-1",
                settings=_settings(),
                client=client or _FakeClient(),
                budget_factory=(lambda: budget) if budget is not None else None,
            ),
            workspace,
            browser,
            run,
        )

    def test_inspect_returns_answers_and_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, run = self._runtime(pathlib.Path(tmp))
            result = runtime.inspect({
                "path": "shot.png", "questions": ["是红色吗"], "kind": "yes_no",
            })
            self.assertTrue(result["ok"])
            self.assertEqual(result["answers"][0]["answer"], "yes")
            self.assertEqual(result["image"]["source_root"], "workspace")
            self.assertEqual(result["image"]["source_path"], "shot.png")
            self.assertTrue(result["image"]["url"].startswith("/api/runs/run-1/vision-frame?path="))
            evidence = run / "vision" / result["image"]["path"]
            self.assertTrue(evidence.is_file())
            self.assertEqual(evidence.stat().st_size, result["image"]["bytes"])

    def test_result_and_audit_carry_no_image_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            tools = build_vision_tools(runtime)
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            text = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("base64", text)
            self.assertNotIn("iVBOR", text)
            audit = tools[0].audit(result)
            self.assertEqual(audit.event, "vision_called")
            for key in ("tokens", "cost_microusd", "latency_ms"):
                self.assertIsInstance(audit.detail[key], int)
            self.assertEqual(audit.detail["model"], "fake-vl")

    def test_path_escape_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            result = runtime.inspect({"path": "../outside.png", "questions": ["q"]})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "VISION_PATH_DENIED")

    def test_absolute_path_outside_root_is_denied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            outside = pathlib.Path(tmp) / "outside.png"
            outside.write_bytes(tiny_png())
            result = runtime.inspect({"path": str(outside), "questions": ["q"]})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "VISION_PATH_DENIED")

    def test_non_image_extension_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, workspace, _, _ = self._runtime(pathlib.Path(tmp))
            (workspace / "notes.txt").write_text("hello", encoding="utf-8")
            result = runtime.inspect({"path": "notes.txt", "questions": ["q"]})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "VISION_IMAGE_INVALID")

    def test_browser_root_reads_browser_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, browser, _ = self._runtime(pathlib.Path(tmp))
            (browser / "page.png").write_bytes(tiny_png())
            result = runtime.inspect({
                "path": "page.png", "root": "browser", "questions": ["q"],
            })
            self.assertTrue(result["ok"])
            self.assertEqual(result["image"]["source_root"], "browser")

    def test_questions_are_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            result = runtime.inspect({"path": "shot.png", "questions": []})
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "VISION_QUESTIONS_INVALID")

    def test_budget_is_reserved_then_settled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            budget = _Budget()
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp), budget=budget)
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            self.assertTrue(result["ok"])
            self.assertIsNotNone(budget.charged)
            self.assertGreater(budget.charged[0], 0)
            # The settlement now carries the shared decision shape.
            self.assertEqual(budget.settled["status"], "present")
            self.assertEqual(budget.facts.tokens, 110)
            self.assertEqual(budget.facts.cost_microusd, 12)
            self.assertEqual(result["usage"]["reserved_tokens"], budget.charged[0])

    def test_usage_without_a_usage_block_keeps_the_reservation(self) -> None:
        """The old vision rule kept the reserve; it must keep doing so via the
        shared rule, and say so rather than presenting the reserve as usage."""
        class _NoUsage(_FakeClient):
            def inspect(self, image, media_type, *, questions, kind="free",
                        choices=None, detail=None):
                return {"summary": "", "answers": [], "kind": kind, "choices": [],
                        "usage": {}, "request_id": "r1", "request_sha256": "a" * 64,
                        "image_sha256": "b" * 64, "confidence_reported": False}

        with tempfile.TemporaryDirectory() as tmp:
            budget = _Budget()
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp), client=_NoUsage(),
                                            budget=budget)
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            self.assertTrue(result["ok"])
            self.assertEqual(budget.settled["status"], "missing")
            self.assertEqual(result["usage"]["usage_status"], "missing")
            self.assertTrue(result["usage"]["retained_tokens"])
            self.assertIsNone(result["usage"]["known_tokens"])

    def test_budget_exhaustion_propagates_before_the_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = _FakeClient()
            runtime, _, _, _ = self._runtime(
                pathlib.Path(tmp), client=client, budget=_ExhaustedBudget(),
            )
            with self.assertRaises(AgentError) as ctx:
                runtime.inspect({"path": "shot.png", "questions": ["q"]})
            self.assertEqual(ctx.exception.code, "BUDGET_EXCEEDED")
            self.assertEqual(client.calls, [])

    def test_unavailable_without_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = VisionRuntime(
                workspace_root=pathlib.Path(tmp) / "ws",
                browser_root=None,
                run_root=pathlib.Path(tmp) / "run",
            )
            result = runtime.inspect({"path": "x.png", "questions": ["q"]})
            self.assertFalse(result["available"])
            self.assertEqual(result["error"]["code"], "VISION_UNAVAILABLE")

    def test_tool_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            tool = build_vision_tools(runtime)[0]
            self.assertEqual(tool.name, "vision_inspect")
            self.assertEqual(tool.effect, "read")
            names = [param.name for param in tool.params]
            self.assertIn("path", names)
            self.assertIn("questions", names)
            self.assertIn("root", names)
            outputs = {param.name for param in tool.outputs}
            self.assertIn("image", outputs)
            self.assertIn("answers", outputs)

    def test_not_registered_without_a_runtime(self) -> None:
        from flowagent.tools.general.fetch import UrlFetcher
        from flowagent.tools.general.sandbox import WorkspaceSandbox
        from flowagent.tools.general.tools import build_general_tools

        with tempfile.TemporaryDirectory() as tmp:
            sandbox = WorkspaceSandbox(pathlib.Path(tmp) / "ws")
            sandbox.ensure()
            names = {spec.name for spec in build_general_tools(sandbox, UrlFetcher())}
            self.assertNotIn("vision_inspect", names)

    def test_memory_summary_is_bounded_and_has_no_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _, _ = self._runtime(pathlib.Path(tmp))
            result = runtime.inspect({"path": "shot.png", "questions": ["q"]})
            summary = summarize_vision_inspect(result)
            self.assertEqual(summary["answers"][0]["answer"], "yes")
            self.assertNotIn("base64", json.dumps(summary))


if __name__ == "__main__":
    unittest.main()
