"""The preview route: live workspace pages, served inside a sandbox.

The preview pane renders a delivered web page for real (scripts run), so the
route carries the security boundary: a CSP ``sandbox`` without
``allow-same-origin`` (opaque origin — no console API, no storage, no parent
frame, in the panel or in a new tab), a workspace jail for the path, a type
whitelist, and no-store/no-sniff headers.

The workspace path stays in the URL (``/api/runs/<id>/preview/<path>``), so a
multi-file page resolves its relative stylesheets, scripts and images under the
same sandboxed, jailed route. Directory URLs canonicalise to a trailing slash
and map to ``index.html``; the older ``preview-frame?path=`` query URL redirects
to the canonical path so old links load multi-file pages too.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

from tests.server_harness import ConsoleServer

SANDBOX = "sandbox allow-scripts allow-forms allow-modals allow-popups allow-downloads"
RUN = "run-frame-test"
PREFIX = f"/api/runs/{RUN}/preview"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _encode(relative: str) -> str:
    return "/".join(urllib.parse.quote(part, safe="") for part in relative.split("/"))


class PreviewFrameRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = pathlib.Path(cls._tmp.name)
        runs_dir = cls.root / "runs"
        run_dir = runs_dir / RUN
        workspace = run_dir / "workspace"
        cls.pages = {
            "index.html": ("<!doctype html><link href=\"style.css\"><canvas id=\"scene\"></canvas><script src=\"app.js\"></script>",
                           "text/html; charset=utf-8"),
            "app.js": ("console.log('preview')", "text/javascript; charset=utf-8"),
            "style.css": ("body{color:red}", "text/css; charset=utf-8"),
            "data.json": ("{\"ok\": true}", "application/json; charset=utf-8"),
            "shot.png": ("\x89PNG\r\n\x1a\nfake", "image/png"),
            "clip.mp4": ("\x00\x00\x00\x18ftypmp42", "video/mp4"),
            "notes.txt": ("plain", "text/plain; charset=utf-8"),
            "tool.py": ("print('not a preview type')", None),
            "pages/about.html": ("<!doctype html><link href=\"../style.css\">",
                                 "text/html; charset=utf-8"),
            "pages/页面 一.html": ("<!doctype html><p>页面</p>", "text/html; charset=utf-8"),
            "pages/with space.html": ("<!doctype html><p>space</p>", "text/html; charset=utf-8"),
            "assets/logo.png": ("\x89PNG\r\n\x1a\nlogo", "image/png"),
            "assets/图标 1.png": ("\x89PNG\r\n\x1a\nicon", "image/png"),
            "my assets/photo 1.png": ("\x89PNG\r\n\x1a\nphoto", "image/png"),
            "my pages/index.html": ("<!doctype html><p>my pages</p>", "text/html; charset=utf-8"),
            "dir/index.html": ("<!doctype html><link href=\"local.css\">", "text/html; charset=utf-8"),
            "dir/local.css": ("p{color:blue}", "text/css; charset=utf-8"),
        }
        for name, (body, _) in cls.pages.items():
            target = workspace / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        (workspace / "assets" / "logo-link.png").symlink_to("logo.png")
        (workspace / "assets" / "escape.png").symlink_to("../../meta.json")
        (run_dir / "meta.json").write_text(json.dumps({
            "id": RUN, "template": "general-research",
            "objective": "preview frame", "created": "2026-12-20T09:00:00+00:00",
            "status": "succeeded",
        }), encoding="utf-8")
        cls.server = ConsoleServer(runs_dir=runs_dir, config_dir=cls.root / "config", timeout=30)
        cls.server.start()
        cls.addClassCleanup(cls.server.stop)
        cls.addClassCleanup(cls._tmp.cleanup)

    def _get(self, path: str):
        req = urllib.request.Request(self.server.url(path))
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(req, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()

    def _preview(self, relative: str):
        return self._get(f"{PREFIX}/{_encode(relative)}")

    def _legacy(self, relative: str):
        return self._get(f"/api/runs/{RUN}/preview-frame?path={urllib.parse.quote(relative, safe='')}")

    def _assert_preview_headers(self, headers) -> None:
        policies = headers.get_all("Content-Security-Policy") or []
        self.assertEqual(policies, [SANDBOX])
        self.assertNotIn("allow-same-origin", policies[0])
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "*")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertIsNone(headers.get("X-Frame-Options"))
        self.assertIsNone(headers.get("Cross-Origin-Opener-Policy"))

    def test_html_is_served_inside_an_opaque_origin_sandbox(self) -> None:
        status, headers, body = self._preview("index.html")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/html; charset=utf-8")
        self._assert_preview_headers(headers)
        self.assertEqual(body.decode("utf-8"), self.pages["index.html"][0])

    def test_web_assets_get_their_types_and_the_same_sandbox(self) -> None:
        for name in ("app.js", "style.css", "data.json", "shot.png", "clip.mp4", "notes.txt"):
            with self.subTest(asset=name):
                status, headers, body = self._preview(name)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Content-Type"), self.pages[name][1])
                self._assert_preview_headers(headers)
                self.assertEqual(body.decode("utf-8"), self.pages[name][0])

    def test_nested_and_encoded_paths_keep_the_same_sandbox(self) -> None:
        for name in ("pages/about.html", "assets/logo.png", "pages/页面 一.html",
                     "pages/with space.html", "my assets/photo 1.png", "assets/图标 1.png"):
            with self.subTest(path=name):
                status, headers, body = self._preview(name)
                self.assertEqual(status, 200)
                self.assertEqual(headers.get("Content-Type"), self.pages[name][1])
                self._assert_preview_headers(headers)
                self.assertEqual(body.decode("utf-8"), self.pages[name][0])

    def test_directory_urls_map_to_index_html_and_canonicalise(self) -> None:
        status, headers, body = self._get(f"{PREFIX}/")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8"), self.pages["index.html"][0])
        self._assert_preview_headers(headers)
        status, headers, body = self._get(f"{PREFIX}/dir/")
        self.assertEqual(status, 200)
        self.assertEqual(body.decode("utf-8"), self.pages["dir/index.html"][0])
        self._assert_preview_headers(headers)

        for requested, expected in (
            (PREFIX, f"{PREFIX}/"),
            (f"{PREFIX}/dir", f"{PREFIX}/dir/"),
            (f"{PREFIX}/dir?cache=1", f"{PREFIX}/dir/?cache=1"),
            (f"{PREFIX}/dir%2F", f"{PREFIX}/dir/"),
            (f"{PREFIX}/dir//", f"{PREFIX}/dir/"),
            (f"{PREFIX}/my%20pages", f"{PREFIX}/my%20pages/"),
        ):
            with self.subTest(requested=requested):
                status, headers, _ = self._get(requested)
                self.assertEqual(status, 302)
                self.assertEqual(headers.get("Location"), expected)
                self._assert_preview_headers(headers)
        # A directory URL without an index is a 404, not a redirect loop.
        status, _, _ = self._get(f"{PREFIX}/pages/")
        self.assertEqual(status, 404)
        # A trailing slash on a file is not a directory.
        status, _, _ = self._get(f"{PREFIX}/index.html/")
        self.assertEqual(status, 404)

    def test_the_path_route_serves_a_multi_file_page_relative_assets(self) -> None:
        # The browser resolves style.css/app.js relative to /preview/index.html:
        # the same directory prefix keeps them on the jailed preview route.
        status, headers, body = self._preview("index.html")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn('href="style.css"', html)
        for sibling in ("style.css", "app.js"):
            status, headers, _ = self._preview(sibling)
            self.assertEqual(status, 200)
            self._assert_preview_headers(headers)
        # Nested page: ../style.css normalises to /preview/style.css.
        status, _, body = self._preview("pages/about.html")
        self.assertEqual(status, 200)
        self.assertIn('href="../style.css"', body.decode("utf-8"))

    def test_legacy_query_route_redirects_to_the_path_route(self) -> None:
        cases = {
            "index.html": f"{PREFIX}/index.html",
            "pages/about.html": f"{PREFIX}/pages/about.html",
            "pages/页面 一.html": f"{PREFIX}/pages/{urllib.parse.quote('页面 一')}.html",
            "dir/": f"{PREFIX}/dir/",
            "dir": f"{PREFIX}/dir/",
        }
        for relative, expected in cases.items():
            with self.subTest(relative=relative):
                status, headers, _ = self._legacy(relative)
                self.assertEqual(status, 302)
                self.assertEqual(headers.get("Location"), expected)
                self._assert_preview_headers(headers)
        status, _, _ = self._get(f"/api/runs/{RUN}/preview-frame")
        self.assertEqual(status, 400)
        status, _, _ = self._legacy("../meta.json")
        self.assertEqual(status, 404)
        status, _, _ = self._legacy("tool.py")
        self.assertEqual(status, 404)
        status, _, _ = self._get("/api/runs/run-does-not-exist/preview-frame?path=index.html")
        self.assertEqual(status, 404)

    def test_non_preview_types_traversal_and_unknown_files_are_refused(self) -> None:
        refused = (
            "tool.py", "missing.html", "../meta.json", "%2e%2e/meta.json",
            "%2e%2e%2fmeta.json", "pages/%2e%2e/%2e%2e/meta.json",
            "%2E%2E/meta.json", "..%5cmeta.json", "%2Fetc%2Fpasswd",
            "%2F%2Fetc%2Fpasswd", "assets/escape.png",
        )
        for relative in refused:
            with self.subTest(path=relative):
                status, _, _ = self._get(f"{PREFIX}/{relative}")
                self.assertEqual(status, 404)
        # A leading double slash after the action prefix never becomes absolute.
        status, _, _ = self._get(f"{PREFIX}//etc/passwd")
        self.assertEqual(status, 404)
        # An internal symlink stays inside the jail and is served.
        status, headers, _ = self._preview("assets/logo-link.png")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/png")

    def test_the_console_api_itself_never_grants_cross_origin_reads(self) -> None:
        # The preview's opaque origin may fetch its own files (CORS *), but the
        # API answers without CORS headers, so the preview cannot read it.
        status, headers, _ = self._get("/api/runs")
        self.assertEqual(status, 200)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_relocated_workspace_cannot_be_reached_by_another_run(self) -> None:
        status, _, _ = self._get(f"/api/runs/run-does-not-exist/preview/index.html")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
