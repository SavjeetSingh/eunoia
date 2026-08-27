"""A compact snapshot of the project, handed to the agent at session start.

An agent that knows where it is makes better decisions than one told what to
do. This is what replaces a rulebook: instead of "never call a tool for X",
the model gets enough context to judge for itself whether it needs to look.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import graph

SKIP = {".git", ".venv", "node_modules", "__pycache__", "dist", "build",
        ".mypy_cache", ".ruff_cache", ".pytest_cache"}

# manifest -> what it tells us the project is
STACKS = {
    "pyproject.toml": "Python", "requirements.txt": "Python", "setup.py": "Python",
    "package.json": "Node/JavaScript", "tsconfig.json": "TypeScript",
    "go.mod": "Go", "Cargo.toml": "Rust", "pom.xml": "Java/Maven",
    "build.gradle": "Java/Gradle", "Gemfile": "Ruby", "composer.json": "PHP",
    "Dockerfile": "Docker", "docker-compose.yml": "Docker Compose",
}

README_LINES = 28
TREE_ENTRIES = 70
COMMITS = 5


def _git(root: Path, *args: str) -> str:
    try:
        p = subprocess.run(["git", *args], cwd=root, capture_output=True,
                           text=True, timeout=8, encoding="utf-8", errors="replace")
        return p.stdout.strip() if p.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _tree(root: Path, limit: int = TREE_ENTRIES) -> str:
    out: list[str] = []

    def walk(d: Path, prefix: str, level: int) -> None:
        if level > 2 or len(out) >= limit:
            return
        try:
            kids = sorted(
                (c for c in d.iterdir()
                 if c.name not in SKIP and not c.name.startswith(".")),
                key=lambda x: (x.is_file(), x.name.lower()),
            )
        except OSError:
            return
        for c in kids:
            if len(out) >= limit:
                out.append(f"{prefix}…")
                return
            out.append(f"{prefix}{c.name}{'/' if c.is_dir() else ''}")
            if c.is_dir():
                walk(c, prefix + "  ", level + 1)

    walk(root, "", 1)
    return "\n".join(out)


def _readme(root: Path) -> str:
    for name in ("README.md", "README.rst", "README.txt", "README"):
        p = root / name
        if p.is_file():
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                return ""
            body = "\n".join(lines[:README_LINES]).strip()
            if len(lines) > README_LINES:
                body += "\n…"
            return f"{name}:\n{body}"
    return ""


def _stack(root: Path) -> str:
    found = []
    for manifest, label in STACKS.items():
        if (root / manifest).is_file() and label not in found:
            found.append(label)
    return ", ".join(found)


# Dev tools worth telling the agent about, and how it should invoke them.
PY_TOOLS = {
    "pytest": "python -m pytest -q",
    "ruff": "python -m ruff check .",
    "mypy": "python -m mypy .",
    "black": "python -m black .",
}


def _venv_bin(root: Path) -> Path | None:
    """Nearest virtualenv at or above `root`, matching how run_command
    resolves the environment."""
    here = root.resolve()
    for d in (here, *here.parents):
        for name in (".venv", "venv", "env"):
            bin_dir = d / name / ("Scripts" if os.name == "nt" else "bin")
            if bin_dir.is_dir():
                return bin_dir
    return None


def _tooling(root: Path) -> str:
    """What the agent can actually run here. Without this it guesses, and
    guesses `unittest` in a pytest project."""
    found: list[str] = []
    bin_dir = _venv_bin(root)

    # State the interpreter version outright. Otherwise the agent runs
    # `python --version` and then disbelieves a release newer than its
    # training data.
    py = (bin_dir / "python.exe") if bin_dir and os.name == "nt" else (
        (bin_dir / "python") if bin_dir else None)
    if py and py.is_file():
        try:
            out = subprocess.run([str(py), "--version"], capture_output=True,
                                 text=True, timeout=8)
            if ver := (out.stdout or out.stderr).strip():
                found.append(f"{ver} (this is the interpreter here, whatever "
                             f"your training suggests is current)")
        except (OSError, subprocess.SubprocessError):
            pass

    for tool, how in PY_TOOLS.items():
        exe = shutil.which(tool, path=str(bin_dir)) if bin_dir else None
        if exe or shutil.which(tool):
            found.append(f"{tool}: {how}")

    pkg = root / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
            for name in list(scripts)[:6]:
                found.append(f"npm run {name}")
        except (OSError, json.JSONDecodeError, AttributeError):
            pass

    if bin_dir:
        found.append(f"(virtualenv at {bin_dir.parent.name}/ — it is already active "
                     f"for run_command, so plain `python` is the right interpreter)")

    return "\n".join(f"- {f}" for f in found)


def _git_summary(root: Path) -> str:
    if not _git(root, "rev-parse", "--is-inside-work-tree"):
        return "not a git repository"
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD") or "?"
    status = _git(root, "status", "--porcelain")
    dirty = len([ln for ln in status.splitlines() if ln.strip()])
    log = _git(root, "log", f"-{COMMITS}", "--oneline")
    bits = [f"branch {branch}", f"{dirty} uncommitted change(s)" if dirty else "clean"]
    out = "; ".join(bits)
    return f"{out}\nrecent commits:\n{log}" if log else out


def brief(root: Path) -> str:
    """Build the workspace briefing. Cheap enough to refresh on demand."""
    parts = [f"Working directory: {root}"]

    if stack := _stack(root):
        parts.append(f"Detected stack: {stack}")

    if tooling := _tooling(root):
        parts.append(
            "Commands available here (use these exact invocations rather than "
            "guessing a runner):\n" + tooling
        )

    parts.append(f"Git: {_git_summary(root)}")

    if tree := _tree(root):
        parts.append(f"Layout (2 levels):\n{tree}")

    if readme := _readme(root):
        parts.append(readme)

    if digest := graph.digest(root):
        parts.append(
            "Code graph (AST-derived, queryable with the graph_* tools without opening files):\n" + digest
        )

    return "\n\n".join(parts)
