"""SURGERY-05 B: capability-aware validation for Canvas/rAF animations.

The old static analyzer reported a Canvas/rAF page as a hard CSS-keyframe
failure, which drove the model into adding hidden fake DOM nodes and still
failed. The validator now classifies the implementation and uses rendered
canvas frames for Canvas/rAF while keeping the strict declarative contract for
CSS/SVG.
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "viewer"))

from flowagent.tools.general.motion_quality import (  # noqa: E402
    analyze_motion,
    detect_motion_implementation,
    merge_quality,
)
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
  ctx.arc(200 + Math.sin(t / 300) * 120, 300, 40, 0, Math.PI * 2);
  ctx.fill();
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
</script></body></html>"""

BLANK_CANVAS_HTML = """<!doctype html><html><body>
<canvas id="scene" width="900" height="600"></canvas>
</body></html>"""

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

HIDDEN_PROBE_HACK_HTML = STATIC_CANVAS_HTML.replace(
    "</body>",
    """<style>
    @keyframes wheel-spin { to { transform: rotate(360deg); } }
    @keyframes scenery-scroll { to { transform: translateX(-140px); } }
    .motion-probe { position: absolute; width: 1px; height: 1px; opacity: 0; }
    .motion-probe .wheel { animation: wheel-spin 1s linear infinite; }
    .motion-probe .scenery { animation: scenery-scroll 1s linear infinite; }
    </style><div class="motion-probe">
      <div class="wheel"><svg><circle r="60"></circle></svg></div>
      <div class="leg"></div><div class="foot"></div><div class="pedal"></div>
      <div class="hip"></div><div class="scenery"></div>
    </div></body>""",
)


def canvas_probe(signatures, *, nonblank=True, width=900, height=600,
                 count=1, page_errors=None):
    geometry = []
    for index, signature in enumerate(signatures):
        geometry.append({
            "time_ms": index * 300,
            "canvas": {
                "count": count,
                "samples": [{
                    "width": width,
                    "height": height,
                    "distinct_colors": 4 if nonblank else 1,
                    "nonblank": nonblank,
                }],
            },
            "canvas_signature": signature,
            "feet": 0, "pedals": 0, "legs": 0, "wheels": 0, "hips": 0,
            "animation_names": {"wheel": [], "leg": [], "background": []},
            "foot_pedal_px": [], "foot_pedal_details": [],
            "leg_details": [], "foot_centers": [], "hip_centers": [],
            "wheel_boxes": [], "scene_box": {"x": 0, "y": 0, "w": 900, "h": 600},
            "leg_wheel_overlap_px2": 0, "leg_leg_overlap_px2": 0,
        })
    return {
        "ok": True,
        "implementation": "canvas",
        "canvas_count": count,
        "page_errors": list(page_errors or []),
        "frames": [
            {"time_ms": index * 300, "name": f"frame-{index}.png",
             "sha256": "b" * 64, "width": width, "height": height}
            for index in range(len(signatures))
        ],
        "geometry": geometry,
        "contact": "",
    }


