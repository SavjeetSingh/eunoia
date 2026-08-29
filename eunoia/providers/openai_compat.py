"""Any OpenAI-compatible /chat/completions endpoint.

One adapter serves OpenAI, OpenRouter, Groq, DeepSeek, Together, Fireworks,
Mistral, xAI, and local servers like LM Studio or vLLM - they differ only in
base URL and which env var holds the key.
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


class OpenAICompatProvider:
    needs_key = True

    def __init__(self, name: str, base_url: str, api_key: str | None = None,
                 headers: dict[str, str] | None = None,
                 key_env: str = "", **_: Any) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.extra_headers = headers or {}
        self.key_env = key_env      # named in the error, so it is actionable

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def check(self, model: str = "") -> None:
        if not self.api_key:
            want = self.key_env or f"{self.name.upper()}_API_KEY"
            raise LLMError(
                f"No API key for '{self.name}'. Put {want}=... in your .env "
                f"(this directory or ~/.eunoia/.env), then restart Eunoia."
            )

    def list_models(self) -> list[str]:
        try:
            r = httpx.get(f"{self.base_url}/models", headers=self._headers(), timeout=15.0)
            r.raise_for_status()
            return sorted(m["id"] for m in r.json().get("data", []))
        except (httpx.HTTPError, KeyError, TypeError) as e:
            raise LLMError(f"Can't list {self.name} models: {e}") from e

    async def preload(self, model: str, num_ctx: int = 0) -> None:
        return                      # nothing to warm up on a remote endpoint

    async def chat(
        self, model, messages, tools=None, known_tools=None,
        on_token=None, num_ctx=16384, timeout=600.0, params=None,
        think=None,
    ) -> Reply:
        payload: dict[str, Any] = {
            "model": model,
            "messages": _wire(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
            **(params or {}),
        }
        if tools:
            payload["tools"] = tools

        parts: list[str] = []
        # index -> partial call, because arguments arrive in fragments
        building: dict[int, dict[str, Any]] = {}
        used = evaluated = 0
        gate = TokenGate(on_token if tools else None)

        to = httpx.Timeout(connect=15.0, read=timeout, write=60.0, pool=10.0)
        try:
            async with httpx.AsyncClient(timeout=to) as client:
                async with client.stream("POST", f"{self.base_url}/chat/completions",
                                         json=payload, headers=self._headers()) as r:
                    if r.status_code >= 400:
                        raise LLMError(await _error(r, self.name, model))
                    async for line in r.aiter_lines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if usage := chunk.get("usage"):
                            used = usage.get("prompt_tokens", used) or used
                            evaluated = usage.get("completion_tokens", evaluated) or evaluated
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if piece := (delta.get("content") or ""):
                                parts.append(piece)
                                if tools:
                                    gate.feed(piece)
                                elif on_token is not None:
                                    on_token(piece)
                            for tc in delta.get("tool_calls") or []:
                                slot = building.setdefault(
                                    tc.get("index", 0),
                                    {"id": "", "name": "", "args": ""},
                                )
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] = fn["name"]
                                if fn.get("arguments"):
                                    slot["args"] += fn["arguments"]
        except httpx.ReadTimeout as e:
            raise LLMError(f"{self.name} timed out.") from e
        except httpx.HTTPError as e:
            raise LLMError(f"{self.name} request failed: {e}") from e

        calls = []
        for slot in building.values():
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["args"]) if slot["args"].strip() else {}
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(name=slot["name"],
                                  args=args if isinstance(args, dict) else {},
                                  id=slot["id"]))

        content = "".join(parts)
        # Self-hosted and open-weight models behind an OpenAI-compatible
        # endpoint often write the call into the prose instead of the tool
        # channel, exactly as they do on Ollama's native API.
        if not calls and known_tools:
            content, calls = parse_content_tool_calls(content, known_tools)

        return Reply(content=content, tool_calls=calls,
                     prompt_tokens=used, eval_tokens=evaluated)


def _detail(body: dict) -> str:
    """Pull the human message out of an error body.

    Providers disagree on shape: OpenAI nests it under `error.message`,
    Cerebras puts `message` at the top level, and OpenRouter hides the useful
    part in `error.metadata.raw`.
    """
    err = body.get("error")
    if isinstance(err, dict):
        meta = err.get("metadata")
        if isinstance(meta, dict) and meta.get("raw"):
            return str(meta["raw"])
        if err.get("message"):
            return str(err["message"])
    elif isinstance(err, str) and err:
        return err
    if body.get("message"):
        return str(body["message"])
    return ""


async def _error(r: httpx.Response, provider: str, model: str) -> str:
    try:
        detail = _detail(json.loads(await r.aread()))
    except (json.JSONDecodeError, ValueError, AttributeError):
        detail = ""
    if r.status_code == 401:
        return f"{provider}: API key rejected. {detail}".strip()
    if r.status_code == 402:
        return (f"{provider}: billing not active for this account. {detail}").strip()
    if r.status_code == 404:
        return f"{provider}: model '{model}' not found. {detail}".strip()
    if r.status_code == 429:
        return f"{provider}: rate limited. {detail}".strip()
    return f"{provider}: HTTP {r.status_code}. {detail}".strip()


def _wire(messages: list[dict]) -> list[dict]:
    """Internal history -> OpenAI wire format.

    The shapes are close, but OpenAI wants `arguments` as a JSON *string* and
    requires every tool message to carry the id of the call it answers.
    """
    out: list[dict] = []
    pending: list[str] = []          # ids from the most recent assistant turn

    for m in messages:
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            pending = []
            calls = []
            for i, c in enumerate(m["tool_calls"]):
                fn = c.get("function", c)
                cid = c.get("id") or f"call_{i}"
                pending.append(cid)
                args = fn.get("arguments", {})
                calls.append({
                    "id": cid,
                    "type": "function",
                    "function": {
                        "name": fn.get("name", ""),
                        "arguments": args if isinstance(args, str) else json.dumps(args),
                    },
                })
            out.append({"role": "assistant",
                        "content": m.get("content") or None,
                        "tool_calls": calls})
        elif role == "tool":
            cid = m.get("tool_call_id") or (pending.pop(0) if pending else "call_0")
            out.append({"role": "tool", "tool_call_id": cid,
                        "content": str(m.get("content", ""))})
        else:
            out.append({"role": role, "content": str(m.get("content", ""))})
    return out
