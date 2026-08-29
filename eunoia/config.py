"""Eunoia settings: models, modes, palette."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

OLLAMA_HOST = "http://localhost:11434"

# The tool-driving model. qwen3.5:4b scores 8/8 on agent_bench and 4/5 on
# coding_bench, the best of anything that runs on this machine. It emits tool
# calls as raw JSON in content rather than natively, which llm.py normalises.
# It stays local: desktop automation is only ever offered to a local model.
AGENT_MODEL = "qwen3.5:4b"
CHAT_MODEL = "llama3.1:8b"
FAST_MODEL = "qwen2.5-coder:3b"

# A hosted coder for the personas that write real code. Every aicli-* persona
# is built FROM qwen2.5-coder:7b, which scored 0 of the 4 original coding_bench
# tasks - it reads code well but does not finish one. So the "write me a page"
# modes were reaching for the worst-measured coder in the catalogue.
#
# These are chains: "a|b" means "a if its key is set, otherwise b". So this
# stays fully local until you add a key, then upgrades itself. See pick().
#
# nemotron first because it is the only option measured to pass coding_bench's
# "wire up a web page" task (71s) that the local model fails (192s). NVIDIA
# rate limits per minute; the OpenRouter copy is the same weights capped at 50
# requests a day, so it is the second choice, and local is the last.
CODER = (
    "nvidia:nvidia/nemotron-3-super-120b-a12b"
    "|openrouter:nvidia/nemotron-3-super-120b-a12b:free"
    "|qwen3.5:4b"
)

# /mode personas. `agent` stays local on purpose: desktop automation is only
# ever offered to a model running on this machine.
PERSONAS: dict[str, str] = {
    "agent": AGENT_MODEL,
    "debug": CODER,
    "test": CODER,
    "frontend": CODER,
    "backend": CODER,
    "codegen": CODER,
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


def pick(spec: str) -> str:
    """Resolve a '|'-separated model chain to the first ready option.

    "nvidia:nvidia/nemotron-3-super-120b-a12b|qwen3.5:4b" means: use the
    hosted model if NVIDIA_API_KEY is set, otherwise fall back to the local
    one. This is what makes a hybrid config safe to ship - a missing key
    quietly degrades to local instead of failing on the first message.

    The last option is the fallback of last resort, so put a local model
    there. A plain model string with no '|' is returned unchanged.

    This checks that a key is *present*, not that it works - verifying it
    would mean a network round trip per provider on every launch. A key
    belonging to a suspended or unfunded account still counts as ready and
    will fail on first use, with the provider's own message ("billing not
    active for this account"). So order a chain by what you have actually
    seen answer, not by what you have signed up for.
    """
    from . import providers

    options = [o.strip() for o in spec.split("|") if o.strip()]
    if not options:
        return spec
    for option in options:
        if providers.ready(option):
            return option
    return options[-1]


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

    # Now that the registry knows which keys exist, collapse any model chains.
    s.models = {role: pick(spec) for role, spec in s.models.items()}

    # Apply the shell policy to the registry itself, so every gate that reads
    # local_only - schema, approval and execution - sees the same answer.
    from . import tools as _tools
    if (shell_tool := _tools.REGISTRY.get("run_command")) is not None:
        shell_tool.local_only = not s.remote_shell
    s.key_origin = env_origin
    return s
