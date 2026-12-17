"""SURGERY-05 A: one canonical execution contract for every admission entry.

The real failure: the same Canvas-animation goal was classified as a motion
task by Work intake, but Chat confirmation, direct API and scheduled runs
dropped the profile entirely. These tests pin the canonical resolution and
compare the real HTTP entries against it.
"""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.task_contract import (  # noqa: E402
    MOTION_CANVAS_PROFILE,
    MOTION_DECLARATIVE_PROFILE,
    MOTION_TOOLSET,
    motion_implementation,
    resolve_task_contract,
    validate_contract_fields,
)
from flowagent.intake import clarify  # noqa: E402
from tests.server_harness import ConsoleServer, request  # noqa: E402

CANVAS_GOAL = (
    "创建一个自包含的 HTML 文件，用 Canvas/SVG 绘制一只骑自行车的鹈鹕并做循环动画，"
    "可直接在浏览器预览播放"
)
DECLARATIVE_GOAL = (
    "编写单文件HTML，内含SVG动画：卡通鹈鹕骑带辐条自行车；纯CSS Keyframes控制，无外部库。"
)


class ClassificationTests(unittest.TestCase):
    def test_canvas_and_declarative_objectives_are_distinct(self) -> None:
        self.assertEqual(motion_implementation(CANVAS_GOAL), "canvas")
        self.assertEqual(motion_implementation(DECLARATIVE_GOAL), "declarative")
        self.assertIsNone(motion_implementation("整理一下这周的行程"))
        self.assertIsNone(motion_implementation("修复登录接口并补充回归测试"))

    def test_contract_fields_are_canonical_and_do_not_mutate_input(self) -> None:
        original = {"mode": "script", "source": "chat-action"}
        spec = resolve_task_contract("general-research", CANVAS_GOAL, original)
        self.assertEqual(spec["mode"], "open")
        self.assertEqual(spec["fastProfile"], MOTION_CANVAS_PROFILE)
        self.assertEqual(spec["toolset"], list(MOTION_TOOLSET))
        self.assertEqual(original, {"mode": "script", "source": "chat-action"})

        declarative = resolve_task_contract("general-research", DECLARATIVE_GOAL, None)
        self.assertEqual(declarative["fastProfile"], MOTION_DECLARATIVE_PROFILE)
        self.assertEqual(declarative["toolset"], list(MOTION_TOOLSET))

    def test_explicit_project_and_non_general_contracts_are_left_alone(self) -> None:
        project = {"mode": "open", "project": {"path": "/tmp/repo"},
                   "verification": {"command": "python3", "args": ["verify.py"]}}
        self.assertEqual(resolve_task_contract("general-research", CANVAS_GOAL, project), project)
        self.assertIsNone(resolve_task_contract("full", CANVAS_GOAL, None))
        self.assertIsNone(resolve_task_contract("general-research", "整理行程", None))

    def test_malformed_profile_contracts_fail_closed(self) -> None:
        from types import SimpleNamespace

        scenario = SimpleNamespace(allowed_tools=("write_file", "motion_check"))
        validate_contract_fields({"fastProfile": "motion-canvas", "toolset": ["write_file"]}, scenario)
        with self.assertRaises(ValueError):
            validate_contract_fields({"fastProfile": "made-up"}, scenario)
        with self.assertRaises(ValueError):
            validate_contract_fields({"toolset": ["not_a_tool"]}, scenario)
        with self.assertRaises(ValueError):
            validate_contract_fields({"toolset": "write_file"}, scenario)

    def test_static_goals_do_not_require_motion(self) -> None:
        for goal in ("请用 HTML Canvas 绘制静态柱状图，不要动画", "单文件HTML统计表",
                     "HTML Canvas chart", "CSS layout without animation", "静态SVG，无动效"):
            with self.subTest(goal=goal):
                self.assertIsNone(motion_implementation(goal))
                scope = {"mode": "open", "toolset": ["read_file_raw"]}
                self.assertEqual(resolve_task_contract("general-research", goal, scope), scope)
        self.assertEqual(motion_implementation("用Canvas绘制循环动画"), "canvas")
        self.assertEqual(motion_implementation("用SVG绘制动画"), "declarative")

    def test_motion_scope_cannot_be_widened_or_invalid_fields_overwritten(self) -> None:
        for bad in ({"toolset": ["read_file_raw"]}, {"toolset": ["write_file", "invalid"]},
                    {"toolset": []}, {"toolset": None}, {"toolset": "write_file"},
                    {"mode": "invalid"}, {"fastProfile": "invalid"}, {"fastProfile": "motion-render"}):
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                resolve_task_contract("general-research", CANVAS_GOAL, bad)
        scope = {"toolset": ["write_file", "read_file_raw"]}
        spec = clarify(message=CANVAS_GOAL, template="general-research", spec=scope)["task"]["spec"]
        self.assertEqual(spec["toolset"], scope["toolset"])
        self.assertEqual(resolve_task_contract("general-research", CANVAS_GOAL, spec), spec)

    def test_empty_scope_never_falls_back_to_the_full_scenario(self) -> None:
        from console_run_driver import filter_toolset

        for malformed in ([], [""], [" "], [None], None, "write_file"):
            with self.subTest(scope=malformed):
                spec = {"toolset": malformed}
                with self.assertRaises(ValueError):
                    validate_contract_fields(spec)
                with self.assertRaises(ValueError):
                    filter_toolset(spec, ["write_file"])
        self.assertEqual(filter_toolset({}, ["write_file"]), (["write_file"], []))

    def test_intake_uses_the_same_canvas_contract(self) -> None:
        turn = clarify(message=CANVAS_GOAL, template="general-research")
        spec = turn["task"]["spec"]
        self.assertEqual(spec["mode"], "open")
        self.assertEqual(spec["fastProfile"], MOTION_CANVAS_PROFILE)
        self.assertEqual(spec["toolset"], list(MOTION_TOOLSET))
        declarative = clarify(message=DECLARATIVE_GOAL, template="general-research")
        self.assertEqual(declarative["task"]["spec"]["fastProfile"], MOTION_DECLARATIVE_PROFILE)


class EntryConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(cls._tmp.name)
        cls.server = ConsoleServer(
            runs_dir=root / "runs",
            config_dir=root / "config",
            timeout=30,
            extra_env={
                "FCODE_CHAT_MOCK_DELAY": "0",
                "FCODE_CHAT_MOCK_ACTION": json.dumps(
                    {"goal": CANVAS_GOAL, "mode": "script", "reason": "single-file animation"},
                    ensure_ascii=False,
                ),
            },
        )
        # unittest runs cleanups in reverse order. Stop all writers first.
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.addClassCleanup(cls.server.stop)
        cls.server.start()

    @classmethod
    def _post(cls, path: str, payload: dict) -> tuple[int, str]:
        return request(
            cls.server.url(path), method="POST",
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"), timeout=20.0,
        )

    @staticmethod
    def _contract(spec: dict) -> tuple:
        return (spec.get("mode"), spec.get("fastProfile"), tuple(spec.get("toolset") or ()))

    def test_motion_admission_rejects_invalid_overrides_before_starting(self) -> None:
        for endpoint in ("/api/runs", "/api/intake"):
            for spec in ({"toolset": []}, {"toolset": ["read_file_raw"]},
                         {"toolset": ["write_file", "unknown"]}, {"fastProfile": "invalid"}):
                with self.subTest(endpoint=endpoint, spec=spec):
                    status, body = self._post(endpoint, {
                        "template": "general-research", "objective": CANVAS_GOAL,
                        "message": CANVAS_GOAL, "spec": spec, "model": "mock",
                    })
                    self.assertEqual(status, 400, body)

    def test_work_chat_and_direct_api_get_the_same_contract(self) -> None:
        expected_contract = ("open", MOTION_CANVAS_PROFILE, tuple(MOTION_TOOLSET))

        status, body = self._post("/api/intake", {
            "template": "general-research", "message": CANVAS_GOAL, "approval": "off",
        })
        self.assertEqual(status, 200, body)
        intake_task = json.loads(body)["task"]
        self.assertEqual(self._contract(intake_task["spec"]), expected_contract)

        status, body = self._post("/api/runs", intake_task | {"model": "mock"})
        self.assertEqual(status, 202, body)
        direct_run = json.loads(body)
        self.assertEqual(self._contract(direct_run["spec"]), expected_contract)

        # Chat proposal + confirmation is the path that lost the profile.
        status, stream = self._post("/api/chat/send", {"text": "做个动画", "model": "mock"})
        self.assertEqual(status, 200, stream[:300])
        frames = [
            json.loads(line[5:].strip())
            for line in stream.splitlines()
            if line.startswith("data:") and line[5:].strip()
        ]
        done = [frame for frame in frames if frame.get("type") == "done"]
        self.assertTrue(done, stream[:400])
        thread_id = done[-1]["thread_id"]
        status, body = request(self.server.url(f"/api/chat/threads/{thread_id}"))
        self.assertEqual(status, 200, body)
        assistant = json.loads(body)["messages"][-1]
        self.assertEqual(assistant["action"]["mode"], "script")

        status, body = self._post(f"/api/chat/threads/{thread_id}/confirm", {
            "messageId": assistant["id"], "model": "mock",
        })
        self.assertEqual(status, 202, body)
        chat_run = json.loads(body)["run"]
        self.assertEqual(self._contract(chat_run["spec"]), expected_contract)
        self.assertEqual(chat_run["spec"]["source"], "chat-action")
        self.assertIn("origin_thread", chat_run["spec"])


class ScheduledContractTests(unittest.TestCase):
    def test_scheduled_fire_gets_the_same_contract(self) -> None:
        from console_manager import RunManager

        with tempfile.TemporaryDirectory() as tmp:
            manager = RunManager(None, "", 0.0, runs_dir=pathlib.Path(tmp) / "runs")
            manager._run_thread = lambda run, **kwargs: None
            run_id = manager._scheduled_create({
                "objective": CANVAS_GOAL,
                "template": "general-research",
                "approval": "off",
                "model": "mock",
            })
            run = manager.get(run_id)
            self.assertEqual(run.spec["mode"], "open")
            self.assertEqual(run.spec["fastProfile"], MOTION_CANVAS_PROFILE)
            self.assertEqual(run.spec["toolset"], list(MOTION_TOOLSET))


if __name__ == "__main__":
    unittest.main()
