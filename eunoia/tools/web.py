"""Web search, page reading, and YouTube.

Search runs through DuckDuckGo by default, which needs no API key. If a key
for Tavily or Brave is present it is used instead - both return cleaner,
agent-oriented results.

Nothing here writes anything, so these tools stay available in read-only mode.
Opening a video in the browser is the one exception and is marked as such.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .base import Tool, ToolResult

MAX_RESULTS = 8
PAGE_CHARS = 14_000          # a page has to fit in the model's context too
SNIPPET = 240


# --------------------------------------------------------------------- search
def _tavily(query: str, count: int) -> list[dict] | None:
    key = os.environ.get("TAVILY_API_KEY")
    if not key:
        return None
    import httpx
    r = httpx.post("https://api.tavily.com/search", timeout=30, json={
        "api_key": key, "query": query, "max_results": count,
        "search_depth": "basic",
    })
    r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "body": x.get("content", "")} for x in r.json().get("results", [])]


def _brave(query: str, count: int) -> list[dict] | None:
    key = os.environ.get("BRAVE_API_KEY")
    if not key:
        return None
    import httpx
    r = httpx.get("https://api.search.brave.com/res/v1/web/search",
                  params={"q": query, "count": count}, timeout=30,
                  headers={"X-Subscription-Token": key,
                           "Accept": "application/json"})
    r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "body": x.get("description", "")}
            for x in r.json().get("web", {}).get("results", [])]


def _duckduckgo(query: str, count: int) -> list[dict]:
    from ddgs import DDGS
    out = []
    for x in DDGS().text(query, max_results=count):
        out.append({"title": x.get("title", ""), "url": x.get("href", ""),
                    "body": x.get("body", "")})
    return out


def web_search(root: Path, query: str, count: int = 6) -> ToolResult:
    count = max(1, min(int(count or 6), MAX_RESULTS))
    engine = "duckduckgo"
    try:
        results = _tavily(query, count)
        if results is not None:
            engine = "tavily"
        else:
            results = _brave(query, count)
            if results is not None:
                engine = "brave"
            else:
                results = _duckduckgo(query, count)
    except Exception as e:
        return ToolResult(ok=False, output=f"Search failed: {type(e).__name__}: {e}")

    if not results:
        return ToolResult(ok=True, output=f"No results for {query!r}.")

    lines = [f"{len(results)} result(s) for {query!r}  (via {engine})", ""]
    for i, r in enumerate(results, 1):
        body = " ".join((r.get("body") or "").split())[:SNIPPET]
        lines.append(f"{i}. {r.get('title', '')[:100]}")
        lines.append(f"   {r.get('url', '')}")
        if body:
            lines.append(f"   {body}")
        lines.append("")
    lines.append("Use read_page on a URL to read one of these properly.")
    return ToolResult(ok=True, output="\n".join(lines),
                      meta={"count": len(results), "engine": engine})


# ------------------------------------------------------------------ page read
def read_page(root: Path, url: str, max_chars: int = PAGE_CHARS) -> ToolResult:
    if not url.lower().startswith(("http://", "https://")):
        return ToolResult(ok=False, output="url must start with http:// or https://")
    try:
        import trafilatura
        html = trafilatura.fetch_url(url)
        if not html:
            return ToolResult(ok=False, output=f"Could not fetch {url}")
        text = trafilatura.extract(
            html, include_comments=False, include_tables=True,
        ) or ""
        meta = trafilatura.extract_metadata(html)
        title = getattr(meta, "title", "") or ""
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not read {url}: {type(e).__name__}: {e}")

    text = text.strip()
    if not text:
        return ToolResult(ok=False, output=(
            f"{url} returned no readable article text. It may be a login wall, "
            f"a script-rendered page, or a file rather than an article."
        ))

    cap = max(1000, min(int(max_chars or PAGE_CHARS), 40_000))
    clipped = len(text) > cap
    body = text[:cap] + (
        f"\n\n[truncated: the page has {len(text)} characters. Ask for a larger "
        f"max_chars if you need the rest.]" if clipped else "")
    head = f"{title}\n{url}\n" if title else f"{url}\n"
    return ToolResult(ok=True, output=head + "\n" + body,
                      meta={"chars": len(text), "truncated": clipped})


# -------------------------------------------------------------------- youtube
def youtube_search(root: Path, query: str, count: int = 5) -> ToolResult:
    count = max(1, min(int(count or 5), 10))
    try:
        from yt_dlp import YoutubeDL
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True,
                "skip_download": True, "default_search": "ytsearch"}
        with YoutubeDL(opts) as ydl:
            data = ydl.extract_info(f"ytsearch{count}:{query}", download=False)
    except Exception as e:
        return ToolResult(ok=False, output=f"YouTube search failed: {e}")

    entries = (data or {}).get("entries") or []
    if not entries:
        return ToolResult(ok=True, output=f"No videos found for {query!r}.")

    lines = [f"{len(entries)} video(s) for {query!r}", ""]
    for i, e in enumerate(entries, 1):
        secs = e.get("duration") or 0
        length = f"{int(secs) // 60}:{int(secs) % 60:02d}" if secs else "?"
        lines.append(f"{i}. {(e.get('title') or '')[:80]}")
        lines.append(f"   {e.get('uploader') or '?'}  ·  {length}  ·  "
                     f"{e.get('view_count') or '?'} views")
        lines.append(f"   https://www.youtube.com/watch?v={e.get('id')}")
        lines.append("")
    lines.append("Use youtube_play with a URL or search text to open one.")
    return ToolResult(ok=True, output="\n".join(lines), meta={"count": len(entries)})


def youtube_play(root: Path, query: str) -> ToolResult:
    """Open a video in the default browser. Accepts a URL or search text."""
    target = query.strip()
    if not target:
        return ToolResult(ok=False, output="Give a URL or something to search for.")

    if not target.lower().startswith(("http://", "https://")):
        try:
            from yt_dlp import YoutubeDL
            with YoutubeDL({"quiet": True, "no_warnings": True,
                            "extract_flat": True, "skip_download": True}) as ydl:
                data = ydl.extract_info(f"ytsearch1:{target}", download=False)
            entries = (data or {}).get("entries") or []
            if not entries:
                return ToolResult(ok=False, output=f"Nothing found for {target!r}.")
            vid = entries[0]
            target = f"https://www.youtube.com/watch?v={vid.get('id')}"
            label = vid.get("title") or target
        except Exception as e:
            return ToolResult(ok=False, output=f"YouTube lookup failed: {e}")
    else:
        label = target

    try:
        os.startfile(target)          # default browser
        return ToolResult(ok=True, output=f"Playing: {label}\n{target}")
    except Exception:
        browser = shutil.which("msedge") or shutil.which("chrome")
        if not browser:
            return ToolResult(ok=False, output=f"Could not open {target}")
        subprocess.Popen([browser, target])
        return ToolResult(ok=True, output=f"Playing: {label}\n{target}")


def _plan_play(root: Path, query: str) -> str:
    return f"Would open in your browser: {query}"


TOOLS = [
    Tool(
        name="web_search", fn=web_search, writes=False,
        description=(
            "Search the web and return titles, URLs and snippets. Use it for "
            "anything current, anything outside your training, or any claim you "
            "want a source for. Follow up with read_page to read a result."
        ),
        params={
            "query": ("string", "What to search for.", True),
            "count": ("integer", "How many results, 1-8. Default 6.", False),
        },
    ),
    Tool(
        name="read_page", fn=read_page, writes=False,
        description=(
            "Fetch a web page and return its article text with the navigation, "
            "ads and markup stripped. This is how you actually read a search "
            "result rather than relying on its snippet."
        ),
        params={
            "url": ("string", "Full http(s) URL.", True),
            "max_chars": ("integer", "Cap on returned text. Default 14000.", False),
        },
    ),
    Tool(
        name="youtube_search", fn=youtube_search, writes=False,
        description="Search YouTube and return titles, channels, durations and links.",
        params={
            "query": ("string", "What to search for.", True),
            "count": ("integer", "How many videos, 1-10. Default 5.", False),
        },
    ),
    Tool(
        name="youtube_play", fn=youtube_play, writes=True,
        description=(
            "Open a YouTube video in the browser. Accepts a URL, or search text "
            "in which case the top hit is opened."
        ),
        params={"query": ("string", "A YouTube URL, or what to search for.", True)},
        plan=_plan_play,
    ),
]
