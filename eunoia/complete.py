"""File completion for @mentions in the composer."""
from __future__ import annotations

import re
import time
from pathlib import Path

from .slash import score_path

SKIP = {".git", ".venv", "node_modules", "__pycache__", "dist", "build",
        ".mypy_cache", ".ruff_cache", ".pytest_cache", ".eunoia"}
MAX_FILES = 4000
TTL = 20.0          # seconds before the file list is rebuilt

# The @token currently being typed, anchored to the end of the input.
TRAILING = re.compile(r"@([\w./\\-]*)$")


class Completer:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._files: list[str] = []
        self._at = 0.0

    def files(self) -> list[str]:
        now = time.monotonic()
        if not self._files or now - self._at > TTL:
            found: list[str] = []
            for p in self.root.rglob("*"):
                if len(found) >= MAX_FILES:
                    break
                if p.is_file() and not any(s in p.parts for s in SKIP):
                    found.append(p.relative_to(self.root).as_posix())
            self._files = found
            self._at = now
        return self._files

    def matches(self, needle: str, limit: int = 8) -> list[str]:
        scored: list[tuple[int, int, str]] = []
        for rel in self.files():
            rank = score_path(rel, needle)
            if rank is not None:
                scored.append((rank, len(rel), rel))
        scored.sort()
        return [rel for _r, _l, rel in scored[:limit]]

    def pending(self, text: str) -> str | None:
        """The @token at the cursor, or None if we are not in one."""
        m = TRAILING.search(text)
        return m.group(1) if m else None

    def apply(self, text: str, choice: str) -> str:
        """Replace the trailing @token with `choice`."""
        m = TRAILING.search(text)
        if not m:
            return text
        return text[: m.start()] + "@" + choice + " "
