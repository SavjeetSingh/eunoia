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

# Colours live in palette.py and follow the active theme. These names are
# re-exported for older call sites; new code should use `palette.P`.
from .palette import P as _P  # noqa: E402

CYAN, TEAL, VIOLET, PINK = _P.cyan, _P.teal, _P.violet, _P.pink
DIM, TEXT, BG = _P.dim, _P.ink, _P.ground


@dataclass
class Settings:
    host: str = OLLAMA_HOST
    mode: str = "confirm"
    persona: str = "agent"
    models: dict[str, str] = field(default_factory=lambda: dict(PERSONAS))
    cwd: Path = field(default_factory=Path.cwd)
    graph: bool = True        # keep the graphify code graph current
    num_ctx: int = 16384      # Ollama defaults to 2048 and truncates silently
    voice: dict = field(default_factory=dict)   # [voice] block from eunoia.toml
    # run_command is a general shell, so a remote model holding it can drive
    # this machine regardless of the desktop-tool gate. Off by default.
    remote_shell: bool = False
    theme: str = "dark"       # dark | light
    # True while answers are being spoken, so the prompt asks for a spoken
    # line composed as speech rather than the written answer read aloud.
    speaking: bool = False
    key_origin: dict = field(default_factory=dict)  # KEY -> which .env set it

    @property
    def model(self) -> str:
        return self.models.get(self.persona, AGENT_MODEL)


GLOBAL_DIR = Path.home() / ".eunoia"


def _find(name: str) -> Path | None:
    """Nearest config walking up from the current directory, else the global
    one in ~/.eunoia/.

    The global fallback is what makes a system-wide `eunoia` usable: run it in
    a directory that has no config of its own and it still gets your model,
    voice and mode rather than silently reverting to defaults.
    """
    here = Path.cwd()
    for d in (here, *here.parents):
        p = d / name
        if p.is_file():
            return p
    fallback = GLOBAL_DIR / name
    return fallback if fallback.is_file() else None


def load() -> Settings:
    from . import env, providers

    # Before anything reads os.environ for an API key.
    env_origin = env.load()

    s = Settings()
    custom: dict = {}
    cfg = _find("eunoia.toml")
    if cfg is not None:
        data = tomllib.loads(cfg.read_text(encoding="utf-8"))
        s.host = data.get("host", s.host)
        s.mode = data.get("mode", s.mode)
        s.graph = bool(data.get("graph", s.graph))
        s.num_ctx = int(data.get("num_ctx", s.num_ctx))
        s.models.update(data.get("models", {}))
        custom = data.get("providers", {})
        s.voice = data.get("voice", {})
        s.remote_shell = bool(data.get("remote_shell", s.remote_shell))
        s.theme = str(data.get("theme", s.theme)).lower()

    # Register providers before anything tries to resolve a model string.
    providers.configure(custom, ollama_host=s.host)

    # Apply the shell policy to the registry itself, so every gate that reads
    # local_only - schema, approval and execution - sees the same answer.
    from . import tools as _tools
    if (shell_tool := _tools.REGISTRY.get("run_command")) is not None:
        shell_tool.local_only = not s.remote_shell
    s.key_origin = env_origin
    return s
