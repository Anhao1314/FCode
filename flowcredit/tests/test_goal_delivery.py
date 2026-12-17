"""Goal-driven delivery: the host sees the real workspace, blocks false success,
feeds the missing outcome back for bounded continuation, and preserves partial artifacts."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.core.contracts import PLAN_VERSION  # noqa: E402
from flowagent.core.hashing import canonical_json  # noqa: E402
from flowagent.core.receipts import ReceiptStore  # noqa: E402
from flowagent.core.store import TaskStore  # noqa: E402
from flowagent.demo.fixtures import get_scenario  # noqa: E402
from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.providers.base import Proposal  # noqa: E402
from flowagent.runtime.budget import BudgetLimits  # noqa: E402
from flowagent.runtime.harness import Harness  # noqa: E402
from flowagent.runtime.loop import Loop  # noqa: E402
from flowagent.task_contract import resolve_task_contract  # noqa: E402
from flowagent.tools.general.artifact_probe import (  # noqa: E402
    evaluate_goal_deliverables,
    probe_artifact,
)
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.general.world import GeneralWorld  # noqa: E402
from flowagent.tools.registry import ToolRegistry  # noqa: E402


from functools import lru_cache
import os
import subprocess
from unittest import mock
from flowagent.tools.general.video_probe import decoder


@lru_cache
def _video_bytes(source: str = "testsrc2=") -> bytes:
    ffmpeg = decoder()
    if not ffmpeg:
        raise unittest.SkipTest("Real video fixture requires FFmpeg")
    return subprocess.check_output([
        ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
        source + "size=64x48:rate=6", "-frames:v", "4", "-c:v", "mjpeg",
        "-threads", "1", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1",
    ])


class DecodedFrameTests(unittest.TestCase):
    def test_reject_header_and_missing_decoder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            path = root / "out.mp4"
            path.write_bytes(b"\x00\x00\x00\x20ftypisom" + bytes(128))
            self.assertFalse(probe_artifact(root, path.name)["verified"])
            with mock.patch.dict(os.environ, FCODE_FFMPEG="/nonexistent/ffmpeg"):
                result = probe_artifact(root, path.name)
                self.assertFalse(result["verified"])
                self.assertIn("FFmpeg", result["reason"])

    def test_black_static_and_changing_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            path = root / "out.mp4"
            for source, error in [("color=c=black:", "全黑"), ("color=c=white:", "变化"),
                                  ("testsrc2=", "")]:
                with self.subTest(source=source):
                    path.write_bytes(_video_bytes(source))
                    probe = probe_artifact(root, path.name)
                    self.assertEqual(probe["verified"], not error, probe)
                    self.assertIn(error, probe["reason"])
                    self.assertEqual(probe["video"]["sampledFrames"], 4)

    def test_changed_after_probe_does_not_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "out.mp4"
            path.write_bytes(_video_bytes())
            def changed(*args):
                path.write_bytes(b"replaced")
                return {"sampledFrames": 4}, ""
            with mock.patch("flowagent.tools.general.artifact_probe.inspect_frames", changed):
                probe = probe_artifact(tmp, path.name)
            self.assertFalse(probe["verified"])
            self.assertIn("变化", probe["reason"])


def _proposal(*steps: dict) -> Proposal:
    return Proposal(
        plan={"version": PLAN_VERSION, "steps": list(steps)},
        provider="scripted", model="scripted-goal",
        tokens=10, cost_microusd=1,
    )


class _ScriptedProvider:
    name = "scripted"
    model = "scripted-goal"

    def __init__(self, rounds: list[list[dict]]) -> None:
        self.rounds = rounds
        self.calls = 0
        self.contexts: list[dict] = []

    def propose(self, context: dict) -> Proposal:
        self.contexts.append(context)
        idx = min(self.calls, len(self.rounds) - 1)
        self.calls += 1
        return _proposal(*self.rounds[idx])


def _run_loop(root: pathlib.Path, objective: str, rounds: list[list[dict]],
              *, max_calls: int = 8, max_rounds: int = 10):
    scenario = get_scenario("general-research")
    spec = resolve_task_contract("general-research", objective, {"mode": "open"})
    world = GENERAL_DOMAIN.create_world(
        spec=spec, sandbox=WorkspaceSandbox(root / "workspace"),
    )
    world.sandbox.ensure()
    store = TaskStore(root / "task.sqlite")
    provider = _ScriptedProvider(rounds)
    harness = Harness(
        store=store,
        registry=ToolRegistry(world.build_tools()),
        provider=provider,
        world=world,
        limits=BudgetLimits(max_calls, 40, 500_000, 200_000),
        receipts=ReceiptStore(store),
        verifier=lambda observation: world.verify_observation(observation),
        state_fn=GENERAL_DOMAIN.summarize_state,
    )
    task = harness.create(
        task_id="goal-task",
        objective=objective,
        principal="test",
        binding={"spec": spec},
        allowed_tools=list(scenario.allowed_tools),
        grant=dict(scenario.grant),
    )
    loop = Loop(
        harness,
        planner=GENERAL_DOMAIN.make_planner(world),
        max_rounds=max_rounds,
        result_tools=GENERAL_DOMAIN.result_tools,
        plan_extension=True,
    )
    final = loop.run(task.id)
    return final, store, world, provider, loop


class ArtifactProbeTests(unittest.TestCase):
    def test_probes_verify_content_not_extension(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "good.mp4").write_bytes(_video_bytes())
            (root / "fake.mp4").write_text("this is not a video", encoding="utf-8")
            (root / "fake.webm").write_bytes(b"\x1a\x45\xdf\xa3" + bytes(128))
            (root / "good.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
            (root / "notes.md").write_text("# notes\n", encoding="utf-8")
            (root / "data.json").write_text('{"ok": true}', encoding="utf-8")
            (root / "bad.json").write_text("{not json", encoding="utf-8")
            (root / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
            (root / "video-player.mp4").write_bytes(_video_bytes())

            self.assertTrue(probe_artifact(root, "good.mp4", "video")["verified"])
            self.assertFalse(probe_artifact(root, "fake.mp4", "video")["verified"])
            self.assertFalse(probe_artifact(root, "fake.webm", "video")["verified"])
            self.assertTrue(probe_artifact(root, "good.png", "image")["verified"])
            self.assertTrue(probe_artifact(root, "notes.md", "document")["verified"])
            self.assertTrue(probe_artifact(root, "data.json", "data")["verified"])
            self.assertFalse(probe_artifact(root, "bad.json", "data")["verified"])
            self.assertTrue(probe_artifact(root, "index.html", "web")["verified"])
            self.assertFalse(probe_artifact(root, "../escape.mp4", "video")["verified"])
            self.assertTrue(probe_artifact(root, "video-player.mp4", "video")["verified"])

    def test_evaluate_reports_missing_unverified_and_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "script.py").write_text("print(1)\n", encoding="utf-8")
            (root / "index.html").write_text("<html><body>x</body></html>", encoding="utf-8")
            contract = resolve_task_contract(
                "general-research", "生成一个鹈鹕骑单车的视频", {"mode": "open"},
            )["goalContract"]
            status = evaluate_goal_deliverables(root, contract)
            self.assertFalse(status["satisfied"])
            self.assertEqual([m["kind"] for m in status["missing"]], ["video"])
            self.assertEqual([a["path"] for a in status["artifacts"]], ["index.html", "script.py"])
            # A wrongly named/fake candidate is unverified, not proof.
            (root / "fake.mp4").write_text("not video", encoding="utf-8")
            status = evaluate_goal_deliverables(root, contract)
            self.assertFalse(status["satisfied"])
            self.assertEqual(status["missing"][0]["status"], "unverified")
            self.assertIn("fake.mp4", status["missing"][0]["message"])
            # A real container satisfies it, with host evidence bound.
            (root / "fake.mp4").write_bytes(_video_bytes())
            status = evaluate_goal_deliverables(root, contract)
            self.assertTrue(status["satisfied"])
            self.assertEqual(status["missing"], [])
            self.assertEqual(status["verified"][0]["evidence"]["path"], "fake.mp4")
            self.assertTrue(status["verified"][0]["evidence"]["sha256"])
            self.assertEqual(canonical_json(status), canonical_json(evaluate_goal_deliverables(root, contract)))


class GoalGateLoopTests(unittest.TestCase):
    def test_html_and_report_do_not_succeed_video_goal_but_repair_can(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            rounds = [
                [{"id": "report", "tool": "write_file", "arguments": {
                    "path": "report.md", "content": "# 完成\n",
                }}],
                [{"id": "html", "tool": "write_file", "arguments": {
                    "path": "index.html", "content": "<html><body>animation</body></html>",
                }}],
                [{"id": "script", "tool": "write_file", "arguments": {
                    "path": "make_video.py", "content": (
                        "from pathlib import Path\n"
                        f"Path('out.mp4').write_bytes(bytes.fromhex('{_video_bytes().hex()}'))\n"
                    ),
                }}],
                [{"id": "run", "tool": "run_command", "arguments": {
                    "command": "python3", "args": ["make_video.py"],
                }}],
            ]
            final, store, world, provider, loop = _run_loop(
                root, "生成一个鹈鹕骑单车的视频", rounds,
            )
            self.assertEqual(final.status, "succeeded", final.failure)
            self.assertTrue(final.result["goal"]["satisfied"])
            verified = final.result["goal"]["verified"][0]
            self.assertEqual(verified["evidence"]["path"], "out.mp4")
            self.assertTrue(verified["evidence"]["sha256"])
            self.assertEqual(verified["evidence"]["video"]["sampledFrames"], 4)
            events = store.events(final.id)
            repair = [e for e in events if e["type"] == "goal_repair_requested"]
            self.assertEqual(len(repair), 3,
                             "report -> html -> script each earns a gap reminder because artifacts progressed")
            self.assertTrue(all(e["payload"]["detail"]["missing"][0]["kind"] == "video"
                                for e in repair))
            # The model saw the gap and partial artifacts on every follow-up round.
            self.assertIn("goal_status", provider.contexts[0])
            self.assertTrue(provider.contexts[1]["goal_status"]["satisfied"] is False)
            self.assertTrue(provider.contexts[1]["goal_feedback"])
            self.assertIn("report.md", canonical_json(provider.contexts[1]["goal_feedback"]))
            store.verify_chain(final.id)

    def test_exhausted_goal_gap_fails_honestly_with_partial_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            rounds = [
                [{"id": "report", "tool": "write_file", "arguments": {
                    "path": "report.md", "content": "# done\n",
                }}],
                [{"id": "html", "tool": "write_file", "arguments": {
                    "path": "index.html", "content": "<html><body>hi</body></html>",
                }}],
            ]
            final, store, world, provider, loop = _run_loop(
                root, "生成一个鹈鹕骑单车的视频", rounds, max_calls=3,
            )
            self.assertEqual(final.status, "failed")
            failure = final.failure or {}
            self.assertEqual(failure["code"], "GOAL_DELIVERABLE_MISSING")
            self.assertIn("视频", failure["message"])
            goal = failure["goal"]
            self.assertFalse(goal["satisfied"])
            self.assertEqual([m["kind"] for m in goal["missing"]], ["video"])
            self.assertEqual([a["path"] for a in goal["artifacts"]], ["index.html", "report.md"])
            events = store.events(final.id)
            self.assertFalse(any(e["type"] == "task_succeeded" for e in events))
            # The chain/event detail preserves the goal verdict for the UI/audit.
            failed = next(e for e in events if e["type"] == "task_failed")
            self.assertEqual(failed["payload"]["detail"]["goal"]["missing"][0]["kind"], "video")
            store.verify_chain(final.id)
            # Recovery reconstructs the gap feedback from the chain.
            memory = loop.restore(final)
            self.assertTrue(memory.goal_feedback)
            self.assertEqual(memory.goal_feedback[-1]["code"], "GOAL_DELIVERABLE_MISSING")

    def test_explicit_video_path_must_exist_and_match_container(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            rounds = [
                [{"id": "report", "tool": "write_file", "arguments": {
                    "path": "report.md", "content": "# done\n",
                }}],
                [{"id": "wrong", "tool": "write_file", "arguments": {
                    "path": "other.mp4", "content": "not valid video",
                }}],
            ]
            final, store, world, provider, loop = _run_loop(
                root, "输出 clip.mp4", rounds, max_calls=2,
            )
            self.assertEqual(final.status, "failed")
            self.assertEqual(final.failure["code"], "GOAL_DELIVERABLE_MISSING")
            goal = final.failure["goal"]
            self.assertEqual(goal["missing"][0]["path"], "clip.mp4")
            self.assertIn("clip.mp4", final.failure["message"])

    def test_blocked_failure_keeps_goal_gap_and_partial_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            rounds = [
                [{"id": "report", "tool": "write_file", "arguments": {
                    "path": "report.md", "content": "# done\n",
                }}],
                [{"id": "blocked", "tool": "report_blocked", "arguments": {
                    "reason": "insufficient_evidence",
                }}],
            ]
            final, store, world, provider, loop = _run_loop(
                root, "生成一个鹈鹕骑单车的视频", rounds, max_calls=4,
            )
            self.assertEqual(final.status, "failed")
            self.assertEqual(final.failure["code"], "INSUFFICIENT_EVIDENCE")
            self.assertIn("缺少必需交付物：视频", final.failure["message"])
            self.assertFalse(final.failure["goal"]["satisfied"])
            self.assertEqual(final.failure["goal"]["missing"][0]["kind"], "video")
            store.verify_chain(final.id)

    def test_objective_without_deliverable_contract_keeps_existing_semantics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            rounds = [
                [{"id": "report", "tool": "write_file", "arguments": {
                    "path": "report.md", "content": "# fixed\n",
                }}],
            ]
            final, store, world, provider, loop = _run_loop(
                root, "修复视频播放 bug", rounds,
            )
            self.assertEqual(final.status, "succeeded", final.failure)
            self.assertNotIn("goal", final.result)
            self.assertNotIn("goal_status", provider.contexts[0])
            store.verify_chain(final.id)

    def test_world_gate_and_motion_web_delegation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            sandbox = WorkspaceSandbox(root / "workspace")
            sandbox.ensure()
            spec = resolve_task_contract(
                "general-research", "创建 pelican_bike/index.html 并写 report.md",
                {"mode": "open", "origin_thread": {"messages": [
                    {"role": "user", "text": "生成一个鹈鹕骑单车的视频"},
                ]}},
            )
            world = GeneralWorld(spec, sandbox=sandbox)
            result = world.verify_completion(objective="生成一个鹈鹕骑单车的视频")
            self.assertEqual(result["goal"]["missing"][0]["kind"], "video")
            (sandbox.root / "pelican_bike").mkdir(parents=True)
            (sandbox.root / "pelican_bike" / "index.html").write_text(
                "<html><body>page</body></html>", encoding="utf-8",
            )
            (sandbox.root / "out.mp4").write_bytes(_video_bytes())
            result = world.verify_completion(objective="生成一个鹈鹕骑单车的视频")
            self.assertTrue(result["goal"]["satisfied"])


if __name__ == "__main__":
    unittest.main()
