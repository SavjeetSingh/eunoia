"""The colour palette, in one place and swappable at runtime.

Every colour used to be a hex literal scattered across the stylesheet and the
widgets, which meant Textual's theme machinery had nothing to switch - the app
looked identical whatever theme was selected. Now both palettes live here, the
widgets read from `P`, and the stylesheet reads Textual theme variables that
these definitions feed.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Palette:
    name: str
    dark: bool

    ground: str        # app background
    surface: str       # cards, modals, the composer
    raised: str        # headers inside surfaces
    line: str          # borders
    line_soft: str     # subtle dividers

    ink: str           # body text
    ink_loud: str      # emphasised text
    dim: str           # secondary text
    faint: str         # tertiary text, disabled

    teal: str
    cyan: str
    violet: str
    pink: str
    amber: str
    rose: str

    gradient: list[str] = field(default_factory=list)

    # ---- semantic roles, so widgets never reach for a raw hue -------------
    @property
    def ok(self) -> str:
        return self.teal

    @property
    def warn(self) -> str:
        return self.amber

    @property
    def error(self) -> str:
        return self.rose

    @property
    def accent(self) -> str:
        return self.violet


DARK = Palette(
    name="eunoia-dark", dark=True,
    ground="#0B0D12", surface="#12151D", raised="#171B25",
    line="#232A38", line_soft="#1A1F2B",
    ink="#C8CEDA", ink_loud="#E4E8F0", dim="#5B6478", faint="#3A4152",
    teal="#5EEAD4", cyan="#22D3EE", violet="#A78BFA", pink="#F0ABFC",
    amber="#F59E0B", rose="#F87171",
    gradient=["#5EEAD4", "#22D3EE", "#818CF8", "#A78BFA", "#F0ABFC"],
)

# Not an inversion: the hues are darkened so they still carry on a pale
# ground, and the neutrals keep the same slight blue bias.
LIGHT = Palette(
    name="eunoia-light", dark=False,
    ground="#FAFBFC", surface="#FFFFFF", raised="#F1F4F8",
    line="#DDE3EC", line_soft="#E9EDF3",
    ink="#232A38", ink_loud="#0B0D12", dim="#5F6B80", faint="#96A0B2",
    teal="#0E9384", cyan="#0A7EA4", violet="#6D3BE4", pink="#B4409B",
    amber="#B45309", rose="#C0392B",
    gradient=["#0E9384", "#0A7EA4", "#4F46E5", "#6D3BE4", "#B4409B"],
)

PALETTES = {"dark": DARK, "light": LIGHT}

_active: Palette = DARK


class _Live:
    """A stand-in for the active palette.

    Widgets do `from ..palette import P`, which binds the name once at import.
    If P were a plain Palette, swapping themes would rebind this module's
    global while every widget kept the old object - the stylesheet would
    repaint and the hand-drawn widgets would not. Forwarding attribute access
    keeps every reference live.
    """

    __slots__ = ()

    def __getattr__(self, name: str):
        return getattr(_active, name)

    def __repr__(self) -> str:
        return f"<live palette: {_active.name}>"


P = _Live()


def current() -> Palette:
    return _active


def use(name: str) -> Palette:
    """Switch the active palette. Every P.* reference follows immediately."""
    global _active
    _active = PALETTES.get(name, DARK)
    return _active


def textual_theme(p: Palette):
    """Express a palette as a Textual Theme, so the stylesheet's $variables
    resolve to it and built-in widgets inherit the same colours."""
    from textual.theme import Theme

    return Theme(
        name=p.name,
        dark=p.dark,
        primary=p.violet,
        secondary=p.cyan,
        accent=p.pink,
        background=p.ground,
        surface=p.surface,
        panel=p.raised,
        foreground=p.ink,
        success=p.teal,
        warning=p.amber,
        error=p.rose,
        variables={
            "border": p.line,
            "border-blurred": p.line_soft,
            "footer-background": p.raised,
            "footer-key-foreground": p.violet,
            "input-cursor-background": p.violet,
            "scrollbar": p.line,
            "scrollbar-hover": p.violet,
            "scrollbar-active": p.pink,
            "scrollbar-background": p.ground,
            "text": p.ink_loud,
            "text-muted": p.dim,
            "text-disabled": p.faint,
        },
    )
