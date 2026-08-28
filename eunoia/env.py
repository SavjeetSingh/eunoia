"""Load API keys from .env files.

Two locations, checked in order:

1. `~/.eunoia/.env`  - your keys, for every project. Lives outside any
   repository, so it cannot be committed by accident. This is the one to use.
2. `./.env`          - project-local overrides. Gitignored, but it sits inside
   a repo, so one careless `git add -f` exposes it.

Real environment variables always win over both, so CI and shells that already
export a key are never overridden.

Values are only ever put into os.environ. Nothing here logs or returns a key.
"""
from __future__ import annotations

import os
from pathlib import Path

FILENAME = ".env"
HOME_DIR = Path.home() / ".eunoia"

# Keys Eunoia knows how to use, for the /keys report.
KNOWN = [
    "CEREBRAS_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY", "NVIDIA_API_KEY",
    "AIHUBMIX_API_KEY",
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "DEEPSEEK_API_KEY",
    "TOGETHER_API_KEY", "MISTRAL_API_KEY", "XAI_API_KEY",
    "SAMBANOVA_API_KEY", "GEMINI_API_KEY",
]


def parse(text: str) -> dict[str, str]:
    """Parse .env content. Supports `export`, quotes, comments, blank lines."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if not key.isidentifier():
            continue
        value = value.strip()
        # Strip matching quotes; only then drop a trailing comment, so a '#'
        # inside a quoted secret survives.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        out[key] = value
    return out


def _load_file(path: Path) -> list[str]:
    """Apply one .env file. Returns the names it set (never the values)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    applied = []
    for key, value in parse(text).items():
        # A real environment variable outranks any file.
        if os.environ.get(key):
            continue
        os.environ[key] = value
        applied.append(key)
    return applied


def load(cwd: Path | None = None) -> dict[str, str]:
    """Load both .env locations. Returns {KEY: where it came from}."""
    origin: dict[str, str] = {}
    cwd = cwd or Path.cwd()

    for label, path in (("~/.eunoia/.env", HOME_DIR / FILENAME),
                        (".env", cwd / FILENAME)):
        if path.is_file():
            for key in _load_file(path):
                origin[key] = label
    return origin


def report(origin: dict[str, str]) -> str:
    """Which keys are present and where each came from. Never shows a value."""
    rows = []
    for key in KNOWN:
        value = os.environ.get(key)
        if not value:
            continue
        src = origin.get(key, "environment")
        rows.append(f"  ● {key:22} {_masked(value):>12}  from {src}")

    missing = [k for k in KNOWN if not os.environ.get(k)]
    body = "\n".join(rows) if rows else "  (no API keys found)"
    tail = ""
    if missing:
        tail = "\n\n  not set: " + ", ".join(m.replace("_API_KEY", "").lower()
                                             for m in missing)
    where = (f"\n\n  put keys in {HOME_DIR / FILENAME}\n"
             f"  (that path is outside any repo, so it cannot be committed)")
    return f"api keys\n{body}{tail}{where}"


def _masked(value: str) -> str:
    """Show only enough to tell two keys apart."""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}…{value[-2:]}"


def template() -> str:
    return (
        "# Eunoia API keys. Delete the lines you do not use.\n"
        "# This file holds secrets: never commit it, never share it.\n\n"
        "# Free tiers worth having:\n"
        "CEREBRAS_API_KEY=\n"
        "OPENROUTER_API_KEY=\n"
        "# GROQ_API_KEY=\n"
        "# GEMINI_API_KEY=\n"
        "# SAMBANOVA_API_KEY=\n\n"
        "# Paid:\n"
        "# ANTHROPIC_API_KEY=\n"
        "# OPENAI_API_KEY=\n"
    )


def ensure_home_template() -> Path:
    """Create ~/.eunoia/.env from the template if it does not exist."""
    HOME_DIR.mkdir(parents=True, exist_ok=True)
    path = HOME_DIR / FILENAME
    if not path.exists():
        path.write_text(template(), encoding="utf-8")
        _restrict(path)
    return path


def _restrict(path: Path) -> None:
    """Make the key file readable only by this user where the OS allows it."""
    try:
        if os.name == "nt":
            import subprocess
            user = os.environ.get("USERNAME", "")
            if user:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r",
                     f"{user}:F"],
                    capture_output=True, timeout=10,
                )
        else:
            path.chmod(0o600)
    except (OSError, subprocess.SubprocessError, ImportError):
        pass        # best effort; the file is still outside any repo
