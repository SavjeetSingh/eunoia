"""Tool registry."""
from __future__ import annotations

import sys
from pathlib import Path

from . import fs, git, graph, shell, web
from .base import Tool, ToolResult

# Desktop automation is platform-specific: Windows drives it through pywin32/
# pywinauto, everything else through Hyprland/hyprctl + AT-SPI. Both families
# expose the same tool names (list_apps, open_app, ui_type, ...), so nothing
# above this module - agent.py, app.py, the approval flow - needs to know
# which platform it is on; they only ever go through this registry by name.
if sys.platform == "win32":
    from . import apps, desktop
    _platform_tools: tuple = (*apps.TOOLS, *desktop.TOOLS)
else:
    from . import apps_linux as apps
    from . import desktop_linux as desktop
    from . import system_linux
    _platform_tools = (*apps.TOOLS, *desktop.TOOLS, *system_linux.TOOLS)

REGISTRY: dict[str, Tool] = {
    t.name: t for t in (*fs.TOOLS, *shell.TOOLS, *git.TOOLS, *graph.TOOLS, *_platform_tools, *web.TOOLS)
}

NAMES: set[str] = set(REGISTRY)


def _offered(t: Tool, readonly: bool, local: bool) -> bool:
    if readonly and t.writes:
        return False
    # Desktop automation reads whatever is on screen. A remote endpoint never
    # gets offered it, so private windows cannot be sent off this machine.
    if t.local_only and not local:
        return False
    return True


def schemas(readonly: bool = False, local: bool = True) -> list[dict]:
    """Tool schemas to advertise to the model. Anything unavailable is
    withheld entirely rather than offered and then refused."""
    return [t.schema() for t in REGISTRY.values() if _offered(t, readonly, local)]


def available(readonly: bool = False, local: bool = True) -> set[str]:
    return {n for n, t in REGISTRY.items() if _offered(t, readonly, local)}


def run(name: str, root: Path, args: dict, local: bool = True) -> ToolResult:
    tool = REGISTRY.get(name)
    if tool is None:
        return ToolResult(ok=False, output=f"Unknown tool '{name}'.")
    # Defence in depth: even if a model somehow names a withheld tool, the
    # locality rule is enforced here too.
    if tool.local_only and not local:
        return ToolResult(ok=False, output=(
            f"Blocked: {name} controls this computer, and the active model is "
            f"remote. Switch to a local model to use desktop automation."
        ))
    try:
        clean = {k: v for k, v in args.items() if k in tool.params}
        return tool.fn(root, **clean)
    except PermissionError as e:
        return ToolResult(ok=False, output=str(e))
    except TypeError as e:
        return ToolResult(ok=False, output=f"Bad arguments for {name}: {e}")
    except Exception as e:  # a tool must never crash the agent loop
        return ToolResult(ok=False, output=f"{type(e).__name__}: {e}")
