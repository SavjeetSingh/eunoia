"""Eunoia — the Textual app."""
from __future__ import annotations

import asyncio
import re

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Footer, Input, Static
from textual.worker import Worker

from . import graph, session, slash, tools
from .agent import Agent
from .complete import Completer
from .config import GRADIENT, MODE_LABELS, MODES, PERSONAS, Settings, load
from .llm import LLMError, check_host, preload
from .theme import gradient_text
from .tools.base import Tool
from .widgets import (
    AgentMessage,
    ApprovalScreen,
    Banner,
    SystemNote,
    Thinking,
    ToolCard,
    UserMessage,
)

MENTION = re.compile(r"@([\w./\\-]+)")


class StatusBar(Static):
    """Bottom line: cwd · mode · persona, with a shimmering separator."""

    def __init__(self, settings: Settings, agent=None) -> None:
        super().__init__(id="statusbar")
        self.s = settings
        self.agent = agent
        self._offset = 0.0

    def on_mount(self) -> None:
        self.set_interval(1 / 12, self._tick)

    def _tick(self) -> None:
        self._offset = (self._offset - 0.01) % 1.0
        self.refresh()

    def render(self) -> Text:
        mode_colour = {"readonly": "#5EEAD4", "confirm": "#A78BFA", "auto": "#F59E0B"}
        t = Text()
        t.append("▏", style=GRADIENT[2])
        t.append(f" {self.s.cwd.name} ", style="#5B6478")
        t.append("·", style="#2A3142")
        t.append(f" {MODE_LABELS[self.s.mode]} ", style=mode_colour[self.s.mode])
        t.append("·", style="#2A3142")
        t.append(f" {self.s.persona} ", style="#7C8698")
        t.append("·", style="#2A3142")
        t.append(f" {self.s.model}", style="#3A4152")

        used = getattr(self.agent, "last_tokens", 0)
        if used:
            frac = used / max(self.s.num_ctx, 1)
            colour = "#F87171" if frac > 0.9 else "#F59E0B" if frac > 0.7 else "#3A4152"
            t.append("  ", style="#2A3142")
            t.append(f"ctx {used}/{self.s.num_ctx}", style=colour)
        return t


class Rule(Static):
    """A thin shimmering gradient rule above the composer."""

    def __init__(self) -> None:
        super().__init__(id="rule")
        self._offset = 0.0

    def on_mount(self) -> None:
        self.set_interval(1 / 15, self._tick)

    def _tick(self) -> None:
        self._offset = (self._offset - 0.008) % 1.0
        self.refresh()

    def render(self) -> Text:
        width = max(self.size.width, 10)
        return gradient_text("─" * width, offset=self._offset)


