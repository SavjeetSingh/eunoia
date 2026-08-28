"""The project's code graph, so the agent stops re-reading the same files.

The briefing in workspace.py says what exists. This says what calls what, and
it does it without opening a single file. Extraction is tree-sitter AST work
via graphify - no LLM, no API key, no network - which is the only reason it
belongs in a tool that otherwise never leaves localhost.

The graph lives in graphify-out/ and survives across sessions. Rebuilding it
is incremental and silent when nothing moved, so it is cheap to refresh on
every start.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

OUT_DIR = "graphify-out"

REFRESH_TIMEOUT = 300
QUERY_TIMEOUT = 90
MAX_OUT = 20_000

HUBS = 8          # architectural hubs quoted in the briefing
COMMUNITIES = 10  # named clusters quoted in the briefing


def graph_path(root: Path) -> Path:
    return root / OUT_DIR / "graph.json"


def built(root: Path) -> bool:
    """Is there a graph on disk to query?"""
    return graph_path(root).is_file()


def installed() -> bool:
    return importlib.util.find_spec("graphify") is not None


def run(root: Path, *args: str, timeout: int = QUERY_TIMEOUT) -> tuple[int, str]:
    """Invoke the graphify CLI in `root`. Returns (exit code, output).

    Called through the running interpreter rather than a bare `graphify`, so
    it resolves inside whichever venv Eunoia itself was launched from.
    """
    if not installed():
        return 127, "graphify is not installed. Run: pip install graphifyy"
    try:
        p = subprocess.run(
            [sys.executable, "-m", "graphify", *args],
            cwd=root, capture_output=True, text=True,
            timeout=timeout, encoding="utf-8", errors="replace",
        )
    except OSError as e:
        return 127, f"could not run graphify: {e}"
    except subprocess.TimeoutExpired:
        return 124, f"graphify timed out after {timeout}s."
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    return p.returncode, out[:MAX_OUT]


def refresh(root: Path) -> tuple[bool, str]:
    """Re-extract changed code files. No LLM involved; a no-op when the
    topology is unchanged. Safe to call on every session start."""
    code, out = run(root, "update", ".", timeout=REFRESH_TIMEOUT)
    return code == 0, out


def _load(root: Path) -> dict | None:
    try:
        with graph_path(root).open(encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def digest(root: Path) -> str:
    """A few lines of architecture for the briefing: how big the graph is,
    which clusters exist, and which nodes everything hangs off.

    Read straight from graph.json rather than shelling out, so building the
    briefing stays instant.
    """
    data = _load(root)
    if not data:
        return ""

    nodes = data.get("nodes") or []
    links = data.get("links") or []
    if not nodes:
        return ""

    label = {n.get("id"): (n.get("label") or n.get("id")) for n in nodes}
    where = {n.get("id"): n.get("source_file") or "" for n in nodes}

    degree: Counter[str] = Counter()
    for e in links:
        for end in (e.get("source"), e.get("target")):
            if end in label:
                degree[end] += 1

    clusters: dict[str, int] = {}
    for n in nodes:
        name = n.get("community_name")
        if name:
            clusters[name] = clusters.get(name, 0) + 1

    lines = [
        f"{len(nodes)} symbols · {len(links)} relationships"
        + (f" · {len(clusters)} clusters" if clusters else "")
    ]

    if clusters:
        top = sorted(clusters.items(), key=lambda kv: -kv[1])[:COMMUNITIES]
        lines.append("clusters: " + ", ".join(f"{n} ({c})" for n, c in top))

    if hubs := degree.most_common(HUBS):
        lines.append("most connected: " + ", ".join(
            f"{label[i]}" + (f" [{where[i]}]" if where.get(i) else "")
            for i, _d in hubs
        ))

    return "\n".join(lines)


def symbol_names(root: Path) -> list[str]:
    """Every symbol label in the graph, longest first.

    Used to repair dictated speech: "tool card" only becomes "ToolCard" if we
    know ToolCard is a real symbol in this project.
    """
    data = _load(root)
    if not data:
        return []
    names = set()
    for n in data.get("nodes", []):
        if not isinstance(n, dict):
            continue
        label = str(n.get("label") or "").strip()
        # Node labels can carry a docstring summary rather than a name; only
        # real identifiers are useful for matching dictated speech.
        if label.isidentifier() and 3 < len(label) <= 40:
            names.add(label)
    return sorted(names, key=len, reverse=True)
