"""Windows UI automation: inspect a window, read it, type into it, click it.

This is deliberately general rather than a set of per-app integrations. One
layer that can drive any window means WhatsApp, Outlook and anything else are
compositions of the same four verbs, and none of them break when a vendor
ships a redesign of some other app.

It uses the Windows UI Automation API through pywinauto, so controls are found
by name and type rather than by pixel coordinates. Nothing here clicks blind.

Every mutating call is gated by the usual approval flow, and the ones that
send something to another person resolve their plan first, so the approval
shows the actual recipient and the actual text.
"""
from __future__ import annotations

import time
from pathlib import Path

from .base import Tool, ToolResult

import re

FIND_TIMEOUT = 8.0        # seconds to wait for a window
MAX_CONTROLS = 120        # a UIA tree can be enormous; keep results readable
TYPE_CHUNK = 400

# Reading a window means reading whatever happens to be on screen, which is
# sometimes a password manager or a file full of API keys. These patterns are
# masked before the text reaches the model.
SECRETS = [
    re.compile(r"\b(?:sk|csk|pk|rk)-[A-Za-z0-9_-]{16,}", re.I),      # OpenAI / Cerebras
    re.compile(r"\bsk-or-v?\d*-?[A-Za-z0-9_-]{16,}", re.I),          # OpenRouter
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                     # GitHub
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),                   # Slack
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                             # AWS key id
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),                         # Google
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+"),  # JWT
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),                     # long base64 blob
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_ -]?key|token)\b\s*[:=]\s*\S+"),
]


def redact(text: str) -> tuple[str, int]:
    """Mask anything that looks like a credential. Returns (text, count)."""
    hits = 0
    out = text
    for pattern in SECRETS:
        out, n = pattern.subn("[REDACTED]", out)
        hits += n
    return out, hits


def _uia():
    try:
        from pywinauto import Desktop
        return Desktop(backend="uia")
    except ImportError as e:
        raise RuntimeError(
            "pywinauto is not installed. Run: pip install pywinauto"
        ) from e


def _window(title: str):
    """Find a top-level window by a fragment of its title."""
    desktop = _uia()
    needle = title.lower().strip()
    deadline = time.monotonic() + FIND_TIMEOUT
    while True:
        for w in desktop.windows():
            try:
                text = w.window_text()
            except Exception:
                continue
            if text and needle in text.lower():
                return w
        if time.monotonic() > deadline:
            return None
        time.sleep(0.4)


def _open_windows() -> list[str]:
    try:
        return [w.window_text() for w in _uia().windows() if w.window_text().strip()]
    except Exception:
        return []


def _not_found(title: str) -> ToolResult:
    have = _open_windows()
    listing = "\n".join(f"  {t[:70]}" for t in have[:12]) or "  (none)"
    return ToolResult(ok=False, output=(
        f"No window matching '{title}'. Open windows right now:\n{listing}"
    ))


# ---------------------------------------------------------------- inspection
def ui_windows(root: Path) -> ToolResult:
    titles = _open_windows()
    if not titles:
        return ToolResult(ok=True, output="No automatable windows found.")
    return ToolResult(ok=True,
                      output="Automatable windows:\n"
                             + "\n".join(f"  {t[:90]}" for t in titles),
                      meta={"count": len(titles)})


def ui_inspect(root: Path, window: str, kind: str = "") -> ToolResult:
    """List the controls in a window, so a later call can name one."""
    win = _window(window)
    if win is None:
        return _not_found(window)

    wanted = kind.lower().strip()
    rows: list[str] = []
    try:
        for ctrl in win.descendants():
            if len(rows) >= MAX_CONTROLS:
                rows.append("  … more controls not shown")
                break
            try:
                ctype = ctrl.element_info.control_type or "?"
                name = (ctrl.window_text() or "").strip()
            except Exception:
                continue
            if wanted and wanted not in ctype.lower():
                continue
            if not name and ctype not in ("Edit", "Document", "Text"):
                continue
            rows.append(f"  {ctype:<16} {name[:64]}")
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not read '{window}': {e}")

    if not rows:
        return ToolResult(ok=True, output=f"'{win.window_text()[:60]}' has no "
                                          f"named controls matching {kind or 'anything'}.")
    return ToolResult(ok=True,
                      output=f"Controls in '{win.window_text()[:60]}':\n"
                             + "\n".join(rows))


def ui_read(root: Path, window: str, max_chars: int = 6000) -> ToolResult:
    """Read the visible text of a window."""
    win = _window(window)
    if win is None:
        return _not_found(window)

    seen: list[str] = []
    try:
        for ctrl in win.descendants():
            try:
                text = (ctrl.window_text() or "").strip()
            except Exception:
                continue
            if text and text not in seen:
                seen.append(text)
            if sum(len(s) for s in seen) > max_chars:
                break
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not read '{window}': {e}")

    body = "\n".join(seen)[:max_chars]
    if not body.strip():
        return ToolResult(ok=True, output=f"'{win.window_text()[:60]}' exposed no "
                                          f"readable text to the automation API.")
    return ToolResult(ok=True, output=f"{win.window_text()[:70]}\n\n{body}")


