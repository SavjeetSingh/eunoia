"""Model access, provider-neutral.

This is a thin facade over `eunoia.providers`. Callers pass a model string
like `anthropic:claude-opus-5` or `qwen2.5-coder:7b` and never learn which
backend served it.
"""
from __future__ import annotations

from . import providers, tuning
from .providers import (
    LLMError,
    Reply,
    ToolCall,
    is_degenerate,
    parse_content_tool_calls,
    strip_json_noise,
)

__all__ = [
    "LLMError", "Reply", "ToolCall", "chat", "check_host", "preload",
    "list_models", "is_degenerate", "parse_content_tool_calls", "strip_json_noise",
]


def check_host(model_string: str) -> None:
    """Raise LLMError if this model cannot currently be reached or authorised."""
    provider, model = providers.resolve(model_string)
    try:
        provider.check(model)          # providers that can validate the name
    except TypeError:
        provider.check()               # ones that only check reachability


def list_models(model_string: str) -> list[str]:
    provider, _model = providers.resolve(model_string)
    return provider.list_models()


async def preload(model_string: str, num_ctx: int = 16384) -> None:
    """Warm the model if its backend supports it. Never raises."""
    try:
        provider, model = providers.resolve(model_string)
        await provider.preload(model, num_ctx)
    except LLMError:
        pass


async def chat(
    model_string: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    known_tools: set[str] | None = None,
    on_token=None,
    num_ctx: int = 16384,
    timeout: float = 600.0,
) -> Reply:
    provider, model = providers.resolve(model_string)
    return await provider.chat(
        model=model,
        params=tuning.options(model_string),
        think=tuning.thinking(model_string),
        messages=messages,
        tools=tools,
        known_tools=known_tools,
        on_token=on_token,
        num_ctx=num_ctx,
        timeout=timeout,
    )
