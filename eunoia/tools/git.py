"""Git tools. Read operations are free; committing goes through approval."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .base import Tool, ToolResult

MAX_OUT = 30_000


def _git(root: Path, *args: str, timeout: int = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True,
            timeout=timeout, encoding="utf-8", errors="replace",
        )
    except FileNotFoundError:
        return 127, "git is not installed or not on PATH."
    except subprocess.TimeoutExpired:
        return 124, "git timed out."
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    return p.returncode, out[:MAX_OUT]


def _ensure_repo(root: Path) -> str | None:
    code, _ = _git(root, "rev-parse", "--is-inside-work-tree")
    return None if code == 0 else "This directory is not a git repository."


def git_status(root: Path) -> ToolResult:
    if err := _ensure_repo(root):
        return ToolResult(ok=False, output=err)
    code, out = _git(root, "status", "--short", "--branch")
    return ToolResult(ok=code == 0, output=out or "clean working tree")


def git_diff(root: Path, staged: bool = False, path: str = "") -> ToolResult:
    if err := _ensure_repo(root):
        return ToolResult(ok=False, output=err)
    args = ["diff", "--stat=200", "--patch"]
    if staged:
        args.append("--cached")
    if path:
        args += ["--", path]
    code, out = _git(root, *args)
    return ToolResult(ok=code == 0, output=out or "(no changes)")


def git_log(root: Path, count: int = 15) -> ToolResult:
    if err := _ensure_repo(root):
        return ToolResult(ok=False, output=err)
    code, out = _git(root, "log", f"-{max(1, min(count, 60))}", "--oneline", "--decorate")
    return ToolResult(ok=code == 0, output=out or "(no commits)")


def git_commit(root: Path, message: str, add_all: bool = False) -> ToolResult:
    if err := _ensure_repo(root):
        return ToolResult(ok=False, output=err)
    if add_all:
        _git(root, "add", "-A")
    code, out = _git(root, "commit", "-m", message)
    return ToolResult(ok=code == 0, output=out)


TOOLS = [
    Tool(
        name="git_status", fn=git_status, writes=False,
        description="Show the current git branch and which files are modified or staged.",
        params={},
    ),
    Tool(
        name="git_diff", fn=git_diff, writes=False,
        description="Show the actual code changes. Use this before writing a commit message or reviewing work.",
        params={
            "staged": ("boolean", "True for staged changes, false for unstaged.", False),
            "path": ("string", "Limit the diff to one file. Optional.", False),
        },
    ),
    Tool(
        name="git_log", fn=git_log, writes=False,
        description="Show recent commits, to match the repo's commit-message style.",
        params={"count": ("integer", "How many commits. Default 15.", False)},
    ),
    Tool(
        name="git_commit", fn=git_commit, writes=True,
        description="Create a git commit with the given message.",
        params={
            "message": ("string", "The commit message.", True),
            "add_all": ("boolean", "Stage all changes first. Default false.", False),
        },
    ),
]
