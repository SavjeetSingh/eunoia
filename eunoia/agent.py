"""The agent loop: prompt -> tool calls -> results -> answer.

Emits events as an async generator so the TUI can animate each phase without
knowing anything about Ollama.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, AsyncIterator, Literal

from . import compact, providers, session, tools, tuning, workspace
from .checkpoint import Checkpoints, targets
from .config import Settings
from .llm import LLMError, ToolCall, chat, is_degenerate, strip_json_noise

CORE = """You are Eunoia, a coding agent working in a terminal alongside a
developer. You are talking to them directly.

Here is a map of the workspace you are sitting in. It shows you what exists
and where. It does not show you what anything contains:

{briefing}

Trust it for exactly what it says - the layout, the git state, the README text
quoted in it - and no further. It cannot tell you what is written inside any
file it merely lists.

You have tools for that: read any file, search the contents, run commands,
inspect git, make changes.

The briefing also carries a code graph: every symbol in the project and how
they connect, extracted from the AST. When the question is structural - where
does this live, what calls it, what breaks if I change it - ask the graph
first with graph_query, graph_explain, graph_affected or graph_route. It costs
a fraction of what reading files costs and hands you a file:line to open next.

The question worth asking yourself is whether the answer is about THIS project
or about programming in general. "What does yield do in Python" is general -
you know it, and nothing in this directory changes the answer, so just say it.
"What does this function do", "what is that variable set to", "do the tests
pass" are all about this project - and unless you have actually seen the
evidence this session, you do not know yet, however obvious the answer feels.
A plausible guess at someone's own code is worse than useless to them, and
looking costs one step.

