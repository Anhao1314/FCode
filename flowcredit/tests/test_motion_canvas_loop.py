"""SURGERY-05 end-to-end offline: the real Canvas failure path, made healthy.

A scripted model (zero paid calls) runs through the real Harness/Loop with the
canonical motion-canvas contract, a real MotionProbe and real tools. The
artifact is written immediately from the model's full HTML content (no hidden
probe nodes, no scaffold overwrite), motion_check passes on rendered frames,
and a model-requested budget extension grants a net usable call so the run can
finish and write its report. A second run exhausts its tight budget after the
artifact is written: the terminal failure is preserved but the artifact stays
on disk for partial delivery.
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from console_budget_extension import BudgetChannel  # noqa: E402
from flowagent.core.contracts import PLAN_VERSION  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.demo.fixtures import get_scenario  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402
from motion_frames import MotionProbe  # noqa: E402

PLAYWRIGHT = ROOT / "viewer" / "node_modules" / "playwright"
CANVAS_HTML = """<!doctype html><html><body>
<canvas id="scene" width="900" height="600"></canvas>
<script>
const canvas = document.getElementById('scene');
const ctx = canvas.getContext('2d');
function draw(t) {
  ctx.fillStyle = '#08182a';
  ctx.fillRect(0, 0, 900, 600);
  ctx.fillStyle = '#f2c14e';
  ctx.beginPath();
  ctx.arc(200 + Math.sin(t / 250) * 150, 300, 40, 0, Math.PI * 2);
  ctx.fill();
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script></body></html>"""

STATIC_CANVAS_HTML = """<!doctype html><html><body>
<canvas id="scene" width="900" height="600"></canvas>
<script>
const canvas = document.getElementById('scene');
const ctx = canvas.getContext('2d');
ctx.fillStyle = '#08182a';
ctx.fillRect(0, 0, 900, 600);
ctx.fillStyle = '#f2c14e';
ctx.fillRect(400, 250, 100, 100);
</script></body></html>"""


def _proposal(*steps: dict) -> Proposal:
    return Proposal(
        plan={"version": PLAN_VERSION, "steps": list(steps)},
        provider="scripted", model="scripted-canvas", tokens=10, cost_microusd=1,
    )


class _CanvasProvider:
    name = "scripted"
    model = "scripted-canvas"

    def __init__(
        self, *, ask_extension: bool = True, html: str = CANVAS_HTML,
        artifact_path: str = "index.html",
    ) -> None:
        self.ask_extension = ask_extension
        self.html = html
        self.artifact_path = artifact_path
        self.calls = 0
        self.contexts: list[dict] = []

    def propose(self, context: dict) -> Proposal:
        self.contexts.append(context)
        self.calls += 1
        if self.calls == 1:
            return _proposal({"id": "write", "tool": "write_file", "arguments": {
                "path": self.artifact_path, "content": self.html,
            }})
        if self.calls == 2:
            return _proposal({"id": "check", "tool": "motion_check", "arguments": {
                "path": self.artifact_path,
            }})
        if self.calls == 3 and self.ask_extension:
            return _proposal({"id": "ask", "tool": "request_budget_extension", "arguments": {
                "reason": "artifact written and checked; need one report step", "extra_calls": 6,
            }})
        return _proposal({"id": "result", "tool": "write_file", "arguments": {
            "path": "report.md", "content": "# 完成\n\nCanvas 帧验证通过，动画可循环播放。\n",
        }})


class _SequenceProvider:
    name = "scripted"
    model = "scripted-canvas"

    def __init__(self, steps: list[dict]) -> None:
        self.steps = list(steps)
        self.calls = 0

    def propose(self, context: dict) -> Proposal:
        index = min(self.calls, len(self.steps) - 1)
        self.calls += 1
        return _proposal(self.steps[index])


@unittest.skipUnless(shutil.which("node") and PLAYWRIGHT.exists(), "Playwright unavailable")
class CanvasLoopTests(unittest.TestCase):
    DEFAULT_OBJECTIVE = "创建自包含 HTML，用 Canvas 绘制骑自行车的鹈鹕循环动画"

    def _run(
        self, *, limits, provider: _CanvasProvider,
        objective: str | None = None, prepare=None,
    ):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        sandbox = WorkspaceSandbox(root / "workspace")
        if prepare is not None:
            sandbox.ensure()
            prepare(sandbox.root)
        holder = SimpleNamespace(run=SimpleNamespace(approval="off"))
        channel = BudgetChannel(holder)
        probe = MotionProbe(sandbox.root, root / "frames")
        world = GENERAL_DOMAIN.create_world(
            spec={"mode": "open", "fastProfile": "motion-canvas"},
            sandbox=sandbox, motion_probe=probe, budget_channel=channel,
        )
        self.addCleanup(world.teardown)
        registry = ToolRegistry(GENERAL_DOMAIN.build_tools(world))
        scenario = get_scenario("general-research")
        store = TaskStore(root / "task.sqlite")
        self.addCleanup(store.close)
        harness = Harness(
            store=store, registry=registry, provider=provider, world=world,
            limits=limits, receipts=ReceiptStore(store),
            verifier=lambda observation: GENERAL_DOMAIN.verify(world, observation),
            state_fn=GENERAL_DOMAIN.summarize_state,
            prompt_profile="motion-canvas",
        )
        holder.harness = harness
        holder.limits = limits
        holder.base_limits = limits
        task = harness.create(
            task_id="task-canvas",
            objective=objective or self.DEFAULT_OBJECTIVE,
            principal="test",
            binding={"scenario": scenario.key},
            allowed_tools=list(scenario.allowed_tools),
            grant=dict(scenario.grant),
        )
        final = Loop(
            harness,
            planner=GENERAL_DOMAIN.make_planner(world),
            max_rounds=12,
            result_tools=GENERAL_DOMAIN.result_tools,
        ).run(task.id)
        return final, store, harness, sandbox

    def test_extension_breaks_the_treadmill_and_canvas_run_succeeds(self) -> None:
        provider = _CanvasProvider(ask_extension=True)
        final, store, harness, sandbox = self._run(
            limits=BudgetLimits(3, 30, 500_000, 120_000), provider=provider,
        )
        self.assertEqual(final.status, "succeeded", final.failure)
        events = store.events(final.id)
        motion = [
            event["payload"]["detail"]["result"]
            for event in events
            if event["type"] == "tool_succeeded"
            and event["payload"]["detail"].get("tool") == "motion_check"
        ]
        self.assertEqual(len(motion), 1)
        self.assertEqual(motion[0]["status"], "pass")
        self.assertEqual(motion[0]["implementation"], "canvas")
        self.assertEqual(motion[0]["motion_measurement"], "rendered_frames")
        self.assertTrue(motion[0]["coverage"]["complete"])
        adjusted = [event["payload"]["detail"] for event in events
                    if event["type"] == "budget_adjusted"]
        self.assertEqual(adjusted[0]["granted"], {
            "calls": 2, "cost_microusd": 0, "reads": 0, "tokens": 0,
        })
        self.assertEqual(adjusted[0]["policy_version"], 3)
        snapshot = harness.budget(final).snapshot()
        self.assertEqual((snapshot["calls_used"], snapshot["limits"]["max_calls"]), (4, 5))
        self.assertEqual(snapshot["calls_remaining"], 1)
        # The low-budget advisory appears when the model has one call left.
        self.assertTrue(any((context.get("budget") or {}).get("advisory")
                            for context in provider.contexts[:3]))
        self.assertTrue(all(context.get("prompt_profile") == "motion-canvas"
                            for context in provider.contexts))
        # No fake probe DOM was seeded or required; the artifact is the model's.
        html = (sandbox.root / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("motion-probe", html)
        self.assertIn("<canvas", html)
        self.assertTrue((sandbox.root / "report.md").is_file())
        store.verify_chain(final.id)

    def test_nested_artifact_path_passes_completion_gate(self) -> None:
        provider = _CanvasProvider(
            ask_extension=True, artifact_path="pelican_bike/index.html",
        )
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(3, 30, 500_000, 120_000), provider=provider,
            objective="在工作区创建 pelican_bike/index.html，用 Canvas 绘制循环动画",
        )
        self.assertEqual(final.status, "succeeded", final.failure)
        artifact = sandbox.root / "pelican_bike" / "index.html"
        self.assertTrue(artifact.is_file())
        import hashlib
        expected_sha = hashlib.sha256(artifact.read_bytes()).hexdigest()
        motion = (final.result or {}).get("motion_verification") or {}
        self.assertEqual(motion.get("status"), "pass")
        bound = motion["artifacts"][0]
        self.assertEqual(bound["path"], "pelican_bike/index.html")
        self.assertEqual(bound["sha256"], expected_sha)
        self.assertTrue(bound["evidence"]["motion_check"]["matched"])
        self.assertEqual(bound["evidence"]["probe_html_sha256"], expected_sha)
        self.assertTrue(bound["evidence"]["frames_digest"])
        self.assertEqual(((final.result or {}).get("artifact") or {}).get("path"),
                         "pelican_bike/index.html")
        store.verify_chain(final.id)

    def test_unrelated_html_does_not_affect_the_bound_deliverable(self) -> None:
        def seed(root: pathlib.Path) -> None:
            (root / "unrelated.html").write_text(STATIC_CANVAS_HTML, encoding="utf-8")

        provider = _CanvasProvider(
            ask_extension=True, artifact_path="pelican_bike/index.html",
        )
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(3, 30, 500_000, 120_000), provider=provider,
            objective="在工作区创建 pelican_bike/index.html，用 Canvas 绘制循环动画",
            prepare=seed,
        )
        self.assertEqual(final.status, "succeeded", final.failure)
        motion = (final.result or {}).get("motion_verification") or {}
        self.assertEqual([item["path"] for item in motion.get("artifacts") or []],
                         ["pelican_bike/index.html"])
        self.assertTrue((sandbox.root / "unrelated.html").is_file())
        store.verify_chain(final.id)

    def test_multiple_observed_html_without_goal_path_fails_ambiguous(self) -> None:
        provider = _SequenceProvider([
            {"id": "write-a", "tool": "write_file",
             "arguments": {"path": "a.html", "content": CANVAS_HTML}},
            {"id": "write-b", "tool": "write_file",
             "arguments": {"path": "b.html", "content": CANVAS_HTML}},
            {"id": "result", "tool": "write_file",
             "arguments": {"path": "report.md", "content": "# done\n"}},
        ])
        final, store, _harness, _sandbox = self._run(
            limits=BudgetLimits(8, 30, 500_000, 120_000), provider=provider,
        )
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "MOTION_QUALITY_NOT_VERIFIED")
        self.assertIn("ambiguous HTML deliverables", final.failure["message"])
        self.assertFalse(any(e["type"] == "task_succeeded" for e in store.events(final.id)))
        store.verify_chain(final.id)

    def test_goal_path_selects_one_of_multiple_html_deliverables(self) -> None:
        provider = _SequenceProvider([
            {"id": "write-helper", "tool": "write_file",
             "arguments": {"path": "helper.html", "content": STATIC_CANVAS_HTML}},
            {"id": "write-main", "tool": "write_file",
             "arguments": {"path": "final/scene.html", "content": CANVAS_HTML}},
            {"id": "check-main", "tool": "motion_check",
             "arguments": {"path": "final/scene.html"}},
            {"id": "result", "tool": "write_file",
             "arguments": {"path": "report.md", "content": "# done\n"}},
        ])
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(8, 30, 500_000, 120_000), provider=provider,
            objective="生成循环动画，主产物为 final/scene.html",
        )
        self.assertEqual(final.status, "succeeded", final.failure)
        motion = (final.result or {}).get("motion_verification") or {}
        self.assertEqual([item["path"] for item in motion.get("artifacts") or []],
                         ["final/scene.html"])
        self.assertTrue((sandbox.root / "helper.html").is_file())
        store.verify_chain(final.id)

    def test_changed_after_check_cannot_reuse_the_stale_pass(self) -> None:
        provider = _SequenceProvider([
            {"id": "write", "tool": "write_file",
             "arguments": {"path": "index.html", "content": CANVAS_HTML}},
            {"id": "check", "tool": "motion_check",
             "arguments": {"path": "index.html"}},
            {"id": "rewrite", "tool": "write_file",
             "arguments": {"path": "index.html", "content": STATIC_CANVAS_HTML,
                           "rewrite": True}},
            {"id": "result", "tool": "write_file",
             "arguments": {"path": "report.md", "content": "# done\n"}},
        ])
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(8, 30, 500_000, 120_000), provider=provider,
        )
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "MOTION_QUALITY_NOT_VERIFIED")
        self.assertIn("index.html", final.failure["message"])
        self.assertTrue((sandbox.root / "index.html").is_file())
        self.assertFalse(any(e["type"] == "task_succeeded" for e in store.events(final.id)))
        store.verify_chain(final.id)

    def test_exhaustion_keeps_the_real_artifact_for_partial_delivery(self) -> None:
        provider = _CanvasProvider(ask_extension=False)
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(2, 30, 500_000, 120_000), provider=provider,
        )
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "BUDGET_EXCEEDED")
        # Two calls happened (write + check); the third was refused before dispatch.
        self.assertEqual(provider.calls, 2)
        artifact = sandbox.root / "index.html"
        self.assertTrue(artifact.is_file())
        self.assertIn("<canvas", artifact.read_text(encoding="utf-8"))
        events = store.events(final.id)
        motion = [
            event["payload"]["detail"]["result"]
            for event in events
            if event["type"] == "tool_succeeded"
            and event["payload"]["detail"].get("tool") == "motion_check"
        ]
        self.assertEqual(motion[0]["status"], "pass")
        self.assertFalse(any(event["type"] == "task_succeeded" for event in events),
                         "failed terminal state is never rewritten as success")
        store.verify_chain(final.id)

    def test_unverified_canvas_is_never_finalized_as_success(self) -> None:
        # The model skips motion_check and writes its report over a static
        # drawing. File state alone would look fine, but the host completion
        # gate must re-probe and refuse a "succeeded" verdict.
        provider = _CanvasProvider(ask_extension=False, html=STATIC_CANVAS_HTML)
        final, store, _harness, sandbox = self._run(
            limits=BudgetLimits(6, 30, 500_000, 120_000), provider=provider,
        )
        self.assertEqual(final.status, "failed")
        self.assertEqual(final.failure["code"], "MOTION_QUALITY_NOT_VERIFIED")
        self.assertTrue((sandbox.root / "index.html").is_file())
        events = store.events(final.id)
        self.assertFalse(any(event["type"] == "task_succeeded" for event in events))
        self.assertTrue(any(event["type"] == "task_failed" for event in events))
        store.verify_chain(final.id)


if __name__ == "__main__":
    unittest.main()
