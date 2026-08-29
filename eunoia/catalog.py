"""The model catalogue behind the /model picker.

Gathers what every configured provider offers, annotates it with what we know
about each one, and caches the slow remote lookups.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import providers, tuning
from .providers import LLMError

# Remote listings are slow and change rarely.
TTL = 600.0
_cache: dict[str, tuple[float, list[str]]] = {}

# Models measured with bench/agent_bench.py, so the picker can say what is
# actually known rather than implying every option is equal.
VERIFIED: dict[str, str] = {
    "qwen3.5:4b": "coding 4/5 · agent 8/8 · local · fails the web page task",
    "qwen2.5-coder:7b": "agent 8/8 but coding 0/4 - does not finish tasks",
    "nvidia/nemotron-3-super-120b-a12b:free": "8/8 · 4.4s/turn · 50/day",
    "nvidia/nemotron-3-super-120b-a12b": "coding 4/5 · agent 8/8 · passes the web page task",
    "gpt-oss-120b": "unusable here - account returns 'billing not active'",
    "cohere/north-mini-code:free": "verified · 1.6s · free",
    "minimax/minimax-m2.7:free": "verified · 11.8s · free",
    "qwen2.5-coder:3b": "3/4 · fast but guesses",
    "llama3.1:8b": "4/6 · over-triggers tools",
}

# Shown even before a provider has been queried, so the picker is useful on
# the first keystroke.
SUGGESTED: list[tuple[str, str]] = [
    ("ollama", "qwen3.5:4b"),
    # Cerebras serves a very small menu, very fast - but only once the account
    # is funded. VERIFIED carries the "billing not active" note for the day it
    # is not, so the picker says so instead of just failing.
    ("cerebras", "gpt-oss-120b"),
    # Same weights as the OpenRouter ':free' entry below, but NVIDIA rate
    # limits per minute instead of capping the day at 50 requests.
    ("nvidia", "nvidia/nemotron-3-super-120b-a12b"),
    ("openrouter", "nvidia/nemotron-3-super-120b-a12b:free"),
    ("openrouter", "z-ai/glm-5.2:free"),
    ("openrouter", "cohere/north-mini-code:free"),
    ("openrouter", "minimax/minimax-m3:free"),
    ("anthropic", "claude-opus-5"),
    ("anthropic", "claude-sonnet-5"),
    ("openai", "gpt-4o"),
]


@dataclass
class Entry:
    provider: str
    model: str
    ready: bool = True
    note: str = ""
    free: bool = False
    local: bool = False

    @property
    def spec(self) -> str:
        """The string /model accepts."""
        return self.model if self.provider == "ollama" else f"{self.provider}:{self.model}"

    @property
    def profile(self) -> str:
        return tuning.for_model(self.spec).label

    def matches(self, needle: str) -> bool:
        if not needle:
            return True
        hay = f"{self.provider} {self.model} {self.note}".lower()
        return all(word in hay for word in needle.lower().split())


@dataclass
class Catalog:
    entries: list[Entry] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)

    def sorted_for(self, current: str) -> list[Entry]:
        """Current model first, then local, then free, then the rest."""
        def rank(e: Entry) -> tuple:
            return (
                e.spec != current,        # current pinned to the top
                not e.local,              # local next: always available
                not e.free,               # then free
                not bool(e.note),         # then anything we have measured
                e.provider,
                e.model,
            )
        return sorted(self.entries, key=rank)


def _listing(provider_name: str) -> list[str]:
    hit = _cache.get(provider_name)
    if hit and time.monotonic() - hit[0] < TTL:
        return hit[1]
    names = providers.get(provider_name).list_models()
    _cache[provider_name] = (time.monotonic(), names)
    return names


def invalidate() -> None:
    _cache.clear()


def quick(current: str) -> Catalog:
    """Local models plus suggestions - no network, safe to call on open."""
    cat = Catalog()
    ready = {name for name, _label, ok in providers.available() if ok}

    try:
        for name in _listing("ollama"):
            cat.entries.append(Entry("ollama", name, local=True,
                                     note=VERIFIED.get(name, "")))
    except LLMError as e:
        cat.errors["ollama"] = str(e)

    have = {e.spec for e in cat.entries}
    for provider_name, model in SUGGESTED:
        entry = Entry(provider_name, model,
                      ready=provider_name in ready,
                      note=VERIFIED.get(model, ""),
                      free=model.endswith(":free"))
        if entry.spec not in have:
            cat.entries.append(entry)
            have.add(entry.spec)

    if current and current not in have:
        p, m = providers.split(current)
        cat.entries.append(Entry(p, m, local=(p == "ollama"),
                                 note=VERIFIED.get(m, "")))
    return cat


def full(current: str) -> Catalog:
    """Everything every ready provider offers. Hits the network."""
    cat = quick(current)
    have = {e.spec for e in cat.entries}

    for name, _label, ok in providers.available():
        if not ok or name == "ollama":
            continue
        try:
            names = _listing(name)
        except LLMError as e:
            cat.errors[name] = str(e)
            continue
        for model in names:
            entry = Entry(name, model, note=VERIFIED.get(model, ""),
                          free=model.endswith(":free"))
            if entry.spec not in have:
                cat.entries.append(entry)
                have.add(entry.spec)
    return cat
