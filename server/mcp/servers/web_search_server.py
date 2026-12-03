"""Standalone stdio MCP server providing DuckDuckGo web search and SSRF-safe webpage fetching."""

import asyncio
import ipaddress
import json
import re
import socket
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from ddgs import DDGS
import httpx
from mcp.server.mcpserver import MCPServer


_WHITESPACE_RE = re.compile(r"\s+")
_VALID_TIMELIMITS = {"d", "w", "m", "y"}


async def _validate_public_http_url(url: str) -> str:
    """Validates that a URL uses http/https and resolves only to public IP addresses."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL must use http:// or https:// with a valid hostname.")

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if hostname in ("localhost", "0.0.0.0", "::1") or hostname.endswith(".localhost") or hostname.endswith(".local"):
        raise ValueError(f"Blocked local or private hostname '{hostname}'.")

    # Fast check if hostname is already an IP literal
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if (
            ip_literal.is_private
            or ip_literal.is_loopback
            or ip_literal.is_link_local
            or ip_literal.is_multicast
            or ip_literal.is_reserved
            or ip_literal.is_unspecified
        ):
            raise ValueError(f"Blocked non-public IP address '{hostname}'.")
        return raw

    try:
        addr_infos = await asyncio.to_thread(socket.getaddrinfo, hostname, None)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{hostname}': {exc}") from exc

    if not addr_infos:
        raise ValueError(f"Hostname '{hostname}' resolved to no addresses.")

    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = sockaddr[0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError(f"Blocked non-public resolved address for '{hostname}' ({ip_str}).")

    return raw


async def run_web_search(
    query: str,
    max_results: int = 5,
    region: str = "wt-wt",
    timelimit: Optional[str] = None,
) -> Dict[str, Any]:
    """Searches the public web via DuckDuckGo (`ddgs`) and returns normalized results."""
    clean_query = (query or "").strip()
    if not clean_query:
        return {"ok": False, "query": "", "count": 0, "results": [], "error": "Search query cannot be empty."}

    try:
        count = max(1, min(int(max_results), 10))
    except (TypeError, ValueError):
        count = 5

    clean_region = (region or "wt-wt").strip() or "wt-wt"
    clean_tl = timelimit.strip().lower() if isinstance(timelimit, str) and timelimit.strip() else None
    if clean_tl not in _VALID_TIMELIMITS:
        clean_tl = None

    def _exec_search() -> List[Dict[str, Any]]:
        ddgs = DDGS()
        return list(ddgs.text(clean_query, region=clean_region, timelimit=clean_tl, max_results=count) or [])

    try:
        raw_hits = await asyncio.to_thread(_exec_search)
        results: List[Dict[str, str]] = []
        for item in raw_hits:
            if not isinstance(item, dict):
                continue
            item_url = str(item.get("href") or item.get("url") or "").strip()
            if not (item_url.startswith("http://") or item_url.startswith("https://")):
                continue
            title = _WHITESPACE_RE.sub(" ", str(item.get("title") or "").strip()) or item_url
            snippet = _WHITESPACE_RE.sub(" ", str(item.get("body") or item.get("snippet") or "").strip())
            results.append({"title": title, "url": item_url, "snippet": snippet})
        return {"ok": True, "query": clean_query, "count": len(results), "results": results}
    except Exception as exc:
        return {"ok": False, "query": clean_query, "count": 0, "results": [], "error": str(exc)}


async def run_fetch_webpage(url: str, max_chars: int = 4000) -> Dict[str, Any]:
    """Safely fetches a public HTTP(S) webpage and extracts clean readable text."""
    try:
        limit = max(500, min(int(max_chars), 12000))
    except (TypeError, ValueError):
        limit = 4000

    try:
        validated_url = await _validate_public_http_url(url)
        async with httpx.AsyncClient(
            timeout=12.0,
            follow_redirects=True,
            headers={"User-Agent": "AODLF-WebSearch-MCP/1.0"},
        ) as client:
            resp = await client.get(validated_url)
            final_url = str(resp.url)
            await _validate_public_http_url(final_url)
            resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        title = ""
        if soup.title and soup.title.string:
            title = _WHITESPACE_RE.sub(" ", soup.title.string).strip()

        for tag in soup(["script", "style", "noscript", "nav", "footer", "header"]):
            tag.decompose()

        raw_text = soup.get_text(separator=" ", strip=True)
        clean_text = _WHITESPACE_RE.sub(" ", raw_text).strip()
        truncated = len(clean_text) > limit
        if truncated:
            clean_text = clean_text[:limit].rstrip() + "..."

        return {
            "ok": True,
            "url": final_url,
            "title": title or final_url,
            "content": clean_text,
            "truncated": truncated,
        }
    except Exception as exc:
        return {"ok": False, "url": (url or "").strip(), "error": str(exc)}


mcp_server = MCPServer(
    name="aodlf-web-search",
    instructions="Provides live web search (DuckDuckGo) and safe webpage reading tools.",
)


@mcp_server.tool()
async def web_search(
    query: str,
    max_results: int = 5,
    region: str = "wt-wt",
    timelimit: Optional[str] = None,
) -> str:
    """Search the public web for up-to-date information and return matching titles, URLs, and snippets."""
    payload = await run_web_search(query=query, max_results=max_results, region=region, timelimit=timelimit)
    return json.dumps(payload, ensure_ascii=False)


@mcp_server.tool()
async def fetch_webpage(url: str, max_chars: int = 4000) -> str:
    """Fetch a public HTTP/HTTPS webpage and extract clean readable text (blocks private/local addresses)."""
    payload = await run_fetch_webpage(url=url, max_chars=max_chars)
    return json.dumps(payload, ensure_ascii=False)


if __name__ == "__main__":
    mcp_server.run(transport="stdio")
