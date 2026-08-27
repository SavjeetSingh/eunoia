"""Code-graph tools: ask about structure instead of reading files to find it.

Every one of these answers from graphify-out/graph.json, which is built from
the AST offline. They cite file:line, so the usual next move is one targeted
read_file rather than four exploratory ones.
"""
from __future__ import annotations

from pathlib import Path

from .. import graph
from .base import Tool, ToolResult

DEFAULT_BUDGET = 1500
MAX_BUDGET = 6000


def _ensure(root: Path) -> str | None:
    if not graph.installed():
        return "The code graph is unavailable: graphify is not installed (pip install graphifyy)."
    if not graph.built(root):
        return ("No code graph has been built for this project yet. "
                "Run `graphify update .` in the project directory, or use read_file/grep.")
    return None


def graph_query(root: Path, question: str, budget: int = DEFAULT_BUDGET) -> ToolResult:
    if err := _ensure(root):
        return ToolResult(ok=False, output=err)
    n = max(200, min(int(budget), MAX_BUDGET))
    code, out = graph.run(root, "query", question, "--budget", str(n))
    if code != 0:
        return ToolResult(ok=False, output=out or "graph query failed")
    return ToolResult(ok=True, output=out or "(nothing in the graph matched)")


def graph_explain(root: Path, node: str) -> ToolResult:
    if err := _ensure(root):
        return ToolResult(ok=False, output=err)
    code, out = graph.run(root, "explain", node)
    if code != 0:
        return ToolResult(ok=False, output=out or "graph explain failed")
    return ToolResult(ok=True, output=out or f"'{node}' is not in the graph")


def graph_affected(root: Path, node: str, depth: int = 2) -> ToolResult:
    if err := _ensure(root):
        return ToolResult(ok=False, output=err)
    d = max(1, min(int(depth), 5))
    code, out = graph.run(root, "affected", node, "--depth", str(d))
    if code != 0:
        return ToolResult(ok=False, output=out or "graph affected failed")
    return ToolResult(ok=True, output=out or f"nothing appears to depend on '{node}'")


def graph_route(root: Path, start: str, end: str) -> ToolResult:
    if err := _ensure(root):
        return ToolResult(ok=False, output=err)
    code, out = graph.run(root, "path", start, end)
    if code == 0 and "No directed path" not in out:
        return ToolResult(ok=True, output=out or "(empty result)")
    # Direction is rarely what was being asked. Two symbols joined through a
    # shared import still answers "how are these related", so rather than
    # returning a dead end and inviting a round of file reads, ask again
    # ignoring edge direction.
    code, alt = graph.run(root, "path", start, end, "--undirected")
    if code != 0:
        return ToolResult(ok=False, output=alt or out or "graph path failed")
    return ToolResult(ok=True, output=alt or f"no path found between '{start}' and '{end}'")


TOOLS = [
    Tool(
        name="graph_query", fn=graph_query, writes=False,
        description=(
            "Ask the project's code graph a structural question in plain English "
            "and get back the relevant symbols and how they connect, each with a "
            "file:line. Try this before reading files to find your way around - "
            "it costs a fraction of the context and tells you which file is "
            "actually worth opening."
        ),
        params={
            "question": ("string", "The question, e.g. 'how does the agent call tools'.", True),
            "budget": ("integer", f"Max tokens of graph to return. Default {DEFAULT_BUDGET}.", False),
        },
    ),
    Tool(
        name="graph_explain", fn=graph_explain, writes=False,
        description=(
            "Show what one symbol (a class, function or module) connects to and "
            "where it lives. Use it when you know the name but not the context."
        ),
        params={"node": ("string", "The symbol name, e.g. 'Agent' or 'load()'.", True)},
    ),
    Tool(
        name="graph_affected", fn=graph_affected, writes=False,
        description=(
            "List what depends on a symbol, by walking the graph in reverse. Use "
            "this before changing or deleting something to see what it breaks."
        ),
        params={
            "node": ("string", "The symbol about to change.", True),
            "depth": ("integer", "How many hops back to walk. Default 2.", False),
        },
    ),
    Tool(
        name="graph_route", fn=graph_route, writes=False,
        description=(
            "Trace the shortest chain of calls or references between two symbols, "
            "to answer 'how does X end up reaching Y'."
        ),
        params={
            "start": ("string", "Symbol to start from.", True),
            "end": ("string", "Symbol to reach.", True),
        },
    ),
]
