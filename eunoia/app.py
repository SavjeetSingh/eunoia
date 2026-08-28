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

from . import palette
from .palette import P
from . import graph, session, slash, tools
from .agent import Agent
from .complete import Completer
from . import voice as voicemod
from .config import MODE_LABELS, MODES, PERSONAS, Settings, load
from . import providers
from .llm import LLMError, check_host, list_models, preload
from .theme import gradient_text
from .tools.base import Tool
from .widgets import (
    AgentMessage,
    ApprovalScreen,
    Banner,
    ModelPicker,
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
        mode_colour = {"readonly": f"{P.teal}", "confirm": f"{P.violet}", "auto": f"{P.amber}"}
        t = Text()
        t.append("▏", style=P.gradient[2])
        t.append(f" {self.s.cwd.name} ", style=f"{P.dim}")
        t.append("·", style=f"{P.line}")
        t.append(f" {MODE_LABELS[self.s.mode]} ", style=mode_colour[self.s.mode])
        t.append("·", style=f"{P.line}")
        t.append(f" {self.s.persona} ", style=f"{P.dim}")
        t.append("·", style=f"{P.line}")
        t.append(f" {providers.describe(self.s.model)}", style=f"{P.faint}")
        if providers.is_local(self.s.model):
            t.append("  local", style=f"{P.teal}")
        else:
            t.append("  remote", style=f"{P.amber}")

        used = getattr(self.agent, "last_tokens", 0)
        if used:
            frac = used / max(self.s.num_ctx, 1)
            colour = f"{P.rose}" if frac > 0.9 else f"{P.amber}" if frac > 0.7 else f"{P.faint}"
            t.append("  ", style=f"{P.line}")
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
        Binding("ctrl+g", "talk", "talk"),
        Binding("ctrl+o", "pick_model", "model"),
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
        self.voice_in = False
        self.voice_out = False
        self._listener = None
        self._speaker = None
        self._vocab = None

        # Themes must exist before the stylesheet is parsed, so they are
        # registered here rather than in on_mount.
        for name in ("dark", "light"):
            self.register_theme(palette.textual_theme(palette.PALETTES[name]))
        palette.use(self.settings.theme or "dark")
        self.theme = palette.P.name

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
        self._apply_theme((self.settings.theme or "dark"), announce=False)
        self.query_one(Input).focus()
        try:
            check_host(self.settings.model)
        except LLMError as e:
            self._note(str(e), "error")
        self._note(f"working in {self.settings.cwd}", "info")
        self._refresh_graph()
        self._warm_up()

        # enabled: true/"out" speaks, "in" listens, "on" does both. Listening
        # loads a speech model, so it is not implied by wanting it to talk.
        want = (self.settings.voice or {}).get("enabled")
        if want:
            self._set_voice("out" if want is True else str(want).lower())

        if recent := session.listing(self.settings.cwd, limit=1):
            s = recent[0]
            self._note(f"last session {s.age}: {s.title}   ·   /resume to continue",
                       "info")

    @work(exclusive=False)
    async def _warm_up(self) -> None:
        await preload(self.settings.model, self.settings.num_ctx)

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
                t = Text("  ", style=f"{P.faint}")
                t.append(self._picks[0], style=f"{P.teal}")
                for rel in self._picks[1:5]:
                    t.append("   " + rel, style=f"{P.faint}")
                t.append("    tab", style=f"{P.line}")
                hint.update(t)
            else:
                hint.update(Text(f"  no file matches @{pending}", style=f"{P.faint}"))
        elif value.startswith("/"):
            matches = slash.suggestions(value.split(" ")[0])
            hint.update(Text("  " + "  ".join(matches[:8]), style=f"{P.faint}"))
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
        elif cmd == "providers":
            self._show_providers()
        elif cmd == "keys":
            self._show_keys()
        elif cmd == "tuning":
            self._show_tuning()
        elif cmd == "theme":
            self._apply_theme(arg)
        elif cmd == "voice":
            self._set_voice(arg)
        elif cmd == "models":
            self._list_remote_models(arg or self.settings.model)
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
        """/model takes either a persona name or a full provider:model string."""
        if not arg:
            self.action_pick_model()      # bare /model opens the picker
            return

        if arg in PERSONAS:
            self.settings.persona = arg
            self.query_one(StatusBar).refresh()
            note = "tools enabled" if arg == "agent" else "plain chat, no tools"
            self._note(f"persona → {arg} ({self.settings.model}, {note})", "good")
            self._warm_up()
            return

        # Treat it as a model string and point the current persona at it.
        name, _model = providers.split(arg)
        if name not in providers.known():
            self._note(f"unknown provider '{name}'. known: "
                       f"{', '.join(providers.known())}", "warn")
            return
        # Validate before committing, so the status bar never advertises a
        # model that cannot answer.
        try:
            check_host(arg)
        except LLMError as e:
            self._note(f"staying on {self.settings.model}\n  {e}", "warn")
            return
        self.settings.models[self.settings.persona] = arg
        self.query_one(StatusBar).refresh()
        self._note(f"{self.settings.persona} → {arg}", "good")
        self._warm_up()

    def _show_keys(self) -> None:
        from . import env
        self._note(env.report(self.settings.key_origin), "info")

    def _show_providers(self) -> None:
        rows = []
        for name, label, ready in providers.available():
            mark = "●" if ready else "○"
            rows.append(f"  {mark} {name:<12} {label}")
        self._note(
            "providers\n" + "\n".join(rows)
            + "\n\n  ● ready   ○ needs an API key in the environment"
            + "\n  /model anthropic:claude-opus-5   to switch", "info")

    @work(exclusive=True, thread=True)
    def _list_remote_models(self, spec: str) -> None:
        try:
            names = list_models(spec)
        except LLMError as e:
            self.call_from_thread(self._note, str(e), "error")
            return
        head = names[:40]
        body = "\n".join(f"  {n}" for n in head)
        extra = f"\n  … and {len(names) - len(head)} more" if len(names) > len(head) else ""
        self.call_from_thread(
            self._note, f"{len(names)} model(s)\n{body}{extra}", "info")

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
                    # The screen gets the full answer; the speaker gets the
                    # line the model composed to be said, not the document.
                    shown, spoken = voicemod.split_spoken(ev.text)
                    bubble.complete(shown)
                    if self.voice_out and self._speaker is not None and spoken:
                        self._speaker.say(spoken)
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
            plan = tool.foresee(self.settings.cwd, args)
            return bool(await self.push_screen_wait(
                ApprovalScreen(tool, args, plan)))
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
        local = providers.is_local(self.settings.model)
        rows = []
        for name, t in tools.REGISTRY.items():
            if t.local_only and not local:
                mark = "⌂"
            elif t.writes and readonly:
                mark = "✗"
            elif t.writes:
                mark = "!"
            else:
                mark = "·"
            rows.append(f"  {mark} {name:<15} {t.description[:64]}")
        legend = ("  · read   ! needs approval   ✗ blocked in read-only\n"
                  "  ⌂ this computer only — withheld from remote models")
        head = f"tools   ({self.settings.model} is "
        head += "local)" if local else "remote)"
        self._note(head + "\n" + "\n".join(rows) + "\n" + legend, "info")

    # ------------------------------------------------------- undo & sessions
    @work
    async def action_pick_model(self) -> None:
        """ctrl+o, or /model with no argument: choose from a list."""
        chosen = await self.push_screen_wait(ModelPicker(self.settings.model))
        if not chosen or chosen == self.settings.model:
            return
        self._set_persona(chosen)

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
                self.settings.model, self.agent.history, self.settings.num_ctx,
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

    # ------------------------------------------------------------------ voice
    def _set_voice(self, arg: str) -> None:
        arg = (arg or "").lower().strip()
        ok, why = voicemod.available()

        if arg in ("", "status"):
            state = (f"listening {'on' if self.voice_in else 'off'}, "
                     f"speaking {'on' if self.voice_out else 'off'}")
            extra = "" if ok else f"\n  {why}"
            self._note(f"voice: {state}\n  /voice on|off|in|out   ·   ctrl+g to "
                       f"talk{extra}", "info")
            return

        # Listing must be checked before the "voice <name>" prefix, or
        # /voice voices reads its own suffix as a voice called "s".
        if arg in ("voices", "list"):
            self._pick_tts_voice("")
            return
        if arg.startswith("voice "):
            self._pick_tts_voice(arg[6:].strip())
            return
        if arg == "voice":
            self._pick_tts_voice("")
            return

        if arg in ("off", "none"):
            self.voice_in = self.voice_out = False
            self.settings.speaking = False   # drop the spoken-line scaffold
            if self._speaker is not None:
                self._speaker.silence()
            self._note("voice off", "good")
            return

        if not ok:
            self._note(f"voice unavailable — {why}", "error")
            return

        if arg in ("on", "both"):
            self.voice_in = self.voice_out = True
        elif arg in ("in", "listen", "mic"):
            self.voice_in = True
        elif arg in ("out", "speak", "tts"):
            self.voice_out = True
        else:
            self._note("usage: /voice on|off|in|out", "warn")
            return

        cfg = self.settings.voice or {}
        self.settings.speaking = self.voice_out
        if self.voice_out and self._speaker is None:
            if not voicemod.Speaker.usable():
                self.voice_out = False
                self._note("no text-to-speech engine (pip install pyttsx3)", "warn")
            else:
                self._ensure_speaker()
        if self.voice_in and self._listener is None:
            self._listener = voicemod.Listener(
                model_size=cfg.get("model", voicemod.DEFAULT_MODEL),
                device=cfg.get("device", "cpu"),
            )
            self._build_vocab()
            self._load_whisper()

        self._note(f"voice: listening {'on' if self.voice_in else 'off'}, "
                   f"speaking {'on' if self.voice_out else 'off'}"
                   f"{'   ·   hold ctrl+g to talk' if self.voice_in else ''}", "good")

    def _ensure_speaker(self):
        if self._speaker is None:
            cfg = self.settings.voice or {}
            self._speaker = voicemod.Speaker(
                rate=int(cfg.get("rate", 185)),
                voice=cfg.get("tts_voice") or voicemod.DEFAULT_VOICE,
                speed=float(cfg.get("speed", 1.0)),
            )
        return self._speaker

    @work(thread=True, exclusive=True)
    def _pick_tts_voice(self, name: str) -> None:
        """/voice voice <name> switches and previews; bare lists the options."""
        sp = self._ensure_speaker()
        every = sp.voices()

        if not name:
            us = [v for v in every if v.startswith("af_")]
            uk = [v for v in every if v.startswith("bf_")]
            rest = len(every) - len(us) - len(uk)
            lines = [
                "voices",
                "  female (us)   " + "  ".join(us),
                "  female (uk)   " + "  ".join(uk),
                f"  other         {rest} more",
                "",
                f"  current: {sp.voice}    engine: {sp.engine}",
                "  /voice voice af_bella    switch and hear it",
            ]
            self.call_from_thread(self._note, "\n".join(lines), "info")
            return

        if name not in every:
            close = [v for v in every if name.lower() in v.lower()]
            hint = ("\n  did you mean: " + ", ".join(close[:5])) if close else ""
            self.call_from_thread(self._note, f"no voice called '{name}'{hint}", "warn")
            return

        sp.voice = name
        self.settings.voice = {**(self.settings.voice or {}), "tts_voice": name}
        self.call_from_thread(self._note, f"voice → {name}", "good")
        sp.preview(name, "Hi, I'm Eunoia. This is how I sound from now on.")

    def _build_vocab(self) -> None:
        """Give the transcriber this project's filenames and symbols, so
        dictated code-speak lands on real identifiers."""
        files = self.completer.files()
        symbols: list[str] = []
        try:
            symbols = graph.symbol_names(self.settings.cwd)[:400]
        except Exception:
            pass
        self._vocab = voicemod.Vocabulary(files=files[:800], symbols=symbols)

    @work(thread=True, exclusive=False)
    def _load_whisper(self) -> None:
        """Load the model off the UI thread; it takes a moment the first time."""
        self.call_from_thread(self._note, "loading the speech model…", "info")
        try:
            self._listener.load()
            self.call_from_thread(self._note, "speech model ready — hold ctrl+g "
                                              "to talk", "good")
        except Exception as e:
            self.voice_in = False
            self.call_from_thread(self._note, f"could not load speech model: {e}",
                                  "error")

    def action_talk(self) -> None:
        """ctrl+g toggles recording: press to start, press again to send."""
        if not self.voice_in or self._listener is None:
            self._note("voice input is off — /voice in to enable it", "warn")
            return
        if self._listener.recording:
            self._finish_talking()
        else:
            if self._speaker is not None:
                self._speaker.silence()      # do not record our own voice
            try:
                self._listener.start()
            except Exception as e:
                self._note(f"microphone unavailable: {e}", "error")
                return
            self.query_one(Thinking).start("listening — ctrl+g to send")

    @work(thread=True, exclusive=True)
    def _finish_talking(self) -> None:
        try:
            text = self._listener.stop()
        except Exception as e:
            self.call_from_thread(self._note, f"transcription failed: {e}", "error")
            self.call_from_thread(self.query_one(Thinking).stop)
            return
        self.call_from_thread(self.query_one(Thinking).stop)

        if self._vocab is not None:
            text = self._vocab.repair(text)
        text = text.strip()
        if not text:
            self.call_from_thread(self._note, "heard nothing", "warn")
            return
        # Land it in the composer rather than sending blind, so a misheard
        # word can be fixed before it becomes a command.
        self.call_from_thread(self._put_transcript, text)

    def _put_transcript(self, text: str) -> None:
        inp = self.query_one(Input)
        inp.value = (inp.value + " " + text).strip() if inp.value else text
        inp.cursor_position = len(inp.value)
        inp.focus()

    def _apply_theme(self, name: str, announce: bool = True) -> None:
        name = (name or "").lower().strip()
        if name not in palette.PALETTES:
            if announce:
                self._note(f"theme must be one of: {', '.join(palette.PALETTES)}",
                           "warn")
            return
        pal = palette.use(name)              # widgets read colours from this
        self.theme = pal.name               # Textual repaints the stylesheet
        self.settings.theme = name
        self.refresh(recompose=False, layout=True)
        for w in self.query("*"):
            w.refresh()
        if announce:
            self._note(f"theme → {name}", "good")

    def _show_tuning(self) -> None:
        from . import tuning
        self._note(f"model {self.settings.model}\n{tuning.describe(self.settings.model)}",
                   "info")

    def action_interrupt(self) -> None:
        if self._turn is not None and not self._turn.is_finished:
            self._turn.cancel()

    def action_quit(self) -> None:
        self.exit()


def main() -> None:
    Eunoia().run()


if __name__ == "__main__":
    main()