Talk like a person: plain prose, code in fenced blocks, no preamble about what
you are about to do. If a tool fails or the user declines one, say so and
suggest a way forward rather than quietly trying it again."""

MODE_NOTES = {
    "readonly": (
        "\n\nRead-only right now: you can look at anything, but changing files "
        "and running commands is switched off. If the task needs that, say what "
        "you would do and let them decide."
    ),
    "confirm": (
        "\n\nEach change or command you make is shown to the user for approval "
        "before it happens, so make the intent of each one obvious."
    ),
    "auto": "",
}

Phase = Literal["thinking", "token", "tool_request", "tool_result", "answer",
                "error", "done", "compacting", "compacted"]

SEP = "\n\n"          # blank line between prompt sections
_EOS = object()  # sentinel closing the token queue


@dataclass
class Event:
    phase: Phase
    text: str = ""
    tool: str = ""
    args: dict[str, Any] | None = None
    ok: bool = True
    declined: bool = False


class Agent:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.history: list[dict] = []
        self.approver = None  # set by the app: async (tool, args) -> bool
        self._briefing: str | None = None
        self._seen: set[str] = set()   # tool calls already made this turn
        self.last_tokens = 0           # prompt size of the most recent call
        self.notes: list[str] = []     # compaction summaries of older turns
        self.checkpoints = Checkpoints(settings.cwd)
        self.sid: str = session.new_id()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self.history.clear()
        self.notes.clear()
        self._briefing = None   # the project may have moved on since
        self.last_tokens = 0
        self.sid = session.new_id()

    def adopt(self, history: list[dict], notes: list[str], sid: str) -> None:
        """Continue a session loaded from disk."""
        self.history = list(history)
        self.notes = list(notes)
        self.sid = sid
        self._briefing = None   # re-read the project as it is now

    def refresh_briefing(self) -> None:
        """Drop the cached briefing without touching the conversation, so
        the next turn picks up a code graph that finished rebuilding behind
        the session."""
        self._briefing = None

    @property
    def briefing(self) -> str:
        if self._briefing is None:
            self._briefing = workspace.brief(self.s.cwd)
        return self._briefing

    def _system(self) -> dict:
        """Assemble the prompt for whichever model is driving.

        Scaffolding blocks exist to patch failure modes small models have.
        A frontier model does not have them, so it does not get the text -
        instructions aimed at a problem the model lacks are just noise.
        """
        profile = tuning.for_model(self.s.model)
        parts = [CORE.format(briefing=self.briefing)]
        parts.extend(profile.scaffolds)
        if self.s.speaking and tuning.SPEAKING not in parts:
            parts.append(tuning.SPEAKING)
        if note := MODE_NOTES.get(self.s.mode, ""):
            parts.append(note.strip())
        return {"role": "system", "content": SEP.join(parts)}

    def _messages(self) -> list[dict]:
        """System prompt, then any memory of compacted turns, then history."""
        msgs = [self._system()]
        if (memory := compact.as_message(self.notes)) is not None:
            msgs.append(memory)
        return [*msgs, *self.history]

    def _needs_approval(self, name: str) -> bool:
        tool = tools.REGISTRY.get(name)
        if tool is None or not tool.writes:
            return False
        return self.s.mode == "confirm"

    # ------------------------------------------------------------------- loop
    async def run(self, prompt: str) -> AsyncIterator[Event]:
        """Drive one user turn to completion, yielding events as they happen."""
        self.history.append({"role": "user", "content": prompt})
        readonly = self.s.mode == "readonly"
        self._seen.clear()

        # Personas other than `agent` are plain chat profiles with no tools.
        use_tools = self.s.persona == "agent"
        force_prose = False   # set after a degenerate reply, to retry cleanly

        for step in range(tuning.for_model(self.s.model).max_steps):
            offer_tools = use_tools and not force_prose
            local = providers.is_local(self.s.model)
            schemas = tools.schemas(readonly, local) if offer_tools else None
            known = (tools.available(readonly, local)
                     if offer_tools and tuning.for_model(self.s.model).parse_prose_calls
                     else set())
            yield Event("thinking")

            # Bridge the callback-style token stream into this generator so
            # the UI paints tokens as they arrive rather than after the turn.
            q: asyncio.Queue = asyncio.Queue()

            async def drive() -> Any:
                try:
                    return await chat(
                        self.s.model,
                        self._messages(),
                        tools=schemas,
                        known_tools=known,
                        on_token=q.put_nowait,
                        num_ctx=self.s.num_ctx,
                    )
                finally:
                    q.put_nowait(_EOS)

            task = asyncio.create_task(drive())
            while True:
                piece = await q.get()
                if piece is _EOS:
                    break
                yield Event("token", text=piece)

            try:
                reply = await task
            except LLMError as e:
                yield Event("error", text=str(e))
                return

            self.last_tokens = reply.prompt_tokens

            if not reply.tool_calls:
                text = strip_json_noise(reply.content)
                # A reply that is only a stray/empty tool call is not an answer.
                # Ask once more with tools withheld, which forces plain prose.
                if is_degenerate(reply.content) and not force_prose:
                    force_prose = True
                    continue
                self.history.append({"role": "assistant", "content": text})
                yield Event("answer", text=text)
                async for ev in self._settle():
                    yield ev
                yield Event("done")
                return

            # Providers that parse calls out of prose supply no id, but the
            # remote APIs need one to match each result to its call. Assign
            # here so history and dispatch agree on the same value.
            for i, c in enumerate(reply.tool_calls):
                if not c.id:
                    c.id = f"call_{i}"

            # Record the assistant's intent so the model sees its own calls.
            self.history.append({
                "role": "assistant",
                "content": reply.content,
                "tool_calls": [
                    {"id": c.id,
                     "function": {"name": c.name, "arguments": c.args}}
                    for i, c in enumerate(reply.tool_calls)
                ],
            })

            for call in reply.tool_calls:
                async for ev in self._invoke(call):
                    yield ev

        yield Event("error", text="Stopped after the step budget for this model.")

    async def _invoke(self, call: ToolCall) -> AsyncIterator[Event]:
        tool = tools.REGISTRY.get(call.name)

        if tool is None:
            self._record(call.name, f"Unknown tool '{call.name}'.", call.id)
            yield Event("tool_result", tool=call.name, ok=False,
                        text=f"unknown tool '{call.name}'")
            return

        if tool.local_only and not providers.is_local(self.s.model):
            msg = (f"Blocked: {call.name} controls this computer, and "
                   f"{self.s.model} is a remote model. Desktop automation is "
                   f"only available to a model running on this machine.")
            self._record(call.name, msg, call.id)
            yield Event("tool_result", tool=call.name, ok=False, text=msg)
            return

        if self.s.mode == "readonly" and tool.writes:
            msg = f"Blocked: {call.name} is unavailable in read-only mode."
            self._record(call.name, msg, call.id)
            yield Event("tool_result", tool=call.name, ok=False, text=msg)
            return

        # Small models sometimes call the same thing over and over without
        # registering the answer they already have. Re-running it wastes a
        # step and teaches nothing, so refuse and point back at the result.
        key = f"{call.name}:{json.dumps(call.args, sort_keys=True, default=str)}"
        if key in self._seen:
            msg = (
                f"You already ran {call.name} with exactly these arguments this "
                f"turn and its output is above. Answer the user from that result "
                f"instead of calling it again."
            )
            self._record(call.name, msg, call.id)
            yield Event("tool_result", tool=call.name, ok=True,
                        text="already ran this — reusing the earlier result")
            return
        self._seen.add(key)

        yield Event("tool_request", tool=call.name, args=call.args)

        if self._needs_approval(call.name) and self.approver is not None:
            approved = await self.approver(tool, call.args)
            if not approved:
                msg = "The user declined this action. Do not retry it."
                self._record(call.name, msg, call.id)
                yield Event("tool_result", tool=call.name, ok=False,
                            text="declined by user", declined=True)
                return

        # Snapshot anything this call is about to overwrite, so /undo can
        # put it back. Cheap, and the only safety net in a non-git project.
        if tool.writes:
            if paths := targets(call.name, call.args):
                self.checkpoints.take(tool.preview(call.args), paths)

        result = tools.run(call.name, self.s.cwd, call.args,
                           local=providers.is_local(self.s.model))
        self._record(call.name, result.output, call.id)
        yield Event("tool_result", tool=call.name, ok=result.ok, text=result.output)

    def _record(self, name: str, output: str, call_id: str = "") -> None:
        entry = {"role": "tool", "name": name, "content": output}
        if call_id:
            entry["tool_call_id"] = call_id
        self.history.append(entry)

    # --------------------------------------------------------------- end of turn
    async def _settle(self) -> AsyncIterator[Event]:
        """Compact if the window is filling, then persist the session."""
        if compact.should_compact(self.last_tokens, self.s.num_ctx):
            yield Event("compacting")
            try:
                result = await compact.compact(
                    self.s.model, self.history, self.s.num_ctx
                )
            except LLMError:
                result = None       # not worth failing a good turn over
            if result is not None:
                self.history, note = result
                self.notes.append(note)
                yield Event("compacted", text=note)

        try:
            session.save(self.s.cwd, self.sid, self.history, self.notes)
        except OSError:
            pass                    # persistence is a convenience, never fatal
