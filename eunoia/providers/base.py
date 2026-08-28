"""Provider-neutral types and the parsing helpers every backend shares.

Eunoia's internal message history is OpenAI/Ollama-shaped:

    {"role": "user"|"assistant"|"system", "content": str}
    {"role": "assistant", "content": str, "tool_calls": [{"id", "function": {...}}]}
    {"role": "tool", "name": str, "tool_call_id": str, "content": str}

Each provider translates that into its own wire format and translates the
reply back into a `Reply`. Nothing above this layer knows which backend ran.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(RuntimeError):
    """Anything that stopped a turn: transport, auth, bad model, timeout."""


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)
    id: str = ""          # providers that link results to calls need this


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    eval_tokens: int = 0


class Provider(Protocol):
    """What every backend must implement."""

    name: str

    async def chat(
        self,
        model: str,
        messages: list[dict],
        tools: list[dict] | None = None,
        known_tools: set[str] | None = None,
        on_token=None,
        num_ctx: int = 16384,
        timeout: float = 600.0,
    ) -> Reply: ...


# --------------------------------------------------------------- tool schemas
def openai_schema(tool: dict) -> dict:
    """Eunoia builds OpenAI-shaped schemas already; pass them through."""
    return tool


def anthropic_schema(tool: dict) -> dict:
    """OpenAI shape -> Anthropic shape (input_schema, flattened)."""
    fn = tool.get("function", tool)
    return {
        "name": fn["name"],
        "description": fn.get("description", ""),
        "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
    }


# ------------------------------------------------------- content-embedded calls
_TAG_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_FENCE_RE = re.compile(r"```(?:json|tool_code)?\s*(\{.*?\})\s*```", re.S)


def _iter_json_objects(text: str):
    """Yield top-level {...} spans, brace-balanced and string-aware."""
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


def _safe_load(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def as_call(obj: Any) -> ToolCall | None:
    """Coerce a decoded JSON object into a ToolCall if it looks like one."""
    if not isinstance(obj, dict):
        return None
    fn = obj.get("function") if isinstance(obj.get("function"), dict) else obj
    name = fn.get("name")
    if not isinstance(name, str) or not name:
        return None
    args = fn.get("arguments", fn.get("input", fn.get("parameters", {})))
    if isinstance(args, str):
        args = _safe_load(args) or {}
    if not isinstance(args, dict):
        args = {}
    args.pop("index", None)
    return ToolCall(name=name, args=args, id=str(obj.get("id", "")))


def parse_content_tool_calls(content: str, known: set[str]) -> tuple[str, list[ToolCall]]:
    """Extract tool calls a model wrote into its prose instead of the tool
    channel. Only names in `known` count, so ordinary JSON in an answer is
    never mistaken for a call."""
    if not content or "{" not in content:
        return content, []

    calls: list[ToolCall] = []
    spans: list[tuple[int, int]] = []

    for regex in (_TAG_RE, _FENCE_RE):
        for m in regex.finditer(content):
            call = as_call(_safe_load(m.group(1)))
            if call and call.name in known:
                calls.append(call)
                spans.append(m.span())

    if not calls:
        for raw in _iter_json_objects(content):
            call = as_call(_safe_load(raw))
            if call and call.name in known:
                calls.append(call)
                idx = content.find(raw)
                spans.append((idx, idx + len(raw)))

    prose = content
    for start, end in sorted(spans, reverse=True):
        prose = prose[:start] + prose[end:]
    return prose.strip(), calls


def strip_json_noise(text: str) -> str:
    """Drop standalone JSON objects from prose - small models sometimes answer
    a greeting with a null tool call like {"name": "None", "parameters": {}}."""
    out = text or ""
    for raw in list(_iter_json_objects(out)):
        out = out.replace(raw, "", 1)
    return out.replace("```json", "").replace("```", "").strip()


def is_degenerate(text: str) -> bool:
    """True if `text` carries no actual prose for the user."""
    return not strip_json_noise(text)


class TokenGate:
    """Streams prose to the UI but holds back anything that starts looking
    like an embedded tool call, so raw JSON never reaches the screen."""

    MARKS = ("{", "<tool_call", "```json", "```tool")

    def __init__(self, sink) -> None:
        self.sink = sink
        self.open = True

    def feed(self, piece: str) -> None:
        if self.sink is None or not self.open:
            return
        cut = min((i for i in (piece.find(m) for m in self.MARKS) if i != -1), default=-1)
        if cut == -1:
            self.sink(piece)
            return
        if cut:
            self.sink(piece[:cut])
        self.open = False
