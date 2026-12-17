"""R4: bind completion verdicts to the actual deliverable path, hash and evidence."""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.domains.general import GENERAL_DOMAIN  # noqa: E402
from flowagent.tools.general.sandbox import WorkspaceSandbox  # noqa: E402
from flowagent.tools.general.world import (  # noqa: E402
    GeneralWorld,
    normalize_motion_artifact_path,
    objective_motion_targets,
)


CANVAS = "<!doctype html><html><body><canvas id='scene' width='900' height='600'></canvas></body></html>"
STATIC = CANVAS + "<script>const c=document.querySelector('canvas').getContext('2d');c.fillRect(0,0,10,10);</script>"


def _sha(data: str | bytes) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _canvas_probe(sha: str) -> dict:
    frames = [
        {"time_ms": t, "name": f"frame-{t:04d}.png", "sha256": f"{i}" * 64,
         "width": 900, "height": 600}
        for i, t in enumerate((0, 300, 600, 900), start=1)
    ]
    geometry = [
        {"canvas": {"count": 1, "samples": [{"width": 900, "height": 600, "nonblank": True}]},
         "canvas_signature": "frame-a"},
        {"canvas": {"count": 1, "samples": [{"width": 900, "height": 600, "nonblank": True}]},
         "canvas_signature": "frame-b"},
    ]
    return {
        "ok": True, "implementation": "canvas", "html_sha256": sha,
        "canvas_count": 1, "canvas_nonblank": True, "canvas_frames": 4,
        "page_errors": [], "frames": frames, "geometry": geometry,
    }


class TargetResolutionTests(unittest.TestCase):
    def test_path_normalization_and_goal_extraction(self) -> None:
        self.assertEqual(normalize_motion_artifact_path("./pelican_bike/index.html"),
                         "pelican_bike/index.html")
        for bad in ("/abs/index.html", "../escape.html", "a\\b.html", "", "notes.md",
                    ".git/index.html"):
            self.assertIsNone(normalize_motion_artifact_path(bad), bad)
        self.assertEqual(
            objective_motion_targets("在工作区创建 pelican_bike/index.html 与 record.js，用 Canvas 绘制动画"),
            ["pelican_bike/index.html"],
        )
        self.assertEqual(
            objective_motion_targets("参考 template.html 创建 scenes/main.html，用 Canvas 绘制动画"),
            ["scenes/main.html"],
        )
        self.assertEqual(
            objective_motion_targets("生成循环动画，主产物为 final/scene.html"),
            ["final/scene.html"],
        )

    def test_explicit_spec_wins_and_invalid_spec_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            root.mkdir()
            world = GeneralWorld(
                {"fastProfile": "motion-canvas", "artifactPath": "final/main.html"},
                sandbox=WorkspaceSandbox(root),
            )
            resolved = world.resolve_motion_targets(
                "创建自包含 HTML 循环动画",
                [
                    {"tool": "write_file", "arguments": {"path": "a.html"},
                     "result": {"path": "a.html", "changed": True}},
                ],
            )
            self.assertEqual(resolved["targets"], ["final/main.html"])
            self.assertEqual(resolved["reason"], "spec")
            bad = GeneralWorld(
                {"fastProfile": "motion-canvas", "artifactPath": "../escape.html"},
                sandbox=WorkspaceSandbox(root),
            )
            violations, _ = bad._verify_motion_completion("创建动画", [])
            self.assertEqual(violations, ["motion quality: spec.artifactPath must be a relative .html/.htm path"])

    def test_declared_verification_target_prefers_bound_goal_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.write("report.md", "# done\n")
            sandbox.write("pelican_bike/index.html", CANVAS)
            world = GeneralWorld(
                {"fastProfile": "motion-canvas"},
                sandbox=sandbox,
                motion_probe=SimpleNamespace(
                    probe=lambda path, times=None: _canvas_probe(_sha(CANVAS)),
                ),
            )
            observations = [
                {"tool": "write_file", "arguments": {"path": "report.md"},
                 "result": {"path": "report.md", "changed": True, "sha256_after": _sha("# done\n")}},
                {"tool": "write_file", "arguments": {"path": "pelican_bike/index.html"},
                 "result": {"path": "pelican_bike/index.html", "changed": True,
                            "sha256_after": _sha(CANVAS)}},
            ]
            target = world.motion_verification_target(
                "在工作区创建 pelican_bike/index.html，用 Canvas 绘制循环动画",
                observations,
            )
            self.assertEqual(target, {
                "path": "pelican_bike/index.html", "sha256": _sha(CANVAS),
            })


