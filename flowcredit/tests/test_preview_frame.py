"""The preview-pane route: live workspace pages, served inside a sandbox.

The preview pane renders a delivered web page for real (scripts run), so the
route carries the security boundary: a CSP ``sandbox`` without
``allow-same-origin`` (opaque origin — no console API, no storage, no parent
frame, in the panel or in a new tab), a workspace jail for the path, a type
whitelist, and no-store/no-sniff headers. Media reuses the existing routes.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import time
import unittest
import urllib.error
import urllib.request

from tests.server_harness import ConsoleServer

SANDBOX = "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads"


class PreviewFrameRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls._tmp.name)
        runs_dir = cls.root / "runs"
        run_dir = runs_dir / "run-frame-test"
        workspace = run_dir / "workspace"
        workspace.mkdir(parents=True)
        cls.pages = {
            "index.html": ("<!doctype html><canvas id=\"scene\"></canvas><script>1+1</script>",
                           "text/html; charset=utf-8"),
            "app.js": ("console.log('preview')", "text/javascript; charset=utf-8"),
            "style.css": ("body{color:red}", "text/css; charset=utf-8"),
            "data.json": ("{\"ok\": true}", "application/json; charset=utf-8"),
            "shot.png": ("\x89PNG\r\n\x1a\nfake", "image/png"),
            "clip.mp4": ("\x00\x00\x00\x18ftypmp42", "video/mp4"),
            "notes.txt": ("plain", "text/plain; charset=utf-8"),
            "tool.py": ("print('not a preview type')", None),
        }
        for name, (body, _) in cls.pages.items():
            (workspace / name).write_text(body, encoding="utf-8")
        (run_dir / "meta.json").write_text(json.dumps({
            "id": "run-frame-test", "template": "general-research",
            "objective": "preview frame", "created": "2026-12-20T09:00:00+00:00",
            "status": "succeeded",
        }), encoding="utf-8")
        cls.server = ConsoleServer(runs_dir=runs_dir, config_dir=cls.root / "config", timeout=30)
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)
        cls.addClassCleanup(cls._tmp.cleanup)

    def _get(self, path: str):
        req = urllib.request.Request(self.server.url(path))
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def _frame(self, name: str):
        return self._get(f"/api/runs/run-frame-test/preview-frame?path={name}")

    def test_html_is_served_inside_an_opaque_origin_sandbox(self) -> None:
        status, headers, body = self._frame("index.html")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        # Exactly one CSP: the console's own page CSP would combine with the
        # sandbox policy (intersection) and block inline scripts in previews.
        policies = headers.get_all("Content-Security-Policy") or []
        self.assertEqual(policies, [SANDBOX])
        self.assertNotIn("allow-same-origin", policies[0])
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        # The console's framing ban and origin isolation would block the pane.
        self.assertIsNone(headers.get("X-Frame-Options"))
        self.assertIsNone(headers.get("Cross-Origin-Opener-Policy"))
        self.assertEqual(body.decode("utf-8"), self.pages["index.html"][0])

    def test_web_assets_get_their_types_and_the_same_sandbox(self) -> None:
        for name in ("app.js", "style.css", "data.json", "shot.png", "clip.mp4", "notes.txt"):
            with self.subTest(asset=name):
                status, headers, body = self._frame(name)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Content-Type"), self.pages[name][1])
                self.assertEqual(headers.get("Content-Security-Policy"), SANDBOX)
                self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
                self.assertEqual(body.decode("utf-8"), self.pages[name][0])

    def test_non_preview_types_traversal_and_unknown_files_are_refused(self) -> None:
        status, _, _ = self._frame("tool.py")
        self.assertEqual(status, 404)
        status, _, _ = self._frame("../meta.json")
        self.assertEqual(status, 404)
        status, _, _ = self._frame("missing.html")
        self.assertEqual(status, 404)
        status, _, _ = self._get("/api/runs/run-frame-test/preview-frame")
        self.assertEqual(status, 400)

    def test_the_console_api_itself_never_grants_cross_origin_reads(self) -> None:
        # The preview's opaque origin may fetch its own files (CORS *), but the
        # API answers without CORS headers, so the preview cannot read it.
        status, headers, _ = self._get("/api/runs")
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_relocated_workspace_cannot_be_reached_by_another_run(self) -> None:
        status, _, _ = self._get(
            "/api/runs/run-does-not-exist/preview-frame?path=index.html")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
