"""Ollama chat with tool-calling, normalised across models.

llama3.1 returns tool calls in `message.tool_calls`. qwen2.5-coder instead
emits a bare JSON object in `message.content`. We accept both, plus the
`<tool_call>` tag form and fenced-JSON form, so any local model can drive
the agent loop.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx


KEEP_ALIVE = "30m"


class LLMError(RuntimeError):
    pass


async def preload(host: str, model: str, num_ctx: int = 8192) -> None:
    """Load the weights before the first message, so the opening turn does not
    pay the cold start. An empty messages list loads without generating."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(180.0)) as c:
            await c.post(f"{host}/api/chat", json={
                "model": model, "messages": [], "stream": False,
                "options": {"num_ctx": num_ctx}, "keep_alive": KEEP_ALIVE,
            })
    except httpx.HTTPError:
        pass                    # a warm-up failure is never worth reporting


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0   # what Ollama actually evaluated
    eval_tokens: int = 0


_TAG_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_FENCE_RE = re.compile(r"```(?:json|tool_code)?\s*(\{.*?\})\s*```", re.S)


def _iter_json_objects(text: str):
    """Yield top-level {...} spans from text, brace-balanced and string-aware."""
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth:
                depth -= 1
                if depth == 0 and start >= 0:
                    yield text[start : i + 1]
                    start = -1


def _as_call(obj: Any) -> ToolCall | None:
    """Coerce a decoded JSON object into a ToolCall if it looks like one."""
    if not isinstance(obj, dict):
        return None
    fn = obj.get("function") if isinstance(obj.get("function"), dict) else obj
    name = fn.get("name")
    if not isinstance(name, str) or not name:
        return None
    args = fn.get("arguments", fn.get("parameters", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    args.pop("index", None)
    return ToolCall(name=name, args=args)


def parse_content_tool_calls(content: str, known: set[str]) -> tuple[str, list[ToolCall]]:
    """Extract tool calls embedded in message content.

    Returns (remaining_prose, calls). Only objects naming a *known* tool are
    taken, so ordinary JSON in an answer is never mistaken for a call.
    """
    if not content or "{" not in content:
        return content, []

    calls: list[ToolCall] = []
    spans: list[tuple[int, int]] = []

    for regex in (_TAG_RE, _FENCE_RE):
        for m in regex.finditer(content):
            call = _as_call(_safe_load(m.group(1)))
            if call and call.name in known:
                calls.append(call)
                spans.append(m.span())

    if not calls:
        for raw in _iter_json_objects(content):
            call = _as_call(_safe_load(raw))
            if call and call.name in known:
                calls.append(call)
                idx = content.find(raw)
                spans.append((idx, idx + len(raw)))

    prose = content
    for start, end in sorted(spans, reverse=True):
        prose = prose[:start] + prose[end:]
    return prose.strip(), calls


def strip_json_noise(text: str) -> str:
    """Drop standalone JSON objects from prose.

    Small models sometimes answer a greeting with a null tool call such as
    `{"name": "None", "parameters": {}}`. That is not an answer, and it is not
    a call we recognise either, so it would otherwise reach the user verbatim.
    """
    out = text or ""
    for raw in list(_iter_json_objects(out)):
        out = out.replace(raw, "", 1)
    return out.replace("```json", "").replace("```", "").strip()


def is_degenerate(text: str) -> bool:
    """True if `text` carries no actual prose for the user."""
    return not strip_json_noise(text)


def _safe_load(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _normalise_native(raw_calls: Any) -> list[ToolCall]:
    out: list[ToolCall] = []
    for rc in raw_calls or []:
        call = _as_call(rc)
        if call:
            out.append(call)
    return out


class _Gate:
    """Streams prose to the UI but holds back anything that starts looking
    like an embedded tool call, so qwen's raw JSON never reaches the screen.
    """

    def __init__(self, sink):
        self.sink = sink
        self.open = True

    # Anything from here on is machinery, not prose.
    MARKS = ("{", "<tool_call", "```json", "```tool")

    def feed(self, piece: str) -> None:
        if self.sink is None or not self.open:
            return
        cut = min(
            (i for i in (piece.find(m) for m in self.MARKS) if i != -1),
            default=-1,
        )
        if cut == -1:
            self.sink(piece)
            return
        if cut:
            self.sink(piece[:cut])
        self.open = False


def check_host(host: str) -> None:
    try:
        httpx.get(f"{host}/api/tags", timeout=3.0)
    except httpx.HTTPError as e:
        raise LLMError(f"Can't reach Ollama at {host}. Is it running?") from e


async def chat(
    host: str,
    model: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    known_tools: set[str] | None = None,
    on_token=None,
    timeout: float = 600.0,
    num_ctx: int = 8192,
) -> Reply:
    """One non-streaming-for-tools / streaming-for-prose turn.

    When `tools` is given we stream anyway and call `on_token` for prose, then
    reconcile any tool calls found in either channel at the end.
    """
    # Without an explicit num_ctx Ollama falls back to 2048 regardless of what
    # the model supports, and silently truncates anything longer - taking the
    # system prompt with it. Always send it.
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "options": {"num_ctx": num_ctx},
        # Hold the weights in memory between turns; without this Ollama
        # unloads after ~5 minutes and every message pays a cold start.
        "keep_alive": KEEP_ALIVE,
    }
    if tools:
        payload["tools"] = tools

    content_parts: list[str] = []
    native: list[Any] = []
    gate = _Gate(on_token if tools else None)
    used = evaluated = 0

    to = httpx.Timeout(connect=10.0, read=timeout, write=60.0, pool=10.0)
    try:
        async with httpx.AsyncClient(timeout=to) as client:
            async with client.stream("POST", f"{host}/api/chat", json=payload) as r:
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
                        content_parts.append(piece)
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

    content = "".join(content_parts)
    calls = _normalise_native(native)
    if not calls and known_tools:
        content, calls = parse_content_tool_calls(content, known_tools)

    return Reply(content=content, tool_calls=calls,
                 prompt_tokens=used, eval_tokens=evaluated)
