"""Ollama - local models over HTTP.

Quirks handled here: Ollama defaults num_ctx to 2048 and truncates silently,
and qwen-family models emit tool calls as raw JSON in `content` rather than
in the tool channel.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from .base import (
    LLMError,
    Reply,
    TokenGate,
    ToolCall,
    parse_content_tool_calls,
)

KEEP_ALIVE = "30m"
DEFAULT_HOST = "http://localhost:11434"


class OllamaProvider:
    name = "ollama"
    needs_key = False

    def __init__(self, host: str = DEFAULT_HOST, **_: Any) -> None:
        self.host = host.rstrip("/")

    # ------------------------------------------------------------------ health
    def check(self, model: str = "") -> None:
        try:
            r = httpx.get(f"{self.host}/api/tags", timeout=3.0)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise LLMError(f"Can't reach Ollama at {self.host}. Is it running?") from e

        if not model:
            return
        # A typo'd provider prefix falls through to Ollama and would otherwise
        # be accepted silently, failing only on the next message.
        have = {m["name"] for m in r.json().get("models", [])}
        if model in have or f"{model}:latest" in have:
            return
        raise LLMError(
            f"Ollama has no model '{model}'. Pull it with `ollama pull {model}`, "
            f"or pick one of: {', '.join(sorted(have)[:6])}"
        )

    def list_models(self) -> list[str]:
        try:
            r = httpx.get(f"{self.host}/api/tags", timeout=10.0)
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
        except httpx.HTTPError as e:
            raise LLMError(f"Can't list Ollama models: {e}") from e

    async def preload(self, model: str, num_ctx: int = 16384) -> None:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(180.0)) as c:
                await c.post(f"{self.host}/api/chat", json={
                    "model": model, "messages": [], "stream": False,
                    "options": {"num_ctx": num_ctx}, "keep_alive": KEEP_ALIVE,
                })
        except httpx.HTTPError:
            pass                # a warm-up failure is never worth reporting

    # -------------------------------------------------------------------- chat
    async def chat(
        self, model, messages, tools=None, known_tools=None,
        on_token=None, num_ctx=16384, timeout=600.0, params=None,
        think=None,
    ) -> Reply:
        payload: dict[str, Any] = {
            "model": model,
            "messages": _wire(messages),
            "stream": True,
            # Without an explicit num_ctx Ollama uses 2048 and silently drops
            # everything past it, system prompt included.
            "options": {"num_ctx": num_ctx, **(params or {})},
            "keep_alive": KEEP_ALIVE,
        }
        if think is not None:
            payload["think"] = think
        if tools:
            payload["tools"] = tools

        parts: list[str] = []
        native: list[Any] = []
        used = evaluated = 0
        gate = TokenGate(on_token if tools else None)

        to = httpx.Timeout(connect=10.0, read=timeout, write=60.0, pool=10.0)
        try:
            async with httpx.AsyncClient(timeout=to) as client:
                async with client.stream("POST", f"{self.host}/api/chat", json=payload) as r:
                    if r.status_code == 404:
                        raise LLMError(f"Model '{model}' not found in Ollama.")
                    r.raise_for_status()
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if chunk.get("error"):
                            raise LLMError(str(chunk["error"]))
                        msg = chunk.get("message") or {}
                        if msg.get("tool_calls"):
                            native.extend(msg["tool_calls"])
                        piece = msg.get("content") or ""
                        if piece:
                            parts.append(piece)
                            if tools:
                                gate.feed(piece)
                            elif on_token is not None:
                                on_token(piece)
                        if chunk.get("done"):
                            used = chunk.get("prompt_eval_count", 0) or 0
                            evaluated = chunk.get("eval_count", 0) or 0
                            break
        except httpx.ReadTimeout as e:
            raise LLMError("The model timed out.") from e
        except httpx.HTTPError as e:
            raise LLMError(f"Ollama request failed: {e}") from e

        content = "".join(parts)
        calls = [c for c in (_native(rc) for rc in native) if c]
        if not calls and known_tools:
            content, calls = parse_content_tool_calls(content, known_tools)

        return Reply(content=content, tool_calls=calls,
                     prompt_tokens=used, eval_tokens=evaluated)


def _native(rc: Any) -> ToolCall | None:
    from .base import as_call
    return as_call(rc)


def _wire(messages: list[dict]) -> list[dict]:
    """Ollama accepts our internal shape, minus fields it does not know."""
    out = []
    for m in messages:
        clean = {k: v for k, v in m.items() if k != "tool_call_id"}
        out.append(clean)
    return out
