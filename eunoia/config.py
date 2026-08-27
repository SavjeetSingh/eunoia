"""Eunoia settings: models, modes, palette."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

OLLAMA_HOST = "http://localhost:11434"

# qwen2.5-coder emits tool calls as raw JSON in content rather than natively,
# which llm.py normalises. It is worth it: benchmarked against llama3.1:8b on
# tool choice and code-reading accuracy, qwen scored 6/6 to llama's 4/6.
AGENT_MODEL = "qwen2.5-coder:7b"
CHAT_MODEL = "llama3.1:8b"
FAST_MODEL = "qwen2.5-coder:3b"

# /mode personas -> the aicli-* Ollama profiles you already built.
PERSONAS: dict[str, str] = {
    "agent": AGENT_MODEL,
    "debug": "aicli-debug",
    "test": "aicli-test",
    "frontend": "aicli-frontend",
    "backend": "aicli-backend",
    "codegen": "aicli-codegen",
    "ask": "aicli-qna",
}

# Permission modes, least -> most permissive.
MODES = ("readonly", "confirm", "auto")
MODE_LABELS = {
    "readonly": "read-only",
    "confirm": "confirm",
    "auto": "auto",
}

MAX_STEPS = 8  # tool-call rounds per user turn before we stop

# --- iridescent dark palette -------------------------------------------------
CYAN = "#22D3EE"
TEAL = "#5EEAD4"
VIOLET = "#A78BFA"
PINK = "#F0ABFC"
DIM = "#5B6478"
TEXT = "#C8CEDA"
BG = "#0B0D12"

# Gradient stops used for logo / spinners / rules.
GRADIENT = [TEAL, CYAN, "#818CF8", VIOLET, PINK]


@dataclass
class Settings:
    host: str = OLLAMA_HOST
    mode: str = "confirm"
    persona: str = "agent"
    models: dict[str, str] = field(default_factory=lambda: dict(PERSONAS))
    cwd: Path = field(default_factory=Path.cwd)
    graph: bool = True        # keep the graphify code graph current
    num_ctx: int = 16384      # Ollama defaults to 2048 and truncates silently

    @property
    def model(self) -> str:
        return self.models.get(self.persona, AGENT_MODEL)


def _find(name: str) -> Path | None:
    here = Path.cwd()
    for d in (here, *here.parents):
        p = d / name
        if p.is_file():
            return p
    return None


def load() -> Settings:
    s = Settings()
    cfg = _find("eunoia.toml")
    if cfg is not None:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        s.host = data.get("host", s.host)
        s.mode = data.get("mode", s.mode)
        s.graph = bool(data.get("graph", s.graph))
        s.num_ctx = int(data.get("num_ctx", s.num_ctx))
        s.models.update(data.get("models", {}))
    return s
