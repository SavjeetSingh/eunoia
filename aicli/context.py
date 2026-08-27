"""Collect context for a prompt: files on disk and piped stdin."""
from __future__ import annotations

import sys
from pathlib import Path

MAX_FILE_BYTES = 200_000


def _read_file(path: str) -> str:
    p = Path(path)
    if not p.is_file():
        return f"### File: {path}\n(not found)\n"
    data = p.read_text(encoding="utf-8", errors="replace")
    if len(data.encode("utf-8")) > MAX_FILE_BYTES:
        data = data[:MAX_FILE_BYTES] + "\n... (truncated)"
    lang = p.suffix.lstrip(".")
    return f"### File: {path}\n```{lang}\n{data}\n```"


def gather(files: list[str] | None) -> str:
    parts: list[str] = []

    for f in files or []:
        parts.append(_read_file(f))

    if not sys.stdin.isatty():
        piped = sys.stdin.read().strip()
        if piped:
            parts.append(f"### Piped input\n```\n{piped}\n```")

    return "\n\n".join(parts)
