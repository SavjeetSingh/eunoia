"""Tool registry."""
from __future__ import annotations

from pathlib import Path

from . import fs, git, graph, shell
from .base import Tool, ToolResult

REGISTRY: dict[str, Tool] = {
    t.name: t for t in (*fs.TOOLS, *shell.TOOLS, *git.TOOLS, *graph.TOOLS)
}

NAMES: set[str] = set(REGISTRY)


def schemas(readonly: bool = False) -> list[dict]:
    """Tool schemas to advertise to the model. In read-only mode the
    mutating tools are withheld entirely rather than offered and refused."""
    return [
        t.schema() for t in REGISTRY.values() if not (readonly and t.writes)
    ]


def available(readonly: bool = False) -> set[str]:
    return {n for n, t in REGISTRY.items() if not (readonly and t.writes)}


def run(name: str, root: Path, args: dict) -> ToolResult:
    tool = REGISTRY.get(name)
    if tool is None:
        return ToolResult(ok=False, output=f"Unknown tool '{name}'.")
    try:
        clean = {k: v for k, v in args.items() if k in tool.params}
        return tool.fn(root, **clean)
    except PermissionError as e:
        return ToolResult(ok=False, output=str(e))
    except TypeError as e:
        return ToolResult(ok=False, output=f"Bad arguments for {name}: {e}")
    except Exception as e:  # a tool must never crash the agent loop
        return ToolResult(ok=False, output=f"{type(e).__name__}: {e}")
