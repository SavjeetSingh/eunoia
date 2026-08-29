"""Provider registry and model-string resolution.

A model is addressed as `provider:model`, e.g.

    anthropic:claude-opus-5
    openai:gpt-4o
    openrouter:anthropic/claude-sonnet-5
    ollama:qwen2.5-coder:7b

A bare string with no known provider prefix means Ollama, so every existing
config keeps working - `qwen2.5-coder:7b` still resolves locally.

API keys are read from the environment only. Eunoia never stores a key in
eunoia.toml, so the config file stays safe to commit.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from .anthropic_api import AnthropicProvider
from .base import (
    LLMError,
    Provider,
    Reply,
    ToolCall,
    is_degenerate,
    parse_content_tool_calls,
    strip_json_noise,
)
from .ollama import DEFAULT_HOST, OllamaProvider
from .openai_compat import OpenAICompatProvider

__all__ = [
    "LLMError", "Provider", "Reply", "ToolCall", "ProviderSpec",
    "is_degenerate", "parse_content_tool_calls", "strip_json_noise",
    "resolve", "get", "known", "describe", "BUILTIN", "is_local", "locality",
    "ready",
]


@dataclass
class ProviderSpec:
    kind: str                          # "ollama" | "openai" | "anthropic"
    base_url: str = ""
    api_key_env: str = ""
    label: str = ""
    headers: dict[str, str] = field(default_factory=dict)


# Everything here works out of the box once the matching env var is set.
BUILTIN: dict[str, ProviderSpec] = {
    "ollama": ProviderSpec("ollama", DEFAULT_HOST, "", "local, free"),
    "anthropic": ProviderSpec("anthropic", "", "ANTHROPIC_API_KEY", "Claude"),
    "openai": ProviderSpec(
        "openai", "https://api.openai.com/v1", "OPENAI_API_KEY", "GPT"),
    "openrouter": ProviderSpec(
        "openai", "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
        "free ':free' models, 50 req/day; paid for the rest"),
    "groq": ProviderSpec(
        "openai", "https://api.groq.com/openai/v1", "GROQ_API_KEY",
        "free: fast, ~100K tokens/day"),
    "cerebras": ProviderSpec(
        "openai", "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY",
        "free: ~1M tokens/day - best free tier for agents"),
    "nvidia": ProviderSpec(
        "openai", "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY",
        "free: ~40 req/min, no daily cap"),
    "aihubmix": ProviderSpec(
        "openai", "https://aihubmix.com/v1", "AIHUBMIX_API_KEY",
        "500+ models behind one key"),
    "sambanova": ProviderSpec(
        "openai", "https://api.sambanova.ai/v1", "SAMBANOVA_API_KEY",
        "free: 200K tokens/day"),
    "gemini": ProviderSpec(
        "openai", "https://generativelanguage.googleapis.com/v1beta/openai",
        "GEMINI_API_KEY", "free tier, no card"),
    "deepseek": ProviderSpec(
        "openai", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "cheap coder"),
    "together": ProviderSpec(
        "openai", "https://api.together.xyz/v1", "TOGETHER_API_KEY", "open models"),
    "mistral": ProviderSpec(
        "openai", "https://api.mistral.ai/v1", "MISTRAL_API_KEY", "Mistral"),
    "xai": ProviderSpec(
        "openai", "https://api.x.ai/v1", "XAI_API_KEY", "Grok"),
    "lmstudio": ProviderSpec(
        "openai", "http://localhost:1234/v1", "", "local LM Studio"),
}

_registry: dict[str, ProviderSpec] = dict(BUILTIN)
_cache: dict[str, Provider] = {}


def configure(custom: dict[str, dict[str, Any]] | None, ollama_host: str = "") -> None:
    """Merge [providers.*] from eunoia.toml over the built-ins."""
    _registry.clear()
    _registry.update({k: ProviderSpec(**vars(v)) for k, v in BUILTIN.items()})
    if ollama_host:
        _registry["ollama"].base_url = ollama_host
    for name, cfg in (custom or {}).items():
        base = _registry.get(name)
        _registry[name] = ProviderSpec(
            kind=cfg.get("kind", base.kind if base else "openai"),
            base_url=cfg.get("base_url", base.base_url if base else ""),
            api_key_env=cfg.get("api_key_env", base.api_key_env if base else ""),
            label=cfg.get("label", base.label if base else ""),
            headers=cfg.get("headers", {}),
        )
    _cache.clear()


def known() -> list[str]:
    return sorted(_registry)


def split(model_string: str) -> tuple[str, str]:
    """'anthropic:claude-opus-5' -> ('anthropic', 'claude-opus-5').

    A bare or unrecognised prefix means Ollama, whose model names contain
    colons themselves ('qwen2.5-coder:7b').
    """
    head, sep, rest = model_string.partition(":")
    if sep and head in _registry:
        return head, rest
    return "ollama", model_string


def get(provider_name: str) -> Provider:
    """Build (and cache) the provider object."""
    if provider_name in _cache:
        return _cache[provider_name]

    spec = _registry.get(provider_name)
    if spec is None:
        raise LLMError(
            f"Unknown provider '{provider_name}'. Known: {', '.join(known())}"
        )

    key = os.environ.get(spec.api_key_env) if spec.api_key_env else None

    if spec.kind == "ollama":
        p: Provider = OllamaProvider(host=spec.base_url or DEFAULT_HOST)
    elif spec.kind == "anthropic":
        p = AnthropicProvider(name=provider_name, api_key=key,
                              base_url=spec.base_url or None)
    else:
        p = OpenAICompatProvider(name=provider_name, base_url=spec.base_url,
                                 api_key=key, headers=spec.headers,
                                 key_env=spec.api_key_env)

    _cache[provider_name] = p
    return p


def resolve(model_string: str) -> tuple[Provider, str]:
    """'openai:gpt-4o' -> (provider, 'gpt-4o')."""
    name, model = split(model_string)
    return get(name), model


LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]")


def is_local(model_string: str) -> bool:
    """True when the weights run on this machine.

    This is the gate for desktop automation: anything Eunoia reads off the
    screen is sent to whatever model is driving, so a remote endpoint must
    never be able to look at windows, messages or mail.
    """
    name, _model = split(model_string)
    spec = _registry.get(name)
    if spec is None:
        return False
    if spec.kind == "ollama":
        base = spec.base_url or DEFAULT_HOST
    else:
        base = spec.base_url
    if not base:
        return False            # no base URL means a hosted API (e.g. Claude)
    lowered = base.lower()
    return any(h in lowered for h in LOCAL_HOSTS)


def locality(model_string: str) -> str:
    return "local" if is_local(model_string) else "remote"


def ready(model_string: str) -> bool:
    """True when this model's provider already has what it needs to answer.

    Local models are always ready; a hosted one is ready once its key is in
    the environment. This is what lets a model chain fall back instead of
    failing: see config.pick().
    """
    name, _model = split(model_string)
    spec = _registry.get(name)
    if spec is None:
        return False
    return (not spec.api_key_env) or bool(os.environ.get(spec.api_key_env))


def describe(model_string: str) -> str:
    """Short label for the status bar: 'anthropic · claude-opus-5'."""
    name, model = split(model_string)
    return f"{name} · {model}" if name != "ollama" else model


def available() -> list[tuple[str, str, bool]]:
    """(name, label, ready) for every configured provider."""
    rows = []
    for name in known():
        spec = _registry[name]
        ready = (not spec.api_key_env) or bool(os.environ.get(spec.api_key_env))
        note = spec.label
        if spec.api_key_env and not ready:
            note = f"{note} - set {spec.api_key_env}".strip(" -")
        rows.append((name, note, ready))
    return rows
