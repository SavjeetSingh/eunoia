"""Modal asking the user to approve a mutating tool call."""
from __future__ import annotations

from rich.syntax import Syntax
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from ..palette import P
from ..theme import gradient_text
from ..tools.base import Tool

LANG = {".py": "python", ".js": "javascript", ".ts": "typescript", ".json": "json",
        ".md": "markdown", ".html": "html", ".css": "css", ".toml": "toml",
        ".sh": "bash", ".yml": "yaml", ".yaml": "yaml"}


class ApprovalScreen(ModalScreen[bool]):
    """Returns True if the user approves the call."""

    BINDINGS = [
        Binding("y,enter", "approve", "Approve", show=False),
        Binding("n,escape", "deny", "Deny", show=False),
    ]

    DEFAULT_CSS = """
    ApprovalScreen { align: center middle; background: $background 60%; }
    #card {
        width: 82; max-height: 80%; padding: 1 2;
        background: $surface; border: round $primary;
    }
    #title { height: auto; padding-bottom: 1; }
    #detail { height: auto; max-height: 20; padding: 0 0 1 0; }
    #row { height: auto; align-horizontal: right; }
    Button { margin-left: 2; min-width: 14; }
    #ok { background: $primary; color: $text; }
    #no { background: $panel; color: $foreground; }
    """

    def __init__(self, tool: Tool, args: dict, plan: str = "") -> None:
        super().__init__()
        self.tool = tool
        self.args = args or {}
        self.plan = plan

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="card"):
            yield Static(self._title(), id="title")
            yield Static(self._detail(), id="detail")
            with Horizontal(id="row"):
                yield Button("Deny  (n)", id="no")
                yield Button("Approve  (y)", id="ok", variant="primary")

    def _title(self) -> Text:
        t = Text()
        t.append_text(gradient_text("◆ eunoia wants to ", bold=True))
        t.append(self.tool.name, style=f"{P.pink} bold")
        t.append("\n")
        t.append(self.tool.description, style=f"{P.dim}")
        return t

    def _detail(self):
        name = self.tool.name
        # When the tool can resolve what it would actually affect, that is
        # what the user should be approving - not the raw arguments.
        if self.plan:
            t = Text()
            t.append(self.plan, style=f"{P.amber}" if "FORCE" in self.plan
                                or "REFUSED" in self.plan else f"{P.ink}")
            return t
        if name == "run_command":
            return Syntax(str(self.args.get("command", "")), "bash",
                          theme="ansi_dark", word_wrap=True)
        if name == "write_file":
            path = str(self.args.get("path", ""))
            lang = LANG.get("." + path.rsplit(".", 1)[-1], "text") if "." in path else "text"
            body = str(self.args.get("content", ""))
            if len(body) > 3000:
                body = body[:3000] + "\n… (truncated)"
            head = Text(f"{path}\n", style=f"{P.teal}")
            syn = Syntax(body, lang, theme="ansi_dark", line_numbers=True, word_wrap=True)
            return _stack(head, syn)
        if name == "edit_file":
            find = str(self.args.get("find", ""))
            repl = str(self.args.get("replace", ""))
            t = Text()
            t.append(f"{self.args.get('path', '')}\n\n", style=f"{P.teal}")
            for ln in find.splitlines():
                t.append(f"- {ln}\n", style=f"{P.rose}")
            for ln in repl.splitlines():
                t.append(f"+ {ln}\n", style=f"{P.teal}")
            return t
        if name == "git_commit":
            t = Text()
            t.append("commit message\n\n", style=f"{P.teal}")
            t.append(str(self.args.get("message", "")), style=f"{P.ink}")
            if self.args.get("add_all"):
                t.append("\n\nstages all changes first (git add -A)", style=f"{P.amber}")
            return t
        t = Text()
        for k, v in self.args.items():
            t.append(f"{k}: ", style=f"{P.violet}")
            t.append(f"{v}\n", style=f"{P.ink}")
        return t

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "ok")

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_deny(self) -> None:
        self.dismiss(False)


def _stack(*renderables):
    from rich.console import Group
    return Group(*renderables)
