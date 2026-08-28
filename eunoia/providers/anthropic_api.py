"""Claude via the official Anthropic SDK.

The wire shape differs more than the other providers: the system prompt is a
top-level argument rather than a message, tools carry `input_schema`, and a
tool result is a content block inside a *user* message that points back at the
call by id. All of that translation lives in `_wire`.
"""
from __future__ import annotations

import json
from typing import Any

from .base import LLMError, Reply, ToolCall, anthropic_schema

# Sent when the caller did not name one. Opus 5 is the current default model.
DEFAULT_MODEL = "claude-opus-5"
MAX_TOKENS = 16000


class AnthropicProvider:
    name = "anthropic"
    needs_key = True

    def __init__(self, name: str = "anthropic", api_key: str | None = None,
                 base_url: str | None = None, **_: Any) -> None:
        self.name = name
        self.api_key = api_key
        self.base_url = base_url
        self._client = None

    def _sdk(self):
        if self._client is None:
            try:
                import anthropic
            except ImportError as e:
                raise LLMError(
                    "The anthropic package is not installed. Run: pip install anthropic"
                ) from e
            kwargs: dict[str, Any] = {}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.base_url:
                kwargs["base_url"] = self.base_url
            # With no api_key the SDK still resolves ANTHROPIC_API_KEY,
            # ANTHROPIC_AUTH_TOKEN, or an `ant auth login` profile.
            self._client = anthropic.AsyncAnthropic(**kwargs)
        return self._client

    def check(self, model: str = "") -> None:
        try:
            import anthropic  # noqa: F401
        except ImportError as e:
            raise LLMError("pip install anthropic to use Claude models.") from e

        # An unset ANTHROPIC_API_KEY does not by itself mean no credentials:
        # the SDK also reads ANTHROPIC_AUTH_TOKEN and any profile written by
        # `ant auth login`. Only complain when none of those exist.
        import os
        from pathlib import Path

        if self.api_key or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            return
        profiles = Path.home() / ".config" / "anthropic"
        if profiles.is_dir() and any(profiles.iterdir()):
            return
        raise LLMError(
            "No Anthropic credentials found. Set ANTHROPIC_API_KEY in your "
            "environment, or run `ant auth login`."
        )

    def list_models(self) -> list[str]:
        try:
            import anthropic
        except ImportError as e:
            raise LLMError("pip install anthropic to use Claude models.") from e
        kwargs: dict[str, Any] = {}
        if self.api_key:
            kwargs["api_key"] = self.api_key
        try:
            client = anthropic.Anthropic(**kwargs)
            return [m.id for m in client.models.list()]
        except Exception as e:
            raise LLMError(f"Can't list Anthropic models: {_reason(e)}") from e

    async def preload(self, model: str, num_ctx: int = 0) -> None:
        return

    async def chat(
        self, model, messages, tools=None, known_tools=None,
        on_token=None, num_ctx=16384, timeout=600.0, params=None,
        think=None,
    ) -> Reply:
        client = self._sdk()
        system, wire = _wire(messages)

        kwargs: dict[str, Any] = {
            "model": model or DEFAULT_MODEL,
            "max_tokens": MAX_TOKENS,
            "messages": wire,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = [anthropic_schema(t) for t in tools]
        # Claude 4.6+ rejects temperature/top_p outright, so the claude
        # profile leaves them unset and nothing is sent here.
        kwargs.update(params or {})

        text: list[str] = []
        calls: list[ToolCall] = []
        used = produced = 0

        try:
            async with client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    if event.type == "text":
                        text.append(event.text)
                        if on_token is not None:
                            on_token(event.text)
                final = await stream.get_final_message()

            for block in final.content:
                if block.type == "tool_use":
                    args = block.input if isinstance(block.input, dict) else {}
                    calls.append(ToolCall(name=block.name, args=args, id=block.id))
            if final.usage:
                used = final.usage.input_tokens or 0
                produced = final.usage.output_tokens or 0
            if final.stop_reason == "refusal":
                text.append("\n\n(Claude declined this request.)")
        except Exception as e:
            raise LLMError(f"{self.name}: {_reason(e)}") from e

        return Reply(content="".join(text), tool_calls=calls,
                     prompt_tokens=used, eval_tokens=produced)


def _reason(e: Exception) -> str:
    """Turn an SDK exception into something worth showing in the TUI."""
    name = type(e).__name__
    if "Authentication" in name:
        return "API key rejected. Check ANTHROPIC_API_KEY."
    if "NotFound" in name:
        return "model not found - check the model id."
    if "RateLimit" in name:
        return "rate limited. Wait and retry."
    if "Connection" in name:
        return "network error reaching the API."
    msg = getattr(e, "message", None) or str(e)
    return f"{name}: {msg[:200]}"


def _wire(messages: list[dict]) -> tuple[str, list[dict]]:
    """Internal history -> (system prompt, Anthropic messages).

    System messages are hoisted out and concatenated. Assistant tool calls
    become `tool_use` blocks; the tool replies that follow become `tool_result`
    blocks in a single user message, linked by id.
    """
    system_parts: list[str] = []
    out: list[dict] = []
    pending: list[str] = []       # ids from the most recent assistant turn

    for m in messages:
        role = m.get("role")
        content = m.get("content")

        if role == "system":
            if content:
                system_parts.append(str(content))
            continue

        if role == "assistant" and m.get("tool_calls"):
            blocks: list[dict] = []
            if content and str(content).strip():
                blocks.append({"type": "text", "text": str(content)})
            pending = []
            for i, c in enumerate(m["tool_calls"]):
                fn = c.get("function", c)
                cid = c.get("id") or f"call_{i}"
                pending.append(cid)
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                blocks.append({
                    "type": "tool_use",
                    "id": cid,
                    "name": fn.get("name", ""),
                    "input": args if isinstance(args, dict) else {},
                })
            out.append({"role": "assistant", "content": blocks})
            continue

        if role == "tool":
            cid = m.get("tool_call_id") or (pending.pop(0) if pending else "call_0")
            block = {
                "type": "tool_result",
                "tool_use_id": cid,
                "content": str(content or "")[:100_000] or "(no output)",
            }
            # Consecutive results belong in one user message, or Claude stops
            # making parallel calls.
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
            continue

        if content and str(content).strip():
            out.append({"role": role or "user", "content": str(content)})

    # The API rejects a conversation that does not open with a user turn.
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "(continuing)"})

    return "\n\n".join(system_parts), out
