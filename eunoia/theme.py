"""Iridescent gradient helpers used by the banner, spinners and rules."""
from __future__ import annotations

from rich.text import Text

from .palette import P


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(c: tuple[float, float, float]) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(v)))) for v in c)


def GRADIENT_now() -> list[str]:
    """The active gradient. A module-level constant would freeze
    at import and stop following theme changes."""
    return P.gradient


def sample(t: float, stops: list[str] | None = None) -> str:
    """Colour at position t in [0,1] along the gradient."""
    stops = stops or P.gradient
    if t <= 0:
        return stops[0]
    if t >= 1:
        return stops[-1]
    span = 1 / (len(stops) - 1)
    i = min(int(t / span), len(stops) - 2)
    local = (t - i * span) / span
    a, b = _hex_to_rgb(stops[i]), _hex_to_rgb(stops[i + 1])
    return _rgb_to_hex(tuple(a[j] + (b[j] - a[j]) * local for j in range(3)))


def gradient_text(
    s: str,
    *,
    offset: float = 0.0,
    bold: bool = False,
    stops: list[str] | None = None,
) -> Text:
    """Colour each character along the gradient. `offset` shifts the ramp,
    which is what makes the shimmer animation move."""
    out = Text()
    n = max(len(s) - 1, 1)
    style_suffix = " bold" if bold else ""
    for i, ch in enumerate(s):
        t = ((i / n) + offset) % 1.0
        out.append(ch, style=sample(t, stops) + style_suffix)
    return out


def dim_ramp(s: str, lit: int, width: int = 3) -> Text:
    """A soft travelling highlight over `s` - used for the thinking dots."""
    out = Text()
    for i, ch in enumerate(s):
        d = abs(i - lit)
        if d == 0:
            out.append(ch, style=P.gradient[2] + " bold")
        elif d <= width:
            out.append(ch, style=sample(0.5 + d / (width * 4)))
        else:
            out.append(ch, style=P.faint)
    return out
