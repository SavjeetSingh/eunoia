"""History compaction.

A long session fills the context window and Ollama then drops the oldest
messages silently - including the system prompt. Rather than let that happen,
we summarise the older half of the conversation into a short note and keep
only recent turns verbatim.
"""
from __future__ import annotations

from .llm import chat

# Compact once the prompt crosses this share of the window.
THRESHOLD = 0.70
# Turns kept word-for-word after a compaction.
KEEP_RECENT = 6
# A tool result this long is replaced by a stub once it is no longer recent.
TOOL_STUB_AT = 400

PROMPT = """Summarise this portion of a coding session so it can replace the
full transcript. Capture only what still matters going forward:

- what the user asked for and any decisions they made
- what was discovered about the codebase (files, values, causes) with paths
- what was changed, and what is still outstanding

Be specific and terse - names, paths and values, not narrative. No preamble.
If nothing of lasting value happened, reply with one short line saying so."""


def should_compact(prompt_tokens: int, num_ctx: int) -> bool:
    return num_ctx > 0 and prompt_tokens >= num_ctx * THRESHOLD


def _render(messages: list[dict]) -> str:
    """Flatten messages into something the model can summarise."""
    lines: list[str] = []
    for m in messages:
        role = m.get("role", "?")
        content = str(m.get("content", "")).strip()
        if role == "tool":
            name = m.get("name", "tool")
            if len(content) > TOOL_STUB_AT:
                content = content[:TOOL_STUB_AT] + " …(truncated)"
            lines.append(f"[{name} returned] {content}")
        elif role == "assistant":
            calls = m.get("tool_calls") or []
            if calls:
                names = ", ".join(c.get("function", {}).get("name", "?") for c in calls)
                lines.append(f"[assistant called {names}]")
            if content:
                lines.append(f"assistant: {content}")
        elif role == "user":
            lines.append(f"user: {content}")
    return "\n".join(lines)


def split(history: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split into (old, recent). The boundary lands on a user turn so a
    tool call is never separated from the result that answers it."""
    user_idx = [i for i, m in enumerate(history) if m.get("role") == "user"]
    if len(user_idx) <= KEEP_RECENT:
        return [], history
    cut = user_idx[-KEEP_RECENT]
    return history[:cut], history[cut:]


async def compact(
    host: str, model: str, history: list[dict], num_ctx: int
) -> tuple[list[dict], str] | None:
    """Summarise the older part of `history`.

    Returns (new_history, note) or None if there was nothing worth compacting.
    """
    old, recent = split(history)
    if not old:
        return None

    transcript = _render(old)
    if not transcript.strip():
        return None

    reply = await chat(
        host, model,
        [{"role": "system", "content": PROMPT},
         {"role": "user", "content": transcript}],
        num_ctx=num_ctx,
    )
    note = reply.content.strip()
    if not note:
        return None
    return recent, note


def as_message(notes: list[str]) -> dict | None:
    """Fold accumulated notes into one system message injected after the
    main system prompt."""
    if not notes:
        return None
    body = "\n\n".join(f"- {n}" if len(notes) > 1 else n for n in notes)
    return {
        "role": "system",
        "content": (
            "Earlier in this session (summarised, the full transcript is gone):\n\n"
            f"{body}\n\n"
            "Treat this as your own memory of what happened. If you need detail "
            "it does not contain, look it up again rather than guessing."
        ),
    }
