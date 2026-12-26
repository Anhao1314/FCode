"""Handle the websearch MCP server's structured engine failures.

No second query on timeouts, explicit engine selection or unknown responses.
The optional secondary sends only the original query to a fixed HTTPS endpoint.
"""
from __future__ import annotations

import http.client
import json
import os
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from ...core.contracts import AgentError
from ..general.fetch import UrlFetcher


class _SearchPage(UrlFetcher):
    def _validate(self, url):
        parts = super()._validate(url)
        if parts[:3] != ("https", "html.duckduckgo.com", 443):
            raise AgentError("FETCH_URL_DENIED", "Search redirect outside the configured origin")
        return parts


def _destination(href: str) -> str:
    try:
        url = urlsplit(href)
        if url.hostname in ("duckduckgo.com", "html.duckduckgo.com") and url.path == "/l/":
            href = parse_qs(url.query).get("uddg", [""])[0]
            url = urlsplit(href)
        if url.scheme in ("http", "https") and url.hostname and url.username is None:
            return href
    except ValueError:
        pass
    return ""


class _Links(HTMLParser):
    def __init__(self, limit: int):
        super().__init__()
        self.limit = limit
        self.links: dict[str, str] = {}
        self.href = ""
        self.title: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a" and len(self.links) < self.limit:
            fields = dict(attrs)
            if "result__a" in (fields.get("class") or "").split():
                self.href = _destination(fields.get("href") or "")
                self.title = []

    def handle_data(self, data):
        if self.href:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            title = " ".join("".join(self.title).split())
            if title and len(self.href) <= 2048:
                self.links.setdefault(self.href, title[:240])
            self.href = ""


def _secondary(query: str, limit: int) -> list[dict[str, str]]:
    url = "https://html.duckduckgo.com/html/?" + urlencode({"q": query})
    status, _, body, _ = _SearchPage(timeout=5, total_timeout=8, max_bytes=524288).fetch_raw(url)
    parser = _Links(limit)
    if status == 200:
        parser.feed(body.decode("utf-8", "replace"))
        parser.close()
    if not parser.links:
        raise AgentError("MCP_SEARCH_FAILED", "Bing regional redirect and no usable fallback links")
    return [{"url": url, "title": title, "engine": "duckduckgo"} for url, title in parser.links.items()]


def _bing_rss(query: str, limit: int) -> list[dict[str, str]]:
    # Only a fixed vendor API, never a user-supplied host or URL. Standard
    # certificate verification, no redirects, no cookies or credentials.
    conn = http.client.HTTPSConnection("www.bing.com", timeout=6)
    try:
        conn.request("GET", "/search?" + urlencode({"q": query, "format": "rss"}))
        response = conn.getresponse()
        if response.status != 200:
            raise AgentError("MCP_SEARCH_FAILED", f"Bing RSS returned HTTP {response.status}")
        data = response.read(524289)
    except (OSError, http.client.HTTPException) as exc:
        raise AgentError("MCP_SEARCH_FAILED", "Bing RSS unavailable. No further retry.",
                         details={"outcome": "unknown"}) from exc
    finally:
        conn.close()
    if len(data) > 524288 or b"<!DOCTYPE" in data.upper() or b"\0" in data:
        raise AgentError("MCP_SEARCH_FAILED", "Invalid Bing RSS document")
    try:
        root = ET.fromstring(data.decode("utf-8"))
    except (ET.ParseError, ValueError) as exc:
        raise AgentError("MCP_SEARCH_FAILED", "Unreadable Bing RSS document") from exc
    rows = []
    seen = set()
    for item in root.findall("./channel/item"):
        link = _destination(item.findtext("link") or "")
        title = (item.findtext("title") or "").strip()
        if not link or link in seen or not title or len(link) > 2048:
            continue
        seen.add(link)
        rows.append({"title": title[:240], "url": link, "engine": "bing-rss",
                     "snippet": (item.findtext("description") or "")[:350]})
        if len(rows) == limit:
            break
    if not rows:
        raise AgentError("MCP_SEARCH_FAILED", "Bing regional redirect and no usable RSS links")
    return rows


def check_search_result(text: str, args: dict, fallback: str) -> str:
    try:
        result = json.loads(text)
    except (ValueError, RecursionError):
        return text  # Other versions may return plain text.
    if not isinstance(result, dict) or not result.get("partialFailures") or result.get("results"):
        return text
    failures = result["partialFailures"]
    first = failures[0] if isinstance(failures, list) and isinstance(failures[0], dict) else {}
    regional = (first and len(failures) == 1 and first.get("engine") == "bing"
                and first.get("code") == "engine_error"
                and str(first.get("message", "")).startswith("Bing exceeded the regional redirect limit"))
    query = args.get("query")
    limit = args.get("limit", 10)
    if not fallback and os.environ.get("FCODE_BING_RSS_FALLBACK") == "1":
        fallback = "bing-rss"
    if (regional and fallback in ("duckduckgo-html", "bing-rss") and "engines" not in args
            and isinstance(query, str) and query.strip() and len(query) <= 1024
            and type(limit) is int and 1 <= limit <= 50):
        search = _bing_rss if fallback == "bing-rss" else _secondary
        rows = search(query, min(limit, 10))
        return json.dumps({"engines": ["bing", rows[0]["engine"]], "totalResults": len(rows),
                           "results": rows, "partialFailures": failures, "query": query},
                          ensure_ascii=False)
    cause = "Bing regional redirect limit" if regional else "search engine failure"
    raise AgentError("MCP_SEARCH_FAILED", f"{cause}. Search failed, not evidence of no matches.")
