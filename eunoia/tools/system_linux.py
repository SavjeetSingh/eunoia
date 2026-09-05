"""System-level desktop control on Linux: volume, brightness, notifications,
clipboard, screenshots.

Distinct from apps_linux.py (application lifecycle) and desktop_linux.py
(driving a window's UI) because these don't touch a window or process at all
- they're compositor/session state. All are local_only for the same reason
the rest of the desktop-automation family is: a remote model has no
legitimate reason to be adjusting this machine's volume or reading its
clipboard, regardless of whether the call is a read or a write.

On Omarchy, the omarchy-* wrapper scripts already solve real edge cases
(multi-sink DSP resolution, multi-monitor brightness backends, freeze-frame
screenshots) better than a hand-rolled call to the underlying tool. Prefer
them when present; fall back to the portable primitive (wpctl/brightnessctl/
grim/wl-copy) otherwise, so this still works on a non-Omarchy Hyprland box.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .base import Tool, ToolResult
from .desktop_linux import redact

SINK = "@DEFAULT_AUDIO_SINK@"


def _has_omarchy() -> bool:
    try:
        return "omarchy" in Path("/etc/os-release").read_text().lower() or shutil.which("omarchy-menu") is not None
    except Exception:
        return shutil.which("omarchy-menu") is not None


def _require(cmd: str, hint: str) -> None:
    if shutil.which(cmd) is None:
        raise RuntimeError(f"'{cmd}' is not installed. Install it with: {hint}")


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 10), **kw)


# ------------------------------------------------------------------- volume
def get_volume(root: Path) -> ToolResult:
    try:
        _require("wpctl", "sudo pacman -S wireplumber")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    res = _run(["wpctl", "get-volume", SINK])
    if res.returncode != 0:
        return ToolResult(ok=False, output=f"Could not read volume: {res.stderr.strip()}")
    return ToolResult(ok=True, output=_format_volume(res.stdout.strip()))


def _format_volume(wpctl_line: str) -> str:
    """wpctl prints 'Volume: 0.55 [MUTED]' as a 0-1.5 fraction - show a
    percentage instead, since that is what a voice command actually means."""
    muted = "[MUTED]" in wpctl_line
    try:
        frac = float(wpctl_line.split(":")[1].split()[0])
        pct = round(frac * 100)
        return f"Volume: {pct}%" + (" (muted)" if muted else "")
    except Exception:
        return wpctl_line


def set_volume(root: Path, level: int = -1, delta: int = 0, mute: bool | None = None) -> ToolResult:
    if _has_omarchy() and shutil.which("omarchy-audio-output-volume"):
        if mute is not None:
            res = _run(["omarchy-audio-output-volume", "mute-toggle"])
        elif delta:
            res = _run(["omarchy-audio-output-volume", "raise" if delta > 0 else "lower"])
        elif level >= 0:
            # omarchy's script only does relative raise/lower/mute-toggle; an
            # absolute level needs the portable wpctl path.
            return _set_volume_wpctl(level, delta, mute)
        else:
            return ToolResult(ok=False, output="Give level, delta or mute.")
        if res.returncode != 0:
            return ToolResult(ok=False, output=res.stderr.strip() or "Could not change volume.")
        return get_volume(root)
    return _set_volume_wpctl(level, delta, mute)


def _set_volume_wpctl(level: int, delta: int, mute: bool | None) -> ToolResult:
    try:
        _require("wpctl", "sudo pacman -S wireplumber")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    if mute is not None:
        res = _run(["wpctl", "set-mute", SINK, "1" if mute else "0"])
        if res.returncode != 0:
            return ToolResult(ok=False, output=res.stderr.strip() or "Could not change mute.")
        return ToolResult(ok=True, output=f"{'Muted' if mute else 'Unmuted'}.")
    if delta:
        sign = "+" if delta > 0 else "-"
        res = _run(["wpctl", "set-volume", SINK, f"{abs(delta)}%{sign}"])
    elif level >= 0:
        res = _run(["wpctl", "set-volume", SINK, f"{min(level, 150)}%"])
    else:
        return ToolResult(ok=False, output="Give level (0-150), delta, or mute.")
    if res.returncode != 0:
        return ToolResult(ok=False, output=res.stderr.strip() or "Could not change volume.")
    out = _run(["wpctl", "get-volume", SINK])
    return ToolResult(ok=True, output=_format_volume(out.stdout.strip()) if out.stdout.strip() else "Volume changed.")


# --------------------------------------------------------------- brightness
def get_brightness(root: Path) -> ToolResult:
    try:
        _require("brightnessctl", "sudo pacman -S brightnessctl")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    res = _run(["brightnessctl", "-m"])
    if res.returncode != 0:
        return ToolResult(ok=False, output=res.stderr.strip() or "Could not read brightness.")
    # DEVICE,CLASS,CURRENT,PERCENT,MAX
    parts = res.stdout.strip().split(",")
    pct = parts[3] if len(parts) > 3 else res.stdout.strip()
    return ToolResult(ok=True, output=f"Brightness: {pct}")


def set_brightness(root: Path, level: int = -1, delta: int = 0) -> ToolResult:
    if _has_omarchy() and shutil.which("omarchy-brightness-display"):
        if delta:
            res = _run(["omarchy-brightness-display", "+5%" if delta > 0 else "5%-"], timeout=15)
        elif level >= 0:
            res = _run(["omarchy-brightness-display", f"{max(1, min(level, 100))}%"], timeout=15)
        else:
            return ToolResult(ok=False, output="Give level (0-100) or delta.")
        if res.returncode != 0:
            return ToolResult(ok=False, output=res.stderr.strip() or "Could not change brightness.")
        return get_brightness(root)

    try:
        _require("brightnessctl", "sudo pacman -S brightnessctl")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    if delta:
        sign = "+" if delta > 0 else "-"
        res = _run(["brightnessctl", "set", f"{abs(delta)}%{sign}"])
    elif level >= 0:
        res = _run(["brightnessctl", "set", f"{max(1, min(level, 100))}%"])
    else:
        return ToolResult(ok=False, output="Give level (0-100) or delta.")
    if res.returncode != 0:
        return ToolResult(ok=False, output=res.stderr.strip() or "Could not change brightness.")
    return get_brightness(root)


# ------------------------------------------------------------- notifications
def send_notification(root: Path, title: str, body: str = "", urgency: str = "normal") -> ToolResult:
    try:
        _require("notify-send", "sudo pacman -S libnotify")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    if urgency not in ("low", "normal", "critical"):
        urgency = "normal"
    cmd = ["notify-send", "-u", urgency, title]
    if body:
        cmd.append(body)
    res = _run(cmd)
    if res.returncode != 0:
        return ToolResult(ok=False, output=res.stderr.strip() or "Could not send notification.")
    return ToolResult(ok=True, output=f"Sent notification: {title}")


# ------------------------------------------------------------------ clipboard
def clipboard_read(root: Path) -> ToolResult:
    try:
        _require("wl-paste", "sudo pacman -S wl-clipboard")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    res = _run(["wl-paste", "-n"])
    if res.returncode != 0:
        return ToolResult(ok=True, output="(clipboard is empty or holds non-text data)")
    text, hits = redact(res.stdout)
    note = f" ({hits} credential-like value(s) redacted)" if hits else ""
    return ToolResult(ok=True, output=f"Clipboard{note}:\n{text}")


def clipboard_write(root: Path, text: str) -> ToolResult:
    try:
        _require("wl-copy", "sudo pacman -S wl-clipboard")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    try:
        subprocess.run(["wl-copy"], input=text, text=True, timeout=5, check=True)
    except Exception as e:
        return ToolResult(ok=False, output=f"Could not write to clipboard: {e}")
    return ToolResult(ok=True, output=f"Copied {len(text)} character(s) to the clipboard.")


# ----------------------------------------------------------------- screenshot
def take_screenshot(root: Path, region: bool = False, path: str = "") -> ToolResult:
    out_dir = Path(path).expanduser().parent if path else (
        Path(os.environ.get("XDG_PICTURES_DIR", "")) or Path.home() / "Pictures"
    )
    if not path:
        out_dir = Path.home() / "Pictures"
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = f"eunoia-screenshot-{datetime.now():%Y-%m-%d_%H-%M-%S}.png"
        outfile = out_dir / filename
    else:
        outfile = Path(path).expanduser()
        outfile.parent.mkdir(parents=True, exist_ok=True)

    if _has_omarchy() and shutil.which("omarchy-capture-screenshot") and not path:
        # Omarchy's own capture handles freeze-frame + cursor + clipboard/OSD;
        # it always writes into the user's screenshot dir, so only use it
        # when the caller did not ask for a specific path.
        mode = "region" if region else "fullscreen"
        res = _run(["omarchy-capture-screenshot", mode, "save"], timeout=30)
        saved = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
        if res.returncode == 0 and saved:
            return ToolResult(ok=True, output=f"Screenshot saved to {saved}")
        # fall through to the portable path on any failure (e.g. user cancelled the region)

    try:
        _require("grim", "sudo pacman -S grim")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))

    if region:
        try:
            _require("slurp", "sudo pacman -S slurp")
        except RuntimeError as e:
            return ToolResult(ok=False, output=str(e))
        sel = _run(["slurp"], timeout=60)
        if sel.returncode != 0 or not sel.stdout.strip():
            return ToolResult(ok=False, output="Region selection was cancelled.")
        res = _run(["grim", "-g", sel.stdout.strip(), str(outfile)], timeout=15)
    else:
        res = _run(["grim", str(outfile)], timeout=15)

    if res.returncode != 0:
        return ToolResult(ok=False, output=res.stderr.strip() or "Screenshot failed.")
    return ToolResult(ok=True, output=f"Screenshot saved to {outfile}")


TOOLS = [
    Tool(
        name="get_volume", fn=get_volume, writes=False, local_only=True,
        description="Read the current output volume and mute state.",
        params={},
    ),
    Tool(
        name="set_volume", fn=set_volume, writes=True, local_only=True,
        description="Set or nudge the output volume, or toggle mute.",
        params={
            "level": ("integer", "Absolute volume 0-150 (100 = unamplified). Optional.", False),
            "delta": ("integer", "Relative change, e.g. -10 or +5. Optional.", False),
            "mute": ("boolean", "Mute (true) or unmute (false). Optional.", False),
        },
    ),
    Tool(
        name="get_brightness", fn=get_brightness, writes=False, local_only=True,
        description="Read the current display brightness.",
        params={},
    ),
    Tool(
        name="set_brightness", fn=set_brightness, writes=True, local_only=True,
        description="Set or nudge the display brightness.",
        params={
            "level": ("integer", "Absolute brightness 0-100. Optional.", False),
            "delta": ("integer", "Relative change, e.g. -10 or +5. Optional.", False),
        },
    ),
    Tool(
        name="send_notification", fn=send_notification, writes=True, local_only=True,
        description="Show a desktop notification.",
        params={
            "title": ("string", "Notification headline.", True),
            "body": ("string", "Notification body text. Optional.", False),
            "urgency": ("string", "low | normal | critical. Default normal.", False),
        },
    ),
    Tool(
        name="clipboard_read", fn=clipboard_read, writes=False, local_only=True,
        description=(
            "Read the current clipboard contents. Credential-shaped text is "
            "redacted before it reaches you, same as ui_read."
        ),
        params={},
    ),
    Tool(
        name="clipboard_write", fn=clipboard_write, writes=True, local_only=True,
        description="Copy text to the clipboard.",
        params={"text": ("string", "Text to copy.", True)},
    ),
    Tool(
        name="take_screenshot", fn=take_screenshot, writes=True, local_only=True,
        description=(
            "Take a screenshot, saved as a PNG. Defaults to a full-screen "
            "capture in ~/Pictures; region=true lets you drag-select an area."
        ),
        params={
            "region": ("boolean", "Select a region interactively instead of the full screen. Default false.", False),
            "path": ("string", "Save to this path instead of the default Pictures folder. Optional.", False),
        },
    ),
]


def _plan_notify(root: Path, title: str, body: str = "", urgency: str = "normal") -> str:
    return f"Shows a desktop notification:\n  {title}" + (f"\n  {body}" if body else "")


def _plan_screenshot(root: Path, region: bool = False, path: str = "") -> str:
    where = path or "~/Pictures/eunoia-screenshot-<timestamp>.png"
    return f"Captures {'a selected region of' if region else 'the full'} screen to {where}"


for _t in TOOLS:
    if _t.name == "send_notification":
        _t.plan = _plan_notify
    elif _t.name == "take_screenshot":
        _t.plan = _plan_screenshot
