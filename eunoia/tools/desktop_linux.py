"""Linux/Wayland UI automation: inspect a window, read it, type into it, click it.

Wayland's security model deliberately forbids one application from reading or
driving another's widget tree — there is no cross-desktop equivalent of
Windows UI Automation. What is actually possible, honestly:

- AT-SPI2 (the Linux accessibility bus) exposes a real widget tree for apps
  that support it — mostly GTK and Qt. Electron apps (Discord, Slack, many
  chat clients) generally do NOT expose it unless built with an accessibility
  flag, and legacy X11-only apps usually don't either.
- Typing and key input have no per-control targeting without AT-SPI: `wtype`
  sends keystrokes to whatever currently holds compositor focus, not to a
  named field inside a window.
- Clicking a specific control needs either AT-SPI's Action interface (the
  control invokes itself, no coordinates involved) or `ydotool` clicking at
  a coordinate — and `ydotool` needs a privileged one-time setup (udev rule,
  input group, a running daemon) that Eunoia does not perform for you.

Every function here tries the best available path and returns an honest
ok=False with a specific reason when the platform genuinely cannot do what
was asked, rather than pretending success or silently no-op'ing.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

from .base import Tool, ToolResult

FIND_TIMEOUT = 8.0

# Reading a window means reading whatever happens to be on screen, which is
# sometimes a password manager or a file full of API keys. These patterns are
# masked before the text reaches the model. Pure string logic - no Windows
# dependency, kept identical to desktop.py's list.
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


def _require(cmd: str, hint: str) -> None:
    if shutil.which(cmd) is None:
        raise RuntimeError(f"'{cmd}' is not installed. Install it with: {hint}")


def _gi_atspi():
    """Import the AT-SPI accessibility bindings, or raise a friendly error.

    Needs PyGObject with the AT-SPI typelib importable from THIS interpreter.
    On most distros that means creating Eunoia's venv with
    --system-site-packages so it inherits the distro's python-gobject rather
    than trying to build PyGObject from source in an isolated venv.
    """
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except Exception as e:
        raise RuntimeError(
            "Accessibility inspection needs PyGObject with the AT-SPI typelib "
            "importable from Eunoia's own Python. Install the system package "
            "(e.g. 'sudo pacman -S python-gobject at-spi2-core') and create "
            "Eunoia's venv with --system-site-packages so it can see it: "
            f"{type(e).__name__}: {e}"
        ) from e


def _clients() -> list[dict]:
    import json
    try:
        out = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout or "[]")
    except Exception:
        return []


def _focus(addr: str) -> None:
    """Bring a window to focus before typing/clicking into it.

    Recent Hyprland (confirmed 0.56.2+ on this machine) rejects the classic
    single-token `dispatch focuswindow address:X` form outright with a Lua
    parse error, so try the modern hl.dsp.focus(...) call first - same
    fallback pattern Omarchy's own scripts use.
    """
    res = subprocess.run(["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{addr}" }})'],
                         capture_output=True, timeout=5)
    if res.returncode != 0:
        subprocess.run(["hyprctl", "dispatch", "focuswindow", f"address:{addr}"], capture_output=True, timeout=5)


def _protected_pids() -> set[int]:
    """Eunoia's own process and everything above it - see apps_linux.py's
    identical helper for why this must be excluded from window matches:
    Omarchy tags every agent-terminal window with a shared class but leaves
    initialTitle as the bare terminal program name, so a query for that
    terminal would otherwise match Eunoia's own window before the real target."""
    import os
    try:
        import psutil
        pids = {os.getpid()}
        for parent in psutil.Process(os.getpid()).parents():
            pids.add(parent.pid)
        return pids
    except Exception:
        return {os.getpid()}


