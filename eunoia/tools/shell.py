"""Shell execution tool."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .base import Tool, ToolResult

MAX_OUT = 20_000

# Commands that are never worth letting a 7B model try, even in auto mode.
DENY = (
    "rm -rf /", "mkfs", "format c:", ":(){", "shutdown", "reboot",
    "del /f /s /q c:\\", "diskpart",
)


def _env_for(root: Path) -> dict[str, str] | None:
    """Put the project's virtualenv first on PATH.

    Without this, `python -m pytest` resolves to the system interpreter and
    reports the project's own dev tools as missing.
    """
    here = root.resolve()
    for d in (here, *here.parents):
        for name in (".venv", "venv", "env"):
            bin_dir = d / name / ("Scripts" if os.name == "nt" else "bin")
            if bin_dir.is_dir():
                env = os.environ.copy()
                env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
                env["VIRTUAL_ENV"] = str(bin_dir.parent)
                env.pop("PYTHONHOME", None)
                return env
    return None


def run_command(root: Path, command: str, timeout: int = 90) -> ToolResult:
    low = command.lower().replace("  ", " ").strip()
    for bad in DENY:
        if bad in low:
            return ToolResult(ok=False, output=f"Refused: '{bad}' is on the deny list.")
    try:
        proc = subprocess.run(
            command, shell=True, cwd=root, capture_output=True,
            text=True, timeout=timeout, encoding="utf-8", errors="replace",
            env=_env_for(root),
        )
    except subprocess.TimeoutExpired:
        return ToolResult(ok=False, output=f"Timed out after {timeout}s.")

    out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    out = out.strip() or "(no output)"
    if len(out) > MAX_OUT:
        out = out[:MAX_OUT] + "\n... (truncated)"
    return ToolResult(
        ok=proc.returncode == 0,
        output=f"exit {proc.returncode}\n{out}",
        meta={"exit_code": proc.returncode},
    )


TOOLS = [
    Tool(
        name="run_command", fn=run_command, writes=True,
        description=(
            "Run a shell command in the project directory and return its output. "
            "Use for tests, builds, linters, package managers, and any CLI tool."
        ),
        params={
            "command": ("string", "The exact shell command to run.", True),
            "timeout": ("integer", "Seconds before giving up. Default 90.", False),
        },
    ),
]