class ProbeIntegrityTests(unittest.TestCase):
    def test_probe_hash_mismatch_and_mutation_fail_the_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.write("pelican_bike/index.html", CANVAS)
            good_sha = _sha(CANVAS)

            class StaleProbe:
                def probe(self, path, times=None):
                    return {"ok": True, "implementation": "canvas",
                            "html_sha256": "0" * 64}

            world = GeneralWorld(
                {"fastProfile": "motion-canvas"},
                sandbox=sandbox, motion_probe=StaleProbe(),
            )
            result = world.verify_completion(
                objective="创建 pelican_bike/index.html 循环动画",
                observations=[],
            )
            self.assertEqual(result["motion"]["status"], "fail")
            self.assertIn("probe verified different content",
                          " ".join(result["violations"]))

            class MutatingProbe:
                def probe(self, path, times=None):
                    # Change the bytes after the host read them but before the
                    # host re-hashes after the probe.
                    target = sandbox.root / path
                    target.write_text(STATIC, encoding="utf-8")
                    return {"ok": True, "implementation": "canvas",
                            "html_sha256": good_sha}

            world2 = GeneralWorld(
                {"fastProfile": "motion-canvas"},
                sandbox=sandbox, motion_probe=MutatingProbe(),
            )
            result2 = world2.verify_completion(
                objective="创建 pelican_bike/index.html 循环动画",
                observations=[],
            )
            self.assertIn("changed during verification",
                          " ".join(result2["violations"]))

    def test_motion_check_result_carries_artifact_identity_and_cache_keeps_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.write("pelican_bike/index.html", CANVAS)
            sha = _sha(CANVAS)

            class Probe:
                calls = 0

                def probe(self, path, times=None):
                    Probe.calls += 1
                    return {"ok": True, "implementation": "canvas", "html_sha256": sha,
                            "canvas_count": 1, "canvas_nonblank": True, "canvas_frames": 4}

            world = GENERAL_DOMAIN.create_world(
                spec={"mode": "open", "fastProfile": "motion-canvas"},
                sandbox=sandbox, motion_probe=Probe(),
            )
            tools = {spec.name: spec for spec in GENERAL_DOMAIN.build_tools(world)}
            first = tools["motion_check"].handler({"path": "pelican_bike/index.html"})
            second = tools["motion_check"].handler({"path": "pelican_bike/index.html"})
            self.assertEqual(first["artifact"],
                             {"path": "pelican_bike/index.html", "sha256": sha,
                              "bytes": len(CANVAS.encode())})
            self.assertEqual(second["artifact"], first["artifact"])
            self.assertEqual(second["path"], "pelican_bike/index.html")
            self.assertEqual(second["sha256"], sha)
            self.assertTrue(second["cached"])
            self.assertEqual(Probe.calls, 1)

    def test_preview_style_unrelated_html_scan_is_not_used(self) -> None:
        # A static unrelated HTML in the workspace must not fail a correct
        # nested deliverable (the temporary scan-all approach would fail).
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            sandbox = WorkspaceSandbox(root)
            sandbox.write("unrelated.html", STATIC)
            sandbox.write("pelican_bike/index.html", CANVAS)
            sha = _sha(CANVAS)
            world = GeneralWorld(
                {"fastProfile": "motion-canvas"},
                sandbox=sandbox,
                motion_probe=SimpleNamespace(
                    probe=lambda path, times=None: _canvas_probe(sha),
                ),
            )
            result = world.verify_completion(
                objective="创建 pelican_bike/index.html 用 Canvas 绘制动画",
                observations=[
                    {"tool": "write_file", "arguments": {"path": "pelican_bike/index.html"},
                     "result": {"path": "pelican_bike/index.html", "changed": True}},
                ],
            )
            self.assertEqual(result["violations"], [])
            self.assertEqual([a["path"] for a in result["motion"]["artifacts"]],
                             ["pelican_bike/index.html"])


if __name__ == "__main__":
    unittest.main()