class Eunoia(App[None]):
    CSS_PATH = "app.tcss"
    TITLE = "Eunoia"

    BINDINGS = [
        Binding("ctrl+c", "quit", "quit"),
        Binding("ctrl+l", "clear", "clear"),
        Binding("ctrl+r", "cycle_mode", "mode"),
        Binding("ctrl+t", "show_tools", "tools"),
        Binding("ctrl+z", "undo", "undo"),
        Binding("tab", "complete", "complete", show=False, priority=True),
        Binding("escape", "interrupt", "stop", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.settings: Settings = load()
        self.agent = Agent(self.settings)
        self.agent.approver = self._approve
        self._busy = False
        self._turn: Worker | None = None
        self.completer = Completer(self.settings.cwd)
        self._picks: list[str] = []   # current @completion candidates

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        with VerticalScroll(id="body"):
            yield Banner()
        yield Rule()
        yield Static("", id="hint")
        yield Thinking()
        yield Input(placeholder="ask anything   ·   /help for commands   ·   @file to attach",
                    id="composer")
        yield StatusBar(self.settings, self.agent)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one(Input).focus()
        try:
            check_host(self.settings.host)
        except LLMError as e:
            self._note(str(e), "error")
        self._note(f"working in {self.settings.cwd}", "info")
        self._refresh_graph()
        self._warm_up()

        if recent := session.listing(self.settings.cwd, limit=1):
            s = recent[0]
            self._note(f"last session {s.age}: {s.title}   ·   /resume to continue",
                       "info")

    @work(exclusive=False)
    async def _warm_up(self) -> None:
        await preload(self.settings.host, self.settings.model, self.settings.num_ctx)

    # ------------------------------------------------------------------ helpers
    @property
    def body(self) -> VerticalScroll:
        return self.query_one("#body", VerticalScroll)

    def _mount(self, widget) -> None:
        self.body.mount(widget)
        self.body.scroll_end(animate=False)

    def _note(self, text: str, tone: str = "info") -> None:
        self._mount(SystemNote(text, tone))

    def _set_busy(self, busy: bool, label: str = "thinking") -> None:
        self._busy = busy
        spinner = self.query_one(Thinking)
        inp = self.query_one(Input)
        if busy:
            spinner.start(label)
            inp.placeholder = "esc to interrupt"
        else:
            spinner.stop()
            inp.placeholder = "ask anything   ·   /help for commands   ·   @file to attach"

    # ------------------------------------------------------------------- input
    def on_input_changed(self, event: Input.Changed) -> None:
        value = event.value
        hint = self.query_one("#hint", Static)
        self._picks = []

        pending = self.completer.pending(value)
        if pending is not None:
            self._picks = self.completer.matches(pending)
            if self._picks:
                t = Text("  ", style="#3A4152")
                t.append(self._picks[0], style="#5EEAD4")
                for rel in self._picks[1:5]:
                    t.append("   " + rel, style="#3A4152")
                t.append("    tab", style="#2A3142")
                hint.update(t)
            else:
                hint.update(Text(f"  no file matches @{pending}", style="#3A4152"))
        elif value.startswith("/"):
            matches = slash.suggestions(value.split(" ")[0])
            hint.update(Text("  " + "  ".join(matches[:8]), style="#3A4152"))
        else:
            hint.update("")

    def action_complete(self) -> None:
        """Tab: accept the top @file suggestion."""
        if not self._picks:
            return
        inp = self.query_one(Input)
        inp.value = self.completer.apply(inp.value, self._picks[0])
        inp.cursor_position = len(inp.value)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text or self._busy:
            return
        event.input.value = ""
        self.query_one("#hint", Static).update("")

        if text.startswith("/"):
            await self._slash(text)
            return
        self._start_turn(text)

    # ----------------------------------------------------------------- slash
    async def _slash(self, text: str) -> None:
        cmd, arg = slash.split(text)

        if cmd in ("quit", "exit", "q"):
            self.exit()
        elif cmd == "help" or cmd == "":
            self._note(slash.help_text(), "info")
        elif cmd == "clear":
            self.action_clear()
        elif cmd == "tools":
            self.action_show_tools()
        elif cmd == "graph":
            self._graph_command()
        elif cmd == "mode":
            self._set_mode(arg)
        elif cmd == "model":
            self._set_persona(arg)
        elif cmd == "run":
            if not arg:
                self._note("usage: /run <command>", "warn")
            else:
                self._run_direct(arg)
        elif cmd == "undo":
            self.action_undo()
        elif cmd == "sessions":
            self._list_sessions()
        elif cmd == "resume":
            self._resume(arg or None)
        elif cmd == "compact":
            self._compact_now()
        elif cmd in slash.PROMPTS:
            self._mount(UserMessage(f"/{cmd} {arg}".strip()))
            self._start_turn(slash.PROMPTS[cmd] + (f"\n\nExtra instruction: {arg}" if arg else ""),
                             echo=False)
        else:
            self._note(f"unknown command /{cmd} — try /help", "warn")

    def _set_mode(self, arg: str) -> None:
        if arg not in MODES:
            self._note(f"mode must be one of: {', '.join(MODES)}", "warn")
            return
        self.settings.mode = arg
        self.query_one(StatusBar).refresh()
        self._note(f"mode → {MODE_LABELS[arg]}", "good")

    def _set_persona(self, arg: str) -> None:
        if arg not in PERSONAS:
            self._note(f"persona must be one of: {', '.join(PERSONAS)}", "warn")
            return
        self.settings.persona = arg
        self.query_one(StatusBar).refresh()
        note = "tools enabled" if arg == "agent" else "plain chat, no tools"
        self._note(f"persona → {arg} ({self.settings.model}, {note})", "good")

    # ------------------------------------------------------------------ turns
    def _expand_mentions(self, text: str) -> str:
        """Inline @file references so the model sees the content directly."""
        extras: list[str] = []
        for name in MENTION.findall(text):
            p = (self.settings.cwd / name).resolve()
            if p.is_file():
                try:
                    body = p.read_text(encoding="utf-8", errors="replace")[:40_000]
                    extras.append(f"### {name}\n```\n{body}\n```")
                except OSError:
                    pass
        return text + ("\n\n" + "\n\n".join(extras) if extras else "")

    def _start_turn(self, prompt: str, echo: bool = True) -> None:
        if echo:
            self._mount(UserMessage(prompt))
        # Must be a Textual worker: the approval modal uses push_screen_wait,
        # which requires an active worker context.
        self._turn = self.run_worker(
            self._drive(self._expand_mentions(prompt)),
            name="turn", exclusive=True,
        )

    async def _drive(self, prompt: str) -> None:
        self._set_busy(True)
        bubble: AgentMessage | None = None
        pending: ToolCard | None = None

        try:
            async for ev in self.agent.run(prompt):
                if ev.phase == "thinking":
                    self.query_one(Thinking).label("thinking")

                elif ev.phase == "token":
                    if bubble is None:
                        bubble = AgentMessage(self.settings.model)
                        self._mount(bubble)
                    bubble.append(ev.text)
                    self.body.scroll_end(animate=False)

                elif ev.phase == "tool_request":
                    self.query_one(Thinking).label(ev.tool.replace("_", " "))
                    pending = ToolCard(ev.tool, ev.args or {})
                    self._mount(pending)

                elif ev.phase == "tool_result":
                    if pending is not None:
                        pending.finish(ev.text, ev.ok, declined=ev.declined)
                        pending = None
                    # Close the current bubble so the next round of prose is
                    # mounted *below* this card rather than rewriting above it.
                    if bubble is not None:
                        if bubble.has_prose:
                            bubble.complete()
                        else:
                            bubble.remove()   # the model only emitted a tool call
                        bubble = None
                    self.body.scroll_end(animate=False)

                elif ev.phase == "answer":
                    if bubble is None:
                        bubble = AgentMessage(self.settings.model)
                        self._mount(bubble)
                    bubble.complete(ev.text)
                    self.body.scroll_end(animate=False)

                elif ev.phase == "compacting":
                    self.query_one(Thinking).label("compacting context")

                elif ev.phase == "compacted":
                    self._note("context was filling up, so earlier turns are now "
                               "a summary:\n  " + ev.text, "info")

                elif ev.phase == "error":
                    self._note(ev.text, "error")

        except asyncio.CancelledError:
            if bubble is not None:
                bubble.complete()
            self._note("interrupted", "warn")
            raise
        finally:
            if bubble is not None and not bubble.final:
                bubble.complete()
            self._set_busy(False)

    async def _approve(self, tool: Tool, args: dict) -> bool:
        """Called by the agent before any mutating tool in confirm mode."""
        self.query_one(Thinking).stop()
        try:
            return bool(await self.push_screen_wait(ApprovalScreen(tool, args)))
        finally:
            if self._busy:
                self.query_one(Thinking).start("working")

    @work(thread=True, group="graph")
    def _graph_command(self) -> None:
        """/graph rebuilds on demand and reports, where the startup refresh
        stays quiet."""
        cwd = self.settings.cwd
        if not graph.installed():
            self.call_from_thread(
                self._note, "graphify is not installed — pip install graphifyy", "warn")
            return
        self.call_from_thread(self._note, "rebuilding the code graph…", "info")
        ok, out = graph.refresh(cwd)
        self.call_from_thread(self.agent.refresh_briefing)
        if not ok:
            self.call_from_thread(self._note, out or "graph rebuild failed", "warn")
            return
        self.call_from_thread(
            self._note, graph.digest(cwd) or "the graph is empty", "good")

    @work(thread=True, group="graph")
    def _refresh_graph(self) -> None:
        """Keep the code graph current in the background.

        Pure AST extraction - no model, no network - and a silent no-op when
        nothing moved, so it runs on every start rather than waiting to be
        asked. Only the first build is worth announcing.
        """
        cwd = self.settings.cwd
        if not self.settings.graph or not graph.installed():
            return
        first = not graph.built(cwd)
        if first:
            self.call_from_thread(self._note, "mapping the project…", "info")
        ok, out = graph.refresh(cwd)
        # The briefing is cached on first use; drop it so the next turn sees
        # whatever the rebuild found.
        self.call_from_thread(self.agent.refresh_briefing)
        if not ok:
            tail = out.strip().splitlines()[-1] if out.strip() else "unknown error"
            self.call_from_thread(self._note, f"code graph not updated — {tail}", "warn")
        elif first and (d := graph.digest(cwd)):
            self.call_from_thread(self._note, d, "good")

    @work(thread=True)
    def _run_direct(self, command: str) -> None:
        """/run executes immediately without involving the model."""
        card = ToolCard("run_command", {"command": command})
        self.call_from_thread(self._mount, card)
        result = tools.run("run_command", self.settings.cwd, {"command": command})
        self.call_from_thread(card.finish, result.output, result.ok)

    # ---------------------------------------------------------------- actions
    def action_clear(self) -> None:
        self.agent.reset()
        self.body.remove_children()
        self._mount(Banner())
        self._note("conversation cleared", "good")

    def action_cycle_mode(self) -> None:
        nxt = MODES[(MODES.index(self.settings.mode) + 1) % len(MODES)]
        self._set_mode(nxt)

    def action_show_tools(self) -> None:
        readonly = self.settings.mode == "readonly"
        rows = []
        for name, t in tools.REGISTRY.items():
            mark = "·" if not t.writes else ("✗" if readonly else "!")
            rows.append(f"  {mark} {name:<13} {t.description[:70]}")
        legend = "  · read   ! needs approval   ✗ blocked in read-only"
        self._note("tools\n" + "\n".join(rows) + "\n" + legend, "info")

    # ------------------------------------------------------- undo & sessions
    def action_undo(self) -> None:
        result = self.agent.checkpoints.undo()
        if result is None:
            self._note("nothing to undo — no file changes this session", "warn")
            return
        cp, done = result
        self._note("undid " + cp.label + "\n  " + "\n  ".join(done), "good")
        self.completer._at = 0.0        # the file list may have changed

    def _list_sessions(self) -> None:
        rows = session.listing(self.settings.cwd)
        if not rows:
            self._note("no saved sessions in this project yet", "info")
            return
        lines = [
            f"  {s.sid}  {s.age:>9}  {s.turns:>3} turn(s)  {s.title}"
            for s in rows
        ]
        self._note("sessions\n" + "\n".join(lines)
                   + "\n\n  /resume <id>   or   /resume for the most recent", "info")

    def _resume(self, sid: str | None) -> None:
        loaded = session.load(self.settings.cwd, sid)
        if loaded is None:
            self._note(f"no session found{f' with id {sid}' if sid else ''}", "warn")
            return
        history, notes, real_id = loaded
        self.agent.adopt(history, notes, real_id)

        self.body.remove_children()
        self._mount(Banner())
        self._note(f"resumed session {real_id}", "good")
        self._replay(history, notes)

    def _replay(self, history: list[dict], notes: list[str]) -> None:
        """Re-draw a loaded conversation so it reads like it never stopped."""
        if notes:
            self._note("earlier turns, summarised:\n  "
                       + "\n  ".join(notes[-2:]), "info")
        for m in history:
            role = m.get("role")
            content = str(m.get("content") or "").strip()
            if role == "user":
                self._mount(UserMessage(content))
            elif role == "assistant" and content:
                bubble = AgentMessage(self.settings.model)
                self._mount(bubble)
                bubble.complete(content)
            elif role == "tool":
                card = ToolCard(str(m.get("name", "tool")), {})
                self._mount(card)
                card.finish(content, True)

    @work(exclusive=True)
    async def _compact_now(self) -> None:
        from . import compact as _compact
        if not self.agent.history:
            self._note("nothing to compact yet", "info")
            return
        self._set_busy(True, "compacting")
        try:
            result = await _compact.compact(
                self.settings.host, self.settings.model,
                self.agent.history, self.settings.num_ctx,
            )
            if result is None:
                self._note("not enough history to compact", "info")
                return
            self.agent.history, note = result
            self.agent.notes.append(note)
            self._note("compacted earlier turns:\n  " + note, "good")
        except LLMError as e:
            self._note(str(e), "error")
        finally:
            self._set_busy(False)

    def action_interrupt(self) -> None:
        if self._turn is not None and not self._turn.is_finished:
            self._turn.cancel()

    def action_quit(self) -> None:
        self.exit()


def main() -> None:
    Eunoia().run()


if __name__ == "__main__":
    main()