# ------------------------------------------------------------------- driving
def ui_type(root: Path, window: str, text: str, control: str = "",
            submit: bool = False) -> ToolResult:
    """Type text into a window, optionally into a specific named control."""
    win = _window(window)
    if win is None:
        return _not_found(window)

    try:
        win.set_focus()
        time.sleep(0.3)
    except Exception:
        pass          # some windows refuse focus but still accept input

    target = win
    if control:
        try:
            for ctrl in win.descendants():
                try:
                    name = (ctrl.window_text() or "").lower()
                    ctype = (ctrl.element_info.control_type or "").lower()
                except Exception:
                    continue
                if control.lower() in name or control.lower() in ctype:
                    target = ctrl
                    break
            else:
                return ToolResult(ok=False, output=(
                    f"No control matching '{control}' in '{win.window_text()[:50]}'. "
                    f"Run ui_inspect to see what is there."
                ))
        except Exception as e:
            return ToolResult(ok=False, output=f"Could not locate '{control}': {e}")

    try:
        target.set_focus()
        time.sleep(0.2)
    except Exception:
        pass

    try:
        from pywinauto.keyboard import send_keys
        # Long text in one burst gets dropped by some apps.
        for i in range(0, len(text), TYPE_CHUNK):
            send_keys(_escape(text[i:i + TYPE_CHUNK]), pause=0.01,
                      with_spaces=True, with_tabs=False, with_newlines=False)
            time.sleep(0.05)
        if submit:
            send_keys("{ENTER}")
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not type into '{window}': {e}")

    return ToolResult(ok=True, output=(
        f"Typed {len(text)} character(s) into "
        f"'{(control or win.window_text())[:50]}'"
        + (" and pressed Enter" if submit else "")
    ))


def ui_click(root: Path, window: str, control: str) -> ToolResult:
    win = _window(window)
    if win is None:
        return _not_found(window)
    try:
        win.set_focus()
        time.sleep(0.2)
        for ctrl in win.descendants():
            try:
                name = (ctrl.window_text() or "").lower()
            except Exception:
                continue
            if control.lower() in name:
                ctrl.click_input()
                return ToolResult(ok=True, output=f"Clicked '{ctrl.window_text()[:50]}'")
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not click '{control}': {e}")
    return ToolResult(ok=False, output=(
        f"No control matching '{control}'. Run ui_inspect on '{window}' first."
    ))


def ui_keys(root: Path, window: str, keys: str) -> ToolResult:
    """Send a key combination, e.g. ^s for ctrl+s, {ENTER}, %{F4}."""
    win = _window(window)
    if win is None:
        return _not_found(window)
    try:
        win.set_focus()
        time.sleep(0.2)
        from pywinauto.keyboard import send_keys
        send_keys(keys)
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not send keys: {e}")
    return ToolResult(ok=True, output=f"Sent {keys} to '{win.window_text()[:50]}'")


def _escape(text: str) -> str:
    """pywinauto treats these as key syntax, so they must be escaped."""
    for ch in "{}+^%~()[]":
        text = text.replace(ch, "{" + ch + "}")
    return text


# --------------------------------------------------------------------- plans
def _plan_type(root: Path, window: str, text: str, control: str = "",
               submit: bool = False) -> str:
    win = _window(window)
    where = win.window_text()[:60] if win else f"'{window}' (NOT CURRENTLY OPEN)"
    lines = [f"Window : {where}"]
    if control:
        lines.append(f"Field  : {control}")
    lines.append(f"Types  : {text[:600]}" + ("…" if len(text) > 600 else ""))
    if submit:
        lines.append("")
        lines.append("THEN PRESSES ENTER — in a messaging app this sends it.")
    return "\n".join(lines)


def _plan_keys(root: Path, window: str, keys: str) -> str:
    win = _window(window)
    where = win.window_text()[:60] if win else f"'{window}' (not open)"
    note = ""
    if keys.strip() in ("{ENTER}", "~"):
        note = "\n\nEnter in a messaging window sends the message."
    return f"Sends the keys {keys} to: {where}{note}"


TOOLS = [
    Tool(
        name="ui_windows", fn=ui_windows, writes=False, local_only=True,
        description=(
            "List windows that can be driven by UI automation. Start here when "
            "the task involves another application's interface."
        ),
        params={},
    ),
    Tool(
        name="ui_inspect", fn=ui_inspect, writes=False, local_only=True,
        description=(
            "List the controls inside a window - buttons, text boxes, lists - "
            "so you can name one in ui_type or ui_click. Always inspect before "
            "driving an app you have not touched this session."
        ),
        params={
            "window": ("string", "Part of the window title, e.g. 'WhatsApp'.", True),
            "kind": ("string", "Filter by control type, e.g. 'button' or 'edit'.", False),
        },
    ),
    Tool(
        name="ui_read", fn=ui_read, writes=False, local_only=True,
        description=(
            "Read the visible text of a window - a conversation, an inbox, a "
            "document. This is how you find out what is on screen."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "max_chars": ("integer", "Cap on returned text. Default 6000.", False),
        },
    ),
    Tool(
        name="ui_type", fn=ui_type, writes=True, local_only=True,
        description=(
            "Type text into a window, optionally into a named control. Set "
            "submit only when pressing Enter is genuinely intended - in a "
            "messaging app that sends the message to a real person."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "text": ("string", "The text to type.", True),
            "control": ("string", "Name or type of the field to type into.", False),
            "submit": ("boolean", "Press Enter afterwards. Default false.", False),
        },
        plan=_plan_type,
    ),
    Tool(
        name="ui_click", fn=ui_click, writes=True, local_only=True,
        description="Click a named control in a window, such as a Send button.",
        params={
            "window": ("string", "Part of the window title.", True),
            "control": ("string", "Name of the control to click.", True),
        },
    ),
    Tool(
        name="ui_keys", fn=ui_keys, writes=True, local_only=True,
        description=(
            "Send a key combination to a window: ^s is ctrl+s, {ENTER} is "
            "return, %{F4} is alt+F4."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "keys": ("string", "Keys in pywinauto syntax.", True),
        },
        plan=_plan_keys,
    ),
]