def _find(title: str) -> dict | None:
    needle = title.lower().strip()
    protected = _protected_pids()
    deadline = time.monotonic() + FIND_TIMEOUT
    while True:
        for c in _clients():
            if c.get("pid") in protected:
                continue
            hay = " ".join(str(c.get(k, "")) for k in ("class", "initialClass", "title", "initialTitle")).lower()
            if needle in hay:
                return c
        if time.monotonic() > deadline:
            return None
        time.sleep(0.4)


def _not_found(title: str) -> ToolResult:
    have = [c.get("title") or c.get("class") or "" for c in _clients()]
    listing = "\n".join(f"  {t[:70]}" for t in have[:12] if t) or "  (none)"
    return ToolResult(ok=False, output=f"No window matching '{title}'. Open windows right now:\n{listing}")


def _find_accessible(Atspi, win: dict):
    """Locate the AT-SPI accessible object for a window, matched by pid."""
    pid = win.get("pid")
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        try:
            if app.get_process_id() != pid:
                continue
        except Exception:
            continue
        for j in range(app.get_child_count()):
            return app.get_child_at_index(j)
    return None


def _walk(node, depth=0, out=None, max_items=120):
    if out is None:
        out = []
    if len(out) >= max_items or node is None:
        return out
    try:
        role = node.get_role_name()
        name = node.get_name() or ""
    except Exception:
        return out
    if name or role in ("entry", "text", "document frame"):
        out.append((role, name, node))
    try:
        for i in range(node.get_child_count()):
            _walk(node.get_child_at_index(i), depth + 1, out, max_items)
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- inspection
def ui_windows(root: Path, **_) -> ToolResult:
    titles = [c.get("title") or c.get("class") or "" for c in _clients()]
    titles = [t for t in titles if t]
    if not titles:
        return ToolResult(ok=True, output="No windows found.")
    return ToolResult(ok=True, output="Windows:\n" + "\n".join(f"  {t[:90]}" for t in titles),
                      meta={"count": len(titles)})


def ui_inspect(root: Path, window: str, kind: str = "") -> ToolResult:
    win = _find(window)
    if win is None:
        return _not_found(window)
    try:
        Atspi = _gi_atspi()
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))

    app = _find_accessible(Atspi, win)
    if app is None:
        return ToolResult(ok=False, output=(
            f"'{win.get('title', window)[:60]}' does not expose an accessibility tree "
            f"(common for Electron apps like Discord/Slack/VS Code unless built with "
            f"accessibility enabled). ui_inspect only works on GTK/Qt apps that support AT-SPI."
        ))

    wanted = kind.lower().strip()
    rows = []
    for role, name, _node in _walk(app):
        if wanted and wanted not in role.lower():
            continue
        rows.append(f"  {role:<16} {name[:64]}")
    if not rows:
        return ToolResult(ok=True, output=f"'{win.get('title', window)[:60]}' has no named "
                                          f"controls matching {kind or 'anything'}.")
    return ToolResult(ok=True, output=f"Controls in '{win.get('title', window)[:60]}':\n" + "\n".join(rows))


def ui_read(root: Path, window: str, max_chars: int = 6000) -> ToolResult:
    win = _find(window)
    if win is None:
        return _not_found(window)
    try:
        Atspi = _gi_atspi()
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))

    app = _find_accessible(Atspi, win)
    if app is None:
        return ToolResult(ok=False, output=(
            f"'{win.get('title', window)[:60]}' does not expose an accessibility tree, "
            f"so its text cannot be read this way on Wayland."
        ))

    seen, total = [], 0
    for _role, name, _node in _walk(app, max_items=400):
        if name and name not in seen:
            seen.append(name)
            total += len(name)
        if total > max_chars:
            break
    body, hits = redact("\n".join(seen)[:max_chars])
    if not body.strip():
        return ToolResult(ok=True, output=f"'{win.get('title', window)[:60]}' exposed no readable text.")
    note = f" ({hits} credential-like value(s) redacted)" if hits else ""
    return ToolResult(ok=True, output=f"{win.get('title', window)[:70]}{note}\n\n{body}")


