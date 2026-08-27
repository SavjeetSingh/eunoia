"""Thin wrapper over the local Ollama HTTP API."""
from __future__ import annotations

import json
from collections.abc import Iterator

import httpx


class OllamaError(RuntimeError):
    pass


def _check_up(host: str) -> None:
    try:
        httpx.get(f"{host}/api/tags", timeout=3.0)
    except httpx.HTTPError as e:  # pragma: no cover - network
        raise OllamaError(
            f"Can't reach Ollama at {host}. Is `ollama serve` running?"
        ) from e


def list_models(host: str) -> list[str]:
    _check_up(host)
    r = httpx.get(f"{host}/api/tags", timeout=10.0)
    r.raise_for_status()
    return [m["name"] for m in r.json().get("models", [])]


def stream_chat(
    host: str,
    model: str,
    user: str,
    system: str | None = None,
    read_timeout: float | None = None,
) -> Iterator[str]:
    """Yield content chunks from /api/chat as they arrive."""
    _check_up(host)
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})

    timeout = httpx.Timeout(connect=10.0, read=read_timeout, write=30.0, pool=10.0)
    payload = {"model": model, "messages": messages, "stream": True}

    try:
        with httpx.stream("POST", f"{host}/api/chat", json=payload, timeout=timeout) as r:
            if r.status_code == 404:
                raise OllamaError(
                    f"Model '{model}' not found. Run `aicli setup` to create the profiles."
                )
            r.raise_for_status()
            for line in r.iter_lines():
                if not line:
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise OllamaError(chunk["error"])
                msg = chunk.get("message", {})
                if msg.get("content"):
                    yield msg["content"]
                if chunk.get("done"):
                    return
    except httpx.ReadTimeout as e:
        raise OllamaError("Model timed out. Try --fast for the 3B model.") from e
