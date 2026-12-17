"""Host-derived goal contract: preserve requested outcomes without tool-specific rules."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.chat import merge_action  # noqa: E402
from flowagent.chat_protocol import parse_action_block  # noqa: E402
from flowagent.core.hashing import canonical_json  # noqa: E402
from flowagent.goal_contract import (  # noqa: E402
    GOAL_CONTRACT_VERSION,
    derive_goal_contract,
    goal_contract_for,
    normalize_goal_contract,
    origin_user_goal,
)
from flowagent.task_contract import resolve_task_contract  # noqa: E402


def kinds(contract: dict | None) -> list[str]:
    if not contract:
        return []
    return [item["kind"] for item in contract["deliverables"]]


class DerivationTests(unittest.TestCase):
    def test_historical_user_goal_requires_video_not_implementation_html(self) -> None:
        user_goal = "生成一个鹈鹕骑单车的视频"
        contract = goal_contract_for(
            user_goal=user_goal,
            objective="在工作区创建 pelican_bike/index.html 与 record.js，用 Canvas 绘制动画并用 MediaRecorder 导出 webm",
        )
        self.assertEqual(contract["statement"], user_goal)
        self.assertEqual(contract["source"], "user-goal")
        self.assertEqual(kinds(contract), ["video"])
        self.assertEqual(contract["deliverables"][0]["path"], "")
        self.assertEqual(contract["deliverables"][0]["acceptance"], "host-probe")

    def test_reference_inputs_and_product_names_are_not_deliverables(self) -> None:
        self.assertIsNone(derive_goal_contract("修复视频播放 bug"))
        self.assertIsNone(derive_goal_contract("创建一个视频播放器"))
        self.assertIsNone(derive_goal_contract("做一个图片查看器"))
        self.assertIsNone(derive_goal_contract("优化音频处理流程"))

    def test_reference_paths_are_not_requirements(self) -> None:
        contract = derive_goal_contract("读取 data.csv 并生成 summary.md")
        self.assertEqual(kinds(contract), ["document"])
        self.assertEqual([d["path"] for d in contract["deliverables"]], ["summary.md"])
        contract = derive_goal_contract("参考 template.html 创建 out.html")
        self.assertEqual(kinds(contract), ["web"])
        self.assertEqual([d["path"] for d in contract["deliverables"]], ["out.html"])
        contract = derive_goal_contract("参考图片生成海报")
        self.assertEqual(kinds(contract), ["image"])

    def test_animation_is_not_treated_as_video_without_video_request(self) -> None:
        contract = derive_goal_contract("生成一个鹈鹕骑单车的循环动画 HTML 页面")
        self.assertNotIn("video", kinds(contract))
        self.assertIn("web", kinds(contract))

    def test_all_supported_kinds_and_explicit_output_paths(self) -> None:
        self.assertEqual(kinds(derive_goal_contract("生成一段音频")), ["audio"])
        self.assertEqual(kinds(derive_goal_contract("生成一张海报")), ["image"])
        self.assertEqual(kinds(derive_goal_contract("写一份报告")), ["document"])
        self.assertEqual(kinds(derive_goal_contract("生成一个数据表 CSV")), ["data"])
        self.assertEqual(kinds(derive_goal_contract("生成一个网页")), ["web"])
        contract = derive_goal_contract("渲染并输出 active/clip.webm")
        self.assertEqual(kinds(contract), ["video"])
        self.assertEqual(contract["deliverables"][0]["path"], "active/clip.webm")
        multi = derive_goal_contract("生成一个视频，并写一份 report.md")
        self.assertEqual({d["id"] for d in multi["deliverables"]},
                         {"video", "document:report.md"})

    def test_origin_turn_is_authoritative_over_model_rewritten_objective(self) -> None:
        origin = {
            "version": "fcode.chat-origin/v2",
            "messages": [
                {"role": "user", "text": "生成一个鹈鹕骑单车的视频"},
                {"role": "assistant", "text": "我可以做一个 HTML 动画"},
            ],
        }
        self.assertEqual(origin_user_goal(origin), "生成一个鹈鹕骑单车的视频")
        followup = {
            "version": "fcode.chat-origin/v2",
            "messages": [
                {"role": "user", "text": "生成一个鹈鹕骑单车的视频"},
                {"role": "assistant", "text": "先做了一版 HTML 动画"},
                {"role": "user", "text": "为什么出错"},
            ],
        }
        self.assertEqual(
            origin_user_goal(followup), "生成一个鹈鹕骑单车的视频",
            "a follow-up question must not erase the requested deliverable",
        )
        spec = resolve_task_contract(
            "general-research",
            "在工作区创建 pelican_bike/index.html 并录制 webm",
            {"mode": "open", "origin_thread": origin},
        )
        self.assertEqual(spec["mode"], "open")
        self.assertEqual(spec["goalContract"]["source"], "user-goal")
        self.assertEqual(kinds(spec["goalContract"]), ["video"])
        # If the user turn is too vague, the concrete objective is the fallback.
        weak = {
            "version": "fcode.chat-origin/v2",
            "messages": [{"role": "user", "text": "继续刚才那个"}],
        }
        fallback = resolve_task_contract(
            "general-research", "生成一个视频 out.mp4",
            {"mode": "open", "origin_thread": weak},
        )
        self.assertEqual(kinds(fallback["goalContract"]), ["video"])
        self.assertEqual(fallback["goalContract"]["deliverables"][0]["path"], "out.mp4")
        # An explicit confirmation-card edit is newer than the old chat turn.
        edited = resolve_task_contract(
            "general-research", "制作 HTML 动画页面",
            {"mode": "script", "origin_thread": origin, "userGoal": "制作 HTML 动画页面"},
        )
        self.assertEqual(kinds(edited["goalContract"]), ["web"])
        self.assertEqual(edited["goalContract"]["statement"], "制作 HTML 动画页面")


    def test_latest_change_beats_stale_action_and_survives_confirmation(self):
        for phrase, expected in [
            ("不要视频了，改做网页", ["web"]), ("不用做视频了，给我一张图片", ["image"]),
            ("改成一张图片", ["image"]), ("别生成视频，输出 poster.png", ["image"]),
            ("不要再做视频了改为网页", ["web"]), ("Switch to an image", ["image"]),
            ("再加一张封面", ["video", "image"]), ("为什么出错", ["video"]),
        ]:
            with self.subTest(phrase=phrase):
                spec = {"mode": "open", "origin_thread": {"messages": [
                    {"role": "user", "text": "生成一个视频"},
                    {"role": "user", "text": phrase},
                    {"role": "assistant", "text": "生成旧视频"},
                    {"role": "user", "text": "继续"},
                ]}}
                for _ in range(2):
                    spec = resolve_task_contract("general-research", "制作一个视频", spec)
                    self.assertEqual(kinds(spec["goalContract"]), expected)

    def test_cancel_does_not_restore_previous_or_model_goal(self):
        origin = {"messages": [{"role": "user", "text": "生成一个视频"},
                               {"role": "user", "text": "不要视频了"}]}
        with self.assertRaisesRegex(ValueError, "取消"):
            resolve_task_contract("general-research", "制作一个视频", {"origin_thread": origin})
        spec = resolve_task_contract("general-research", "输出图像", {
            "origin_thread": origin, "userGoal": "改为 cover.png"})
        self.assertEqual(kinds(spec["goalContract"]), ["image"])
        self.assertEqual(spec["goalContract"]["deliverables"][0]["path"], "cover.png")


class ContractValidationTests(unittest.TestCase):
    def test_resolve_contract_direct_and_validation(self) -> None:
        spec = resolve_task_contract(
            "general-research", "生成一个鹈鹕骑单车的视频", None,
        )
        self.assertIsNotNone(spec)
        self.assertEqual(kinds(spec["goalContract"]), ["video"])
        self.assertEqual(canonical_json(spec["goalContract"]), canonical_json({
            "version": GOAL_CONTRACT_VERSION,
            "statement": "生成一个鹈鹕骑单车的视频",
            "deliverables": spec["goalContract"]["deliverables"],
            "source": "objective",
        }))
        self.assertEqual(
            resolve_task_contract("general-research", "只读查询", None), None,
        )
        self.assertEqual(
            resolve_task_contract("full", "生成一个鹈鹕骑单车的视频", {"mode": "script"}),
            {"mode": "script"},
        )
        project_spec = {"mode": "open", "project": {"path": "/tmp/example"}}
        self.assertEqual(
            resolve_task_contract("general-research", "生成一个视频", project_spec),
            project_spec,
        )
        with self.assertRaises(ValueError):
            resolve_task_contract(
                "general-research", "查询",
                {"mode": "open", "goalContract": {"version": "wrong"}},
            )

    def test_normalize_rejects_bad_shapes_and_unsafe_paths(self) -> None:
        good = derive_goal_contract("输出 out.mp4")
        self.assertEqual(normalize_goal_contract(good), good)
        for bad in (
            {"version": GOAL_CONTRACT_VERSION, "statement": "x", "deliverables": []},
            {"version": GOAL_CONTRACT_VERSION, "statement": "x",
             "deliverables": [{"kind": "unknown"}]},
            {"version": GOAL_CONTRACT_VERSION, "statement": "x",
             "deliverables": [{"kind": "video", "path": "../escape.mp4"}]},
            {"version": GOAL_CONTRACT_VERSION, "statement": "", "deliverables": [{"kind": "video"}]},
        ):
            with self.assertRaises(ValueError):
                normalize_goal_contract(bad)

    def test_chat_open_mode_is_accepted_and_prompted(self) -> None:
        merged = merge_action({"goal": "生成一个视频", "mode": "script"}, mode="open")
        self.assertEqual(merged["mode"], "open")
        _, parsed = parse_action_block(
            '```fcode_action\n{"goal": "生成一个视频", "mode": "open"}\n```'
        )
        self.assertEqual(parsed["mode"], "open")


if __name__ == "__main__":
    unittest.main()
