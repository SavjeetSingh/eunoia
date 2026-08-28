"""Interactive model picker: type to filter, arrows to move, enter to switch."""
from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ..palette import P
from ..catalog import Catalog, Entry, full, quick
from ..theme import gradient_text


class ModelPicker(ModalScreen[str | None]):
    """Returns the chosen model string, or None if dismissed."""

    BINDINGS = [
        Binding("escape", "cancel", "cancel", show=False),
        Binding("down", "next", "next", show=False, priority=True),
        Binding("up", "prev", "previous", show=False, priority=True),
        Binding("enter", "choose", "choose", show=False, priority=True),
    ]

    DEFAULT_CSS = """
    ModelPicker { align: center middle; background: $background 70%; }
    #frame {
        width: 96; height: 32; padding: 1 2;
        background: $surface; border: round $primary;
    }
    #title  { height: 1; }
    #filter {
        margin: 1 0 0 0; background: $background;
        border: round $border; color: $text;
    }
    #filter:focus { border: round $primary; }
    #list {
        height: 1fr; margin: 1 0 0 0;
        background: $surface; border: none;
        scrollbar-size-vertical: 1; scrollbar-color: $scrollbar;
    }
    #list > .option-list--option-highlighted {
        background: $panel; color: $accent;
    }
    #foot { height: 1; color: $text-disabled; }
    """

    def __init__(self, current: str) -> None:
        super().__init__()
        self.current = current
        self.catalog: Catalog = Catalog()
        self.shown: list[Entry] = []
        self._loaded_remote = False

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        with Vertical(id="frame"):
            yield Static(self._title(), id="title")
            yield Input(placeholder="type to filter — provider, name, or 'free'",
                        id="filter")
            yield OptionList(id="list")
            yield Static("", id="foot")

    def on_mount(self) -> None:
        # Local models and known-good suggestions render instantly; the full
        # remote listing arrives behind it.
        self.catalog = quick(self.current)
        self._populate("")
        self.query_one("#filter", Input).focus()
        self._load_remote()

    def _title(self) -> Text:
        t = gradient_text("◆ choose a model", bold=True)
        t.append(f"    now: {self.current}", style=f"{P.dim}")
        return t

    # ------------------------------------------------------------------ loading
    @work(thread=True, exclusive=True)
    def _load_remote(self) -> None:
        try:
            cat = full(self.current)
        except Exception as e:
            # Never swallow this silently: a failure here is why the list
            # would otherwise sit at the local models forever.
            cat = self.catalog
            cat.errors["catalog"] = f"{type(e).__name__}: {e}"
        self._loaded_remote = True
        # call_from_thread lives on App, not on Screen or Widget.
        self.app.call_from_thread(self._merge, cat)

    def _merge(self, cat: Catalog) -> None:
        self.catalog = cat
        self._populate(self.query_one("#filter", Input).value)

    # ----------------------------------------------------------------- rendering
    def _populate(self, needle: str) -> None:
        entries = [e for e in self.catalog.sorted_for(self.current)
                   if e.matches(needle)]
        self.shown = entries

        options = [Option(self._row(e), id=str(i)) for i, e in enumerate(entries)]
        lst = self.query_one("#list", OptionList)
        lst.clear_options()
        if options:
            lst.add_options(options)
            lst.highlighted = 0
        self._foot(len(entries))

    def _row(self, e: Entry) -> Text:
        t = Text()
        if e.spec == self.current:
            t.append("● ", style=f"{P.teal}")
        elif not e.ready:
            t.append("○ ", style=f"{P.faint}")
        else:
            t.append("  ")

        t.append(f"{e.provider:<11}", style=f"{P.dim}")
        name_style = f"{P.faint}" if not e.ready else (
            f"{P.pink}" if e.spec == self.current else f"{P.ink}")
        t.append(f"{e.model[:44]:<45}", style=name_style)

        if e.note:
            t.append(e.note, style=f"{P.teal}" if "8/8" in e.note else f"{P.dim}")
        elif not e.ready:
            t.append("no API key", style=f"{P.faint}")
        elif e.free:
            t.append("free", style=f"{P.dim}")
        return t

    def _foot(self, count: int) -> None:
        bits = [f"{count} model(s)"]
        if not self._loaded_remote:
            bits.append("loading remote lists…")
        for name, err in list(self.catalog.errors.items())[:1]:
            bits.append(f"{name}: {err[:40]}")
        bits.append("↑↓ move · enter choose · esc cancel")
        self.query_one("#foot", Static).update(
            Text("  " + "   ·   ".join(bits), style=f"{P.faint}"))

    # ------------------------------------------------------------------ actions
    def on_input_changed(self, event: Input.Changed) -> None:
        self._populate(event.value)

    def _move(self, delta: int) -> None:
        lst = self.query_one("#list", OptionList)
        if not self.shown:
            return
        cur = lst.highlighted or 0
        lst.highlighted = max(0, min(len(self.shown) - 1, cur + delta))

    def action_next(self) -> None:
        self._move(1)

    def action_prev(self) -> None:
        self._move(-1)

    def action_choose(self) -> None:
        lst = self.query_one("#list", OptionList)
        idx = lst.highlighted
        if idx is None or not self.shown:
            self.dismiss(None)
            return
        self.dismiss(self.shown[idx].spec)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if self.shown and event.option_index < len(self.shown):
            self.dismiss(self.shown[event.option_index].spec)