class CanvasStaticClassificationTests(unittest.TestCase):
    def test_canvas_is_classified_and_not_reported_as_css_failure(self) -> None:
        self.assertEqual(detect_motion_implementation(CANVAS_HTML), "canvas")
        self.assertEqual(detect_motion_implementation("<div>plain</div>"), "declarative")
        result = analyze_motion(CANVAS_HTML)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["implementation"], "canvas")
        self.assertEqual(result["motion_measurement"], "static_not_applicable")
        self.assertFalse(any("missing radius" in issue for issue in result["issues"]))
        self.assertFalse(any("missing scroll" in issue for issue in result["issues"]))

    def test_canvas_without_probe_is_unverified_not_fail(self) -> None:
        merged = merge_quality(analyze_motion(CANVAS_HTML), None)
        self.assertEqual(merged["status"], "unverified")
        self.assertEqual(merged["implementation"], "canvas")
        self.assertEqual(merged["coverage"]["required"],
                         ["frame_capture", "canvas_rendered", "frame_motion"])
        self.assertFalse(merged["coverage"]["complete"])
        self.assertTrue(any("rendered frame" in issue for issue in merged["issues"]))

    def test_canvas_probe_passes_on_nonblank_changing_frames(self) -> None:
        merged = merge_quality(
            analyze_motion(CANVAS_HTML),
            canvas_probe(["sig-1", "sig-2", "sig-3", "sig-4"]),
        )
        self.assertEqual(merged["status"], "pass", merged)
        self.assertEqual(merged["score"], 100)
        self.assertEqual(merged["motion_measurement"], "rendered_frames")
        self.assertEqual(merged["canvas_count"], 1)
        self.assertTrue(merged["canvas_nonblank"])
        self.assertEqual(merged["canvas_frames"], 4)
        self.assertTrue(merged["coverage"]["complete"])

    def test_blank_canvas_is_a_true_failure(self) -> None:
        merged = merge_quality(
            analyze_motion(BLANK_CANVAS_HTML),
            canvas_probe(["empty", "empty", "empty"], nonblank=False),
        )
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "CANVAS_BLANK"
                            for fix in merged["required_fixes"]))

    def test_static_canvas_is_a_true_failure(self) -> None:
        merged = merge_quality(
            analyze_motion(STATIC_CANVAS_HTML),
            canvas_probe(["same", "same", "same"]),
        )
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "ANIMATION_STATIC"
                            for fix in merged["required_fixes"]))

    def test_page_error_is_a_true_failure(self) -> None:
        merged = merge_quality(
            analyze_motion(CANVAS_HTML),
            canvas_probe(["a", "b"], page_errors=["TypeError: boom"]),
        )
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "PAGE_ERROR"
                            for fix in merged["required_fixes"]))

    def test_hidden_probe_nodes_cannot_turn_a_static_canvas_into_a_pass(self) -> None:
        self.assertEqual(detect_motion_implementation(HIDDEN_PROBE_HACK_HTML), "canvas")
        merged = merge_quality(
            analyze_motion(HIDDEN_PROBE_HACK_HTML),
            canvas_probe(["same", "same"]),
        )
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "ANIMATION_STATIC"
                            for fix in merged["required_fixes"]))


@unittest.skipUnless(shutil.which("node") and PLAYWRIGHT.exists(), "Playwright unavailable")
class CanvasMotionProbeTests(unittest.TestCase):
    def _probe(self, html: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp) / "ws"
            root.mkdir()
            (root / "index.html").write_text(html, encoding="utf-8")
            probe = MotionProbe(root, pathlib.Path(tmp) / "frames")
            result = probe.probe("index.html", times=(0, 250, 500, 750))
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["implementation"], "canvas")
            return result

    def test_real_canvas_raf_animation_passes_rendered_validation(self) -> None:
        result = self._probe(CANVAS_HTML)
        merged = merge_quality(analyze_motion(CANVAS_HTML), result)
        self.assertEqual(merged["status"], "pass", merged)
        self.assertEqual(merged["implementation"], "canvas")
        self.assertEqual(merged["motion_measurement"], "rendered_frames")
        self.assertEqual(merged["canvas_count"], 1)
        self.assertTrue(merged["canvas_nonblank"])
        self.assertGreaterEqual(merged["canvas_frames"], 2)
        self.assertTrue(merged["coverage"]["complete"])
        self.assertEqual(merged["page_errors"], [])

    def test_real_blank_canvas_fails(self) -> None:
        result = self._probe(BLANK_CANVAS_HTML)
        merged = merge_quality(analyze_motion(BLANK_CANVAS_HTML), result)
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "CANVAS_BLANK"
                            for fix in merged["required_fixes"]))

    def test_real_static_canvas_fails(self) -> None:
        result = self._probe(STATIC_CANVAS_HTML)
        merged = merge_quality(analyze_motion(STATIC_CANVAS_HTML), result)
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "ANIMATION_STATIC"
                            for fix in merged["required_fixes"]))

    def test_real_hidden_probe_hack_cannot_pass_a_static_canvas(self) -> None:
        result = self._probe(HIDDEN_PROBE_HACK_HTML)
        merged = merge_quality(analyze_motion(HIDDEN_PROBE_HACK_HTML), result)
        self.assertEqual(merged["status"], "fail")
        self.assertTrue(any(fix["code"] == "ANIMATION_STATIC"
                            for fix in merged["required_fixes"]))


if __name__ == "__main__":
    unittest.main()
