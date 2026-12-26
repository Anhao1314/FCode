"""Offline regression for the regional Bing loop observed on the Mac."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from flowagent.core.contracts import AgentError
from flowagent.tools.mcp.bridge import McpBridge

REGIONAL = {"engine": "bing", "code": "engine_error",
            "message": "Bing exceeded the regional redirect limit (1)"}


class SearchTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", FCODE_BING_RSS_FALLBACK="")
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "mcp.json"
        self.client = Mock()
        self.setup_bridge()

    def setup_bridge(self, **options):
        spec = {"command": "mock", "readonlyTools": ["search"], **options}
        self.config.write_text(json.dumps({"servers": {"websearch": spec}}))
        self.bridge = McpBridge(self.config)
        self.bridge._clients["websearch"] = self.client

    def query(self, failures, rows=None, **kwargs):
        data = {"query": "Python pathlib", "engines": ["bing"],
                "results": rows or [], "totalResults": len(rows or []),
                "partialFailures": failures}
        self.client.call_tool.return_value = {
            "content": [{"type": "text", "text": json.dumps(data)}]}
        return self.bridge.call("websearch", "search", {"query": data["query"], **kwargs})

    def test_regional_redirect_is_not_a_successful_empty_search(self):
        with self.assertRaises(AgentError) as ctx:
            self.query([REGIONAL])
        self.assertEqual(ctx.exception.code, "MCP_SEARCH_FAILED")
        self.assertIn("regional redirect", ctx.exception.message)
        self.client.call_tool.assert_called_once()

    def test_empty_and_partial_are_distinct(self):
        self.assertEqual(json.loads(self.query([])["text"])["results"], [])
        rows = [{"url": "https://example.org"}]
        partial = json.loads(self.query([REGIONAL], rows)["text"])
        self.assertEqual(partial["results"], rows)
        self.assertEqual(partial["partialFailures"], [REGIONAL])

    @patch("flowagent.tools.mcp.websearch._SearchPage.fetch_raw")
    def test_opt_in_fallback_preserves_primary_error_and_original_query(self, fetch):
        self.setup_bridge(regionalSearchFallback="duckduckgo-html")
        fetch.return_value = (200, {}, b"""
           <a class="result__a" href="javascript:alert(1)">ignored</a>
           <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.python.org%2F">
           Python <b>docs</b></a>
           <a class="result__a" href="https://example.org/">second</a>""", "")
        result = json.loads(self.query([REGIONAL], limit=1)["text"])
        self.assertEqual(result["partialFailures"], [REGIONAL])
        self.assertEqual(result["results"], [{"title": "Python docs", "url": "https://docs.python.org/",
                                              "engine": "duckduckgo"}])
        fetch.assert_called_once_with("https://html.duckduckgo.com/html/?q=Python+pathlib")

    @patch("flowagent.tools.mcp.websearch._SearchPage.fetch_raw")
    def test_never_fan_out_engine_selection_unknown_outcomes_or_empty_searches(self, fetch):
        self.setup_bridge(regionalSearchFallback="duckduckgo-html")
        with self.assertRaises(AgentError):
            self.query([REGIONAL], engines=["bing"])
        with self.assertRaises(AgentError):
            self.query([{**REGIONAL, "message": "timeout"}])
        self.query([])
        self.client.call_tool.side_effect = AgentError("TIMEOUT", "timeout", details={"outcome": "unknown"})
        with self.assertRaises(AgentError) as caught:
            self.query([REGIONAL])
        self.assertEqual(caught.exception.details["outcome"], "unknown")
        fetch.assert_not_called()

    @patch("flowagent.tools.mcp.websearch._SearchPage.fetch_raw")
    def test_unrecognized_fallback_page_is_failure(self, fetch):
        self.setup_bridge(regionalSearchFallback="duckduckgo-html")
        fetch.return_value = (200, {}, b"<p>Verify you are human</p>", "")
        with self.assertRaises(AgentError) as caught:
            self.query([REGIONAL])
        self.assertEqual(caught.exception.code, "MCP_SEARCH_FAILED")

    def test_redirect_origin_is_pinned_and_private_addresses_blocked(self):
        from flowagent.tools.mcp.websearch import _SearchPage
        transport = Mock(return_value=(302, {"Location": "https://other.example/"}, b""))
        url = "https://html.duckduckgo.com/html/?q=test"
        for address in ("127.0.0.1", "1.1.1.1"):
            with self.assertRaises(AgentError):
                _SearchPage(resolver=lambda *_: [address], transport=transport).fetch_raw(url)
        transport.assert_called_once()

    def test_host_cannot_mistype_destination(self):
        with self.assertRaises(AgentError):
            self.setup_bridge(regionalSearchFallback="https://example.org")

    @patch("flowagent.tools.mcp.websearch.http.client.HTTPSConnection")
    def test_same_provider_rss_is_bounded(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (b"<rss><channel><item><link>https://docs.python.org/</link>"
                                      b"<title>Python</title></item></channel></rss>")
        with patch.dict("os.environ", FCODE_BING_RSS_FALLBACK="1"):
            data = json.loads(self.query([REGIONAL])["text"])
        connect.assert_called_once_with("www.bing.com", timeout=6)
        connect.return_value.request.assert_called_once_with("GET", "/search?q=Python+pathlib&format=rss")
        self.assertEqual(data["results"][0]["engine"], "bing-rss")
        self.assertEqual(data["partialFailures"], [REGIONAL])
        response.read.assert_called_once_with(524289)
        connect.return_value.close.assert_called_once()

    @patch("flowagent.tools.mcp.websearch.http.client.HTTPSConnection")
    def test_rss_rejects_redirects_malformed_empty_and_oversize(self, connect):
        self.setup_bridge(regionalSearchFallback="bing-rss")
        response = connect.return_value.getresponse.return_value
        for status, body in ((301, b""), (200, b"<rss/>"), (200, b"<bad"),
                             (200, b"<!DOCTYPE rss><rss/>"), (200, b"x" * 524289)):
            response.status = status
            response.read.return_value = body
            with self.assertRaises(AgentError):
                self.query([REGIONAL])
        self.assertEqual(connect.return_value.request.call_count, 5)
