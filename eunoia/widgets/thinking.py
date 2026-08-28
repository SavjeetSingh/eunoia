"""Animated status line shown while the model works."""
from __future__ import annotations

import time

from rich.text import Text
from textual.widgets import Static

from ..palette import P
from ..theme import dim_ramp, gradient_text

ORB = "◜◠◝◞◡◟"
TRACK = "·········"


class Thinking(Static):
    """A pulsing orb, a travelling highlight, and an elapsed timer."""

    DEFAULT_CSS = """
    Thinking { height: 1; padding: 0 0 0 2; display: none; }
    Thinking.busy { display: block; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._frame = 0
        self._t0 = 0.0
        self._label = "thinking"
        self._timer = None

    def start(self, label: str = "thinking") -> None:
        self._label = label
        self._t0 = time.monotonic()
        self._frame = 0
        self.add_class("busy")
        if self._timer is None:
            self._timer = self.set_interval(1 / 15, self._tick)
        self._timer.resume()

    def stop(self) -> None:
        self.remove_class("busy")
        if self._timer is not None:
            self._timer.pause()

    def label(self, text: str) -> None:
        self._label = text

    def _tick(self) -> None:
        self._frame += 1
        self.refresh()

    def render(self) -> Text:
        orb = ORB[self._frame % len(ORB)]
        lit = self._frame % (len(TRACK) + 6) - 3
        elapsed = time.monotonic() - self._t0

        out = Text()
        grad = P.gradient
        out.append(orb + " ", style=grad[(self._frame // 3) % len(grad)] + " bold")
        out.append_text(gradient_text(self._label, offset=-self._frame / 60))
        out.append(" ")
        out.append_text(dim_ramp(TRACK, lit))
        out.append(f"  {elapsed:4.1f}s", style=f"{P.faint}")
        return out