# ------------------------------------------------------------------- driving
def ui_type(root: Path, window: str, text: str, control: str = "", submit: bool = False) -> ToolResult:
    win = _find(window)
    if win is None:
        return _not_found(window)

    # Best path: AT-SPI can set text directly into a named editable control,
    # with no keystroke injection and no risk of typing into the wrong field.
    try:
        Atspi = _gi_atspi()
        app = _find_accessible(Atspi, win)
        if app is not None and control:
            for role, name, node in _walk(app):
                if control.lower() in name.lower() or control.lower() in role.lower():
                    try:
                        editable = node.get_editable_text_iface()
                        editable.set_text_contents(text)
                        if submit:
                            node.get_action_iface().do_action(0)
                        return ToolResult(ok=True, output=(
                            f"Set text on '{name[:50]}' via accessibility API"
                            + (" and activated it" if submit else "")
                        ))
                    except Exception:
                        break  # fall through to the wtype path
    except RuntimeError:
        pass  # AT-SPI unavailable - fall through

    if shutil.which("wtype") is None:
        return ToolResult(ok=False, output=(
            "No text-injection tool available. Install wtype: sudo pacman -S wtype."
        ))

    try:
        _focus(win.get('address'))
        time.sleep(0.3)
        subprocess.run(["wtype", text], check=True, timeout=15)
        if submit:
            subprocess.run(["wtype", "-k", "Return"], check=True, timeout=5)
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not type into '{window}': {e}")

    note = " (sent to whatever has focus - wtype has no per-control targeting)" if control else ""
    return ToolResult(ok=True, output=(
        f"Typed {len(text)} character(s) into '{win.get('title', window)[:50]}'{note}"
        + (" and pressed Enter" if submit else "")
    ))


def ui_click(root: Path, window: str, control: str) -> ToolResult:
    win = _find(window)
    if win is None:
        return _not_found(window)

    try:
        Atspi = _gi_atspi()
    except RuntimeError as e:
        atspi_error = str(e)
        Atspi = None

    if Atspi is not None:
        app = _find_accessible(Atspi, win)
        if app is not None:
            for role, name, node in _walk(app):
                if control.lower() in name.lower():
                    try:
                        node.get_action_iface().do_action(0)
                        return ToolResult(ok=True, output=f"Activated '{name[:50]}' via accessibility API")
                    except Exception:
                        break

    if shutil.which("ydotool") is not None:
        return ToolResult(ok=False, output=(
            f"'{control}' was not found via the accessibility tree, and coordinate-based "
            f"clicking via ydotool is not wired up for named controls yet. Run ui_inspect "
            f"first to see what is actually exposed."
        ))

    reason = (atspi_error if Atspi is None else
              f"'{control}' has no accessible action to invoke")
    return ToolResult(ok=False, output=(
        f"Cannot click '{control}' in '{win.get('title', window)[:50]}': {reason}. "
        f"Wayland has no cross-app click API without AT-SPI exposure or ydotool "
        f"(not installed here). Run ui_inspect first to check what this app exposes."
    ))


def ui_keys(root: Path, window: str, keys: str) -> ToolResult:
    """Send a key combination via wtype, e.g. 'ctrl+s', 'Return', 'alt+F4'."""
    win = _find(window)
    if win is None:
        return _not_found(window)
    if shutil.which("wtype") is None:
        return ToolResult(ok=False, output="No key-injection tool available. Install wtype: sudo pacman -S wtype.")

    try:
        _focus(win.get('address'))
        time.sleep(0.2)
        wtype_args = _to_wtype_args(keys)
        subprocess.run(["wtype", *wtype_args], check=True, timeout=5)
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not send keys: {e}")
    return ToolResult(ok=True, output=f"Sent {keys} to '{win.get('title', window)[:50]}'")


