"""Filesystem + search tools."""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from .base import Tool, ToolResult

# A tool result has to survive inside the model's context alongside the
# conversation. 16k chars is roughly 4k tokens - beyond that the model is
# better served by a truncation notice telling it how to narrow the read.
MAX_BYTES = 16_000
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "dist", "build", ".mypy_cache"}


def _safe(root: Path, path: str) -> Path:
    """Resolve `path` and refuse anything outside the project root."""
    p = (root / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        raise PermissionError(f"'{path}' is outside the project directory.")
    return p


def read_file(root: Path, path: str, start: int = 1, end: int = 0) -> ToolResult:
    p = _safe(root, path)
    if not p.is_file():
        return ToolResult(ok=False, output=f"No such file: {path}")
    text = p.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    lo = max(1, start) - 1
    hi = end if end and end > lo else len(lines)
    chunk = lines[lo:hi]
    body = "\n".join(f"{i + lo + 1:>5} | {ln}" for i, ln in enumerate(chunk))
    if len(body) > MAX_BYTES:
        shown = body[:MAX_BYTES]
        last = shown.count("\n") + lo
        body = (
            f"{shown}\n\n[truncated: {path} has {len(lines)} lines and is too "
            f"large to show at once. You are seeing lines {lo + 1}-{last}. "
            f"Call read_file again with start/end for a specific range, or use "
            f"grep to jump straight to what you need.]"
        )
    return ToolResult(ok=True, output=body or "(empty file)", meta={"lines": len(lines)})


def write_file(root: Path, path: str, content: str) -> ToolResult:
    p = _safe(root, path)
    p.parent.mkdir(parents=True, exist_ok=True)
    existed = p.is_file()
    p.write_text(content, encoding="utf-8")
    verb = "Overwrote" if existed else "Created"
    return ToolResult(ok=True, output=f"{verb} {path} ({len(content)} bytes)")


def edit_file(root: Path, path: str, find: str, replace: str) -> ToolResult:
    p = _safe(root, path)
    if not p.is_file():
        return ToolResult(ok=False, output=f"No such file: {path}")
    text = p.read_text(encoding="utf-8")
    n = text.count(find)
    if n == 0:
        return ToolResult(ok=False, output="The `find` text does not appear in the file.")
    if n > 1:
        return ToolResult(ok=False, output=f"`find` matches {n} times; make it unique.")
    p.write_text(text.replace(find, replace, 1), encoding="utf-8")
    return ToolResult(ok=True, output=f"Edited {path}")


def list_dir(root: Path, path: str = ".") -> ToolResult:
    p = _safe(root, path)
    if not p.is_dir():
        return ToolResult(ok=False, output=f"Not a directory: {path}")
    rows = []
    for c in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
        if c.name in SKIP_DIRS:
            continue
        rows.append(f"{c.name}/" if c.is_dir() else f"{c.name}  ({c.stat().st_size}b)")
    return ToolResult(ok=True, output="\n".join(rows) or "(empty)")


def tree(root: Path, path: str = ".", depth: int = 3) -> ToolResult:
    base = _safe(root, path)
    out: list[str] = []

    def walk(d: Path, prefix: str, level: int) -> None:
        if level > depth or len(out) > 400:
            return
        kids = [c for c in sorted(d.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
                if c.name not in SKIP_DIRS and not c.name.startswith(".")]
        for i, c in enumerate(kids):
            last = i == len(kids) - 1
            out.append(f"{prefix}{'└─ ' if last else '├─ '}{c.name}{'/' if c.is_dir() else ''}")
            if c.is_dir():
                walk(c, prefix + ("   " if last else "│  "), level + 1)

    walk(base, "", 1)
    return ToolResult(ok=True, output="\n".join(out) or "(empty)")


def _glob_match(rel: str, name: str, glob: str) -> bool:
    """Match a glob against the bare filename *or* the project-relative path,
    so both '*.py' and 'eunoia/*.py' behave the way a user expects."""
    if glob in ("", "*"):
        return True
    return (
        fnmatch.fnmatch(name, glob)
        or fnmatch.fnmatch(rel, glob)
        or fnmatch.fnmatch(rel, f"*/{glob}")
        or fnmatch.fnmatch(rel, f"{glob.rstrip('/')}/*")
    )


def _walk(root: Path):
    for p in root.rglob("*"):
        if p.is_file() and not any(s in p.parts for s in SKIP_DIRS):
            yield p


def find_files(root: Path, glob: str = "*", max_results: int = 200) -> ToolResult:
    hits = []
    for p in _walk(root):
        rel = p.relative_to(root).as_posix()
        if _glob_match(rel, p.name, glob):
            hits.append(rel)
            if len(hits) >= max_results:
                break

    if not hits:
        # A bare word with no wildcard or extension is nearly always someone
        # hunting for a symbol. Say so, so the caller can correct itself
        # rather than concluding the thing does not exist.
        bare = glob.strip("*?[]")
        if bare and not any(c in glob for c in "*?.[/") and bare.isidentifier():
            return ToolResult(ok=True, output=(
                f"No file is NAMED '{glob}'. This tool only matches filenames. "
                f"If '{bare}' is a class, function or variable defined somewhere "
                f"in the code, search the file contents instead: "
                f"grep(pattern='{bare}')."
            ), meta={"count": 0})
        return ToolResult(ok=True, output="No files matched.", meta={"count": 0})

    return ToolResult(ok=True, output=f"{len(hits)} file(s)\n" + "\n".join(sorted(hits)),
                      meta={"count": len(hits)})


def grep(root: Path, pattern: str, glob: str = "*", max_results: int = 60) -> ToolResult:
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return ToolResult(ok=False, output=f"Bad regex: {e}")
    hits: list[str] = []
    for p in _walk(root):
        if len(hits) >= max_results:
            break
        if not _glob_match(p.relative_to(root).as_posix(), p.name, glob):
            continue
        try:
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if rx.search(line):
                    rel = p.relative_to(root).as_posix()
                    hits.append(f"{rel}:{n}: {line.strip()[:180]}")
                    if len(hits) >= max_results:
                        break
        except OSError:
            continue
    return ToolResult(ok=True, output="\n".join(hits) or "No matches.")


TOOLS = [
    Tool(
        name="read_file", fn=read_file, writes=False,
        description="Read a text file from the project, with line numbers.",
        params={
            "path": ("string", "Path relative to the project root.", True),
            "start": ("integer", "First line to read (1-based). Optional.", False),
            "end": ("integer", "Last line to read. Optional.", False),
        },
    ),
    Tool(
        name="write_file", fn=write_file, writes=True,
        description="Create a file or overwrite it entirely with new content.",
        params={
            "path": ("string", "Path relative to the project root.", True),
            "content": ("string", "The full new file content.", True),
        },
    ),
    Tool(
        name="edit_file", fn=edit_file, writes=True,
        description="Replace one unique snippet of text in an existing file.",
        params={
            "path": ("string", "Path relative to the project root.", True),
            "find": ("string", "Exact text to find. Must be unique in the file.", True),
            "replace": ("string", "Text to replace it with.", True),
        },
    ),
    Tool(
        name="list_dir", fn=list_dir, writes=False,
        description="List the files and folders in one directory.",
        params={"path": ("string", "Directory path. Defaults to the project root.", False)},
    ),
    Tool(
        name="tree", fn=tree, writes=False,
        description="Show the project file tree, to understand the layout.",
        params={
            "path": ("string", "Root to start from. Optional.", False),
            "depth": ("integer", "How many levels deep. Default 3.", False),
        },
    ),
    Tool(
        name="find_files", fn=find_files, writes=False,
        description=(
            "List files whose NAME or path matches a glob, e.g. '*.py'. Matches "
            "filenames only and never looks inside them, so use it to count files "
            "or check what exists - not to find where any code lives."
        ),
        params={"glob": ("string", "Glob such as '*.py' or 'src/*.ts'.", True)},
    ),
    Tool(
        name="grep", fn=grep, writes=False,
        description=(
            "Search INSIDE file contents with a regex, returning file:line: match. "
            "This is how you find where a class, function, variable or string is "
            "defined or used, when you know the name but not which file holds it."
        ),
        params={
            "pattern": ("string", "Regex to match against the text inside files, e.g. 'class ToolCard'.", True),
            "glob": ("string", "Limit to files matching this glob, e.g. '*.py'. Optional.", False),
        },
    ),
]
