"""Task -> Ollama model mapping, with optional aicli.toml override."""
from __future__ import annotations

import tomllib
from pathlib import Path

# Ollama model (profile) name per task. These are created by `aicli setup`
# from the files in modelfiles/.
DEFAULT_TASKS: dict[str, str] = {
    "debug": "aicli-debug",
    "test": "aicli-test",
    "frontend": "aicli-frontend",
    "backend": "aicli-backend",
    "codegen": "aicli-codegen",
    "qna": "aicli-qna",
}

# Fast fallback model used when a request times out or --fast is passed.
FAST_MODEL = "qwen2.5-coder:3b"

OLLAMA_HOST = "http://localhost:11434"

# Where the Modelfiles live (relative to repo root).
MODELFILE_DIR = Path(__file__).resolve().parent.parent / "modelfiles"


def _find_config() -> Path | None:
    """Look for aicli.toml in CWD then walk up to the repo root."""
    here = Path.cwd()
    for d in (here, *here.parents):
        candidate = d / "aicli.toml"
        if candidate.is_file():
            return candidate
    return None


def load() -> dict:
    """Return a settings dict: {tasks, fast_model, host}."""
    tasks = dict(DEFAULT_TASKS)
    fast_model = FAST_MODEL
    host = OLLAMA_HOST

    cfg = _find_config()
    if cfg is not None:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        tasks.update(data.get("tasks", {}))
        fast_model = data.get("fast_model", fast_model)
        host = data.get("host", host)

    return {"tasks": tasks, "fast_model": fast_model, "host": host}