def _to_wtype_args(keys: str) -> list[str]:
    """'ctrl+s' -> ['-M','ctrl','-k','s','-m','ctrl']; a bare word is a -k key."""
    parts = [p.strip().lower() for p in keys.replace("^", "ctrl+").split("+") if p.strip()]
    if len(parts) == 1:
        return ["-k", parts[0]]
    mods, key = parts[:-1], parts[-1]
    args = []
    for m in mods:
        args += ["-M", m]
    args += ["-k", key]
    for m in mods:
        args += ["-m", m]
    return args


TOOLS = [
    Tool(
        name="ui_windows", fn=ui_windows, writes=False, local_only=True,
        description="List windows on this desktop. Start here when the task involves another application's interface.",
        params={},
    ),
    Tool(
        name="ui_inspect", fn=ui_inspect, writes=False, local_only=True,
        description=(
            "List the controls inside a window - buttons, text boxes, lists - "
            "so you can name one in ui_type or ui_click. Only works for apps that "
            "expose an AT-SPI accessibility tree (mostly GTK/Qt); Electron apps "
            "like Discord or VS Code usually do not."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "kind": ("string", "Filter by control role, e.g. 'push button' or 'entry'.", False),
        },
    ),
    Tool(
        name="ui_read", fn=ui_read, writes=False, local_only=True,
        description=(
            "Read the visible text of a window via its accessibility tree, when "
            "the app exposes one. Credential-shaped text is redacted before it "
            "reaches you."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "max_chars": ("integer", "Cap on returned text. Default 6000.", False),
        },
    ),
    Tool(
        name="ui_type", fn=ui_type, writes=True, local_only=True,
        description=(
            "Type text into a window. Sets a named control's text directly when "
            "AT-SPI exposes it; otherwise falls back to sending keystrokes to "
            "whatever currently has focus in the window (no per-control targeting "
            "in that case). Set submit only when pressing Enter is genuinely intended."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "text": ("string", "The text to type.", True),
            "control": ("string", "Name of the field to type into, if AT-SPI can see it.", False),
            "submit": ("boolean", "Press Enter afterwards. Default false.", False),
        },
    ),
    Tool(
        name="ui_click", fn=ui_click, writes=True, local_only=True,
        description=(
            "Click a named control in a window, via its accessibility action. "
            "Only works for apps that expose AT-SPI; there is no coordinate-click "
            "fallback without ydotool installed."
        ),
        params={
            "window": ("string", "Part of the window title.", True),
            "control": ("string", "Name of the control to click.", True),
        },
    ),
    Tool(
        name="ui_keys", fn=ui_keys, writes=True, local_only=True,
        description="Send a key combination to a window, e.g. 'ctrl+s', 'Return', 'alt+F4'.",
        params={
            "window": ("string", "Part of the window title.", True),
            "keys": ("string", "Keys like 'ctrl+s' or 'Return'.", True),
        },
    ),
]


def _plan_type(root: Path, window: str, text: str, control: str = "", submit: bool = False) -> str:
    win = _find(window)
    where = win.get("title", window)[:60] if win else f"'{window}' (NOT CURRENTLY OPEN)"
    lines = [f"Window : {where}"]
    if control:
        lines.append(f"Field  : {control}")
    lines.append(f"Types  : {text[:600]}" + ("…" if len(text) > 600 else ""))
    if submit:
        lines.append("")
        lines.append("THEN ACTIVATES/PRESSES ENTER — in a messaging app this sends it.")
    return "\n".join(lines)


def _plan_keys(root: Path, window: str, keys: str) -> str:
    win = _find(window)
    where = win.get("title", window)[:60] if win else f"'{window}' (not open)"
    note = "\n\nEnter in a messaging window sends the message." if keys.strip().lower() in ("return", "enter") else ""
    return f"Sends the keys {keys} to: {where}{note}"


for _t in TOOLS:
    if _t.name == "ui_type":
        _t.plan = _plan_type
    elif _t.name == "ui_keys":
        _t.plan = _plan_keys
