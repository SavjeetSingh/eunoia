"""Chat transcript widgets."""
from __future__ import annotations

from rich.console import Group
from rich.markdown import Markdown
from rich.text import Text
from textual.widgets import Static

from ..config import DIM
from ..theme import gradient_text
from ..tools import REGISTRY


class UserMessage(Static):
    DEFAULT_CSS = """
    UserMessage { height: auto; padding: 1 2 0 2; }
    """

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    def render(self) -> Group:
        head = Text("▍ you", style="#7C8698 bold")
        body = Text(self.text, style="#E4E8F0")
        return Group(head, body)


class AgentMessage(Static):
    """Streams tokens in, then re-renders as Markdown when the turn ends."""

    DEFAULT_CSS = """
    AgentMessage { height: auto; padding: 1 2 0 2; }
    """

    def __init__(self, model: str) -> None:
        super().__init__()
        self.model = model
        self.buffer = ""
        self.final = False
        self._pulse = 0.0
        self._timer = None

    def on_mount(self) -> None:
        self._timer = self.set_interval(1 / 20, self._tick)

    def _tick(self) -> None:
        if self.final:
            if self._timer:
                self._timer.stop()
            return
        self._pulse = (self._pulse - 0.02) % 1.0
        self.refresh()

    def append(self, piece: str) -> None:
        self.buffer += piece
        self.refresh()

    @property
    def has_prose(self) -> bool:
        """True if this bubble holds real text, not just leftover fence marks
        from a model that was really only emitting a tool call."""
        return bool(self.buffer.strip().strip("`").strip())

    def complete(self, text: str | None = None) -> None:
        if text is not None and text.strip():
            self.buffer = text
        self.final = True
        self.refresh()

    def render(self) -> Group:
        head = Text()
        head.append_text(gradient_text("◆ eunoia", offset=0 if self.final else self._pulse, bold=True))
        head.append(f"   {self.model}", style="#3A4152")

        if not self.buffer.strip():
            return Group(head)
        body = Markdown(self.buffer) if self.final else Text(self.buffer, style="#C8CEDA")
        return Group(head, body)


class ToolCard(Static):
    """One tool invocation: its call line, then its result once it lands."""

    DEFAULT_CSS = """
    ToolCard {
        height: auto;
        padding: 0 2 0 4;
        margin: 1 0 0 0;
    }
    """

    def __init__(self, name: str, args: dict) -> None:
        super().__init__()
        self.tool_name = name
        self.args = args or {}
        self.result: str | None = None
        self.ok = True
        self.declined = False

    def finish(self, output: str, ok: bool, declined: bool = False) -> None:
        self.result = output
        self.ok = ok
        self.declined = declined
        self.refresh()

    def _signature(self) -> str:
        tool = REGISTRY.get(self.tool_name)
        if tool is not None:
            return tool.preview(self.args)
        return f"{self.tool_name}({', '.join(f'{k}={v}' for k, v in self.args.items())})"

    def render(self) -> Group:
        if self.result is None:
            glyph, colour = "◌", "#8B5CF6"
        elif self.declined:
            glyph, colour = "⊘", "#F59E0B"
        elif self.ok:
            glyph, colour = "●", "#5EEAD4"
        else:
            glyph, colour = "▲", "#F87171"

        line = Text()
        line.append(f"{glyph} ", style=colour + " bold")
        line.append(self._signature(), style="#8892A6")
        rows = [line]

        if self.result:
            preview = self.result.strip().splitlines()
            head = preview[:8]
            for ln in head:
                rows.append(Text("    " + ln[:160], style="#525C70"))
            if len(preview) > 8:
                rows.append(Text(f"    … {len(preview) - 8} more lines", style="#3A4152"))
        return Group(*rows)


class SystemNote(Static):
    """Small dim line for mode switches, errors, and hints."""

    DEFAULT_CSS = """
    SystemNote { height: auto; padding: 1 2 0 2; }
    """

    def __init__(self, text: str, tone: str = "info") -> None:
        super().__init__()
        self.text = text
        self.tone = tone

    def render(self) -> Text:
        colour = {"info": DIM, "warn": "#F59E0B", "error": "#F87171",
                  "good": "#5EEAD4"}.get(self.tone, DIM)
        return Text(f"  {self.text}", style=colour)
