"""Boot banner: the wordmark resolves out of noise, then shimmers."""
from __future__ import annotations

import random

from rich.align import Align
from rich.console import Group
from rich.text import Text
from textual.widgets import Static

from ..palette import P
from ..theme import gradient_text

LOGO = [
    "███████ ██    ██ ███    ██  ██████  ██  █████",
    "██      ██    ██ ████   ██ ██    ██ ██ ██   ██",
    "█████   ██    ██ ██ ██  ██ ██    ██ ██ ███████",
    "██      ██    ██ ██  ██ ██ ██    ██ ██ ██   ██",
    "███████  ██████  ██   ████  ██████  ██ ██   ██",
]

NOISE = "▖▗▘▝▚▞░▒▓█·:+*"
TAGLINE = "beautiful thinking, locally"


class Banner(Static):
    """Static wordmark with a resolve-in then continuous shimmer."""

    DEFAULT_CSS = """
    Banner { height: auto; padding: 1 0 0 0; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._offset = 0.0
        self._resolve = 0.0   # 0 = pure noise, 1 = fully readable
        self._timer = None

    def on_mount(self) -> None:
        self._timer = self.set_interval(1 / 24, self._tick)

    def _tick(self) -> None:
        if self._resolve < 1.0:
            self._resolve = min(1.0, self._resolve + 0.055)
        self._offset = (self._offset - 0.012) % 1.0
        self.refresh()

    def render(self):
        rows = []
        for r, line in enumerate(LOGO):
            # Rows resolve top-to-bottom for a cascading reveal.
            row_progress = max(0.0, min(1.0, self._resolve * 1.6 - r * 0.12))
            shown = "".join(
                ch if (ch == " " or random.random() < row_progress) else random.choice(NOISE)
                for ch in line
            )
            rows.append(
                Align.center(
                    gradient_text(shown, offset=self._offset + r * 0.03, bold=True)
                )
            )

        if self._resolve >= 1.0:
            tag = Text(TAGLINE, style=f"{P.dim} italic")
        else:
            n = int(len(TAGLINE) * self._resolve)
            tag = Text(TAGLINE[:n], style=f"{P.dim} italic")
        rows.append(Text())
        rows.append(Align.center(tag))
        return Group(*rows)
