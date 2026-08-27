"""Terminal output helpers."""
from __future__ import annotations

from collections.abc import Iterator

from rich.console import Console
from rich.markdown import Markdown

console = Console()


def stream_plain(chunks: Iterator[str]) -> str:
    """Print chunks as they arrive. Return the full text."""
    buf: list[str] = []
    for c in chunks:
        buf.append(c)
        console.print(c, end="", highlight=False, soft_wrap=True)
    console.print()
    return "".join(buf)


def render_markdown(chunks: Iterator[str]) -> str:
    """Buffer the whole response, then render it as Markdown."""
    text = "".join(chunks)
    console.print(Markdown(text))
    return text
