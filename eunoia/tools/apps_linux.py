"""Desktop application control on Linux/Hyprland: list, launch, close, focus, arrange.

This is the Linux counterpart to apps.py (Windows). Same tool names, same
Tool/ToolResult shapes, same safety philosophy — critical processes are never
touched, Eunoia never kills its own process tree, closing is graceful first —
just built on hyprctl/psutil instead of pywin32.

Windows and this module are never imported together: eunoia/tools/__init__.py
picks one family at import time based on sys.platform.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from .base import Tool, ToolResult

# Killing any of these takes the session down or forces a logout/reboot.
# Built from this machine's actual process list, not guessed: systemd, the
# compositor and its X11 bridge, the session/audio/network daemons.
CRITICAL = {
    "systemd", "init", "kthreadd",
    "hyprland", "xwayland",
    "networkmanager", "polkitd", "dbus-broker", "dbus-daemon",
    "pipewire", "pipewire-pulse", "wireplumber",
    "gnome-keyring-d", "gnome-keyring-daemon",
    "systemd-udevd", "systemd-logind", "systemd-oomd",
    "systemd-resolve", "systemd-resolved", "systemd-timesyn",
    "systemd-timesyncd", "systemd-userdbd", "systemd-journald",
}

GRACEFUL_WAIT = 5.0     # seconds to let an app close itself

# Friendly name -> a launchable target: a `.desktop` id (looked up via
# gtk-launch) or a raw binary on PATH. Anything not listed is passed through,
# so `open_app("blender")` works for anything on PATH. Only entries confirmed
# to exist on this machine are mapped; a plausible guess with no confirmed
# .desktop file is left out rather than shipped and silently failing.
ALIASES = {
    "terminal": "foot.desktop",
    "files": "org.gnome.Nautilus.desktop",
    "file manager": "org.gnome.Nautilus.desktop",
    "nautilus": "org.gnome.Nautilus.desktop",
    "calculator": "omacalc.desktop",
    "calc": "omacalc.desktop",
    "chrome": "google-chrome.desktop",
    "google chrome": "google-chrome.desktop",
    "chromium": "chromium.desktop",
    "vscode": "code.desktop",
    "vs code": "code.desktop",
    "code": "code.desktop",
    "discord": "Discord.desktop",
    "whatsapp": "WhatsApp.desktop",
    "zoom": "Zoom.desktop",
    # "browser" has no fixed target - resolved dynamically in open_app().
}


# --------------------------------------------------------------------- helpers
def _psutil():
    try:
        import psutil
        return psutil
    except ImportError as e:
        raise RuntimeError(
            "psutil is not installed. Run: pip install psutil"
        ) from e


def _protected_pids() -> set[int]:
    """Eunoia's own process and everything above it.

    Without this the agent can be asked to 'close the terminal' and kill the
    session it is answering from.
    """
    psutil = _psutil()
    pids = {os.getpid()}
    try:
        proc = psutil.Process(os.getpid())
        for parent in proc.parents():
            pids.add(parent.pid)
    except Exception:
        pass
    return pids


def _clients() -> list[dict]:
    """Every window Hyprland knows about, as hyprctl reports it."""
    try:
        out = subprocess.run(
            ["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=5
        )
        return json.loads(out.stdout or "[]")
    except FileNotFoundError:
        return []
    except Exception:
        return []


def _find(name: str) -> list[dict]:
    """Windows whose class, initialClass or title match a fragment of name.

    Excludes Eunoia's own process (and every parent up to the terminal it is
    running in). Omarchy tags every agent-terminal window with a shared
    class (org.omarchy.agent) but leaves initialTitle as the bare terminal
    program name ("foot", "kitty", ...) - so a query for the terminal Eunoia
    itself happens to run in would otherwise match Eunoia's own window
    first. Without this, "focus foot" or "type into foot" could act on the
    session answering the request instead of the app that was meant.
    """
    needle = name.lower().strip()
    protected = _protected_pids()
    out = []
    for c in _clients():
        if c.get("pid") in protected:
            continue
        hay = " ".join(str(c.get(k, "")) for k in ("class", "initialClass", "title", "initialTitle")).lower()
        if needle in hay:
            out.append(c)
    return out


def _find_procs(psutil, name: str):
    """Fall back to bare processes for things with no window (headless)."""
    needle = name.lower().strip()
    out = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if needle == pname or needle in pname:
                out.append(proc)
        except Exception:
            continue
    return out


def _describe_client(c: dict, psutil) -> str:
    pid = c.get("pid", 0)
    try:
        mb = psutil.Process(pid).memory_info().rss / 1_048_576
    except Exception:
        mb = 0.0
    title = c.get("title") or ""
    cls = c.get("class") or ""
    return f"{pid:>7}  {cls[:28]:<30}{mb:>7.0f} MB  \"{title[:52]}\""


def _not_found(name: str) -> ToolResult:
    have = [c.get("title") or c.get("class") or "" for c in _clients()]
    listing = "\n".join(f"  {t[:70]}" for t in have[:12] if t) or "  (none)"
    return ToolResult(ok=False, output=(
        f"No window matching '{name}'. Open windows right now:\n{listing}"
    ))


def _require(cmd: str, hint: str) -> None:
    if shutil.which(cmd) is None:
        raise RuntimeError(f"'{cmd}' is not installed. Install it with: {hint}")


def _dispatch(*args: str) -> subprocess.CompletedProcess:
    """Classic single-token `hyprctl dispatch VERB ARGS` form, for older
    Hyprland releases. Recent Hyprland (confirmed on this machine, 0.56.2+)
    moved dispatch to a Lua call syntax and rejects this form outright with
    a parse error - see _dispatch_lua, which is what callers should use."""
    return subprocess.run(["hyprctl", "dispatch", *args], capture_output=True, text=True, timeout=5)


def _dispatch_lua(lua_call: str, *classic_args: str) -> subprocess.CompletedProcess:
    """Run a modern `hl.dsp.*` Lua dispatch call, falling back to the classic
    single-token form for older Hyprland that doesn't understand Lua calls.
    Mirrors the exact fallback pattern Omarchy's own scripts use
    (e.g. omarchy-launch-or-focus, omarchy-hyprland-window-close-all)."""
    res = subprocess.run(["hyprctl", "dispatch", lua_call], capture_output=True, text=True, timeout=5)
    if res.returncode == 0:
        return res
    if classic_args:
        return _dispatch(*classic_args)
    return res


# ----------------------------------------------------------------------- tools
def list_apps(root: Path, windowed: bool = True, name: str = "") -> ToolResult:
    try:
        _require("hyprctl", "this needs to run inside a Hyprland session")
        psutil = _psutil()
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))

    clients = _clients()
    if name:
        needle = name.lower()
        clients = [c for c in clients
                   if needle in " ".join(str(c.get(k, "")) for k in
                                         ("class", "initialClass", "title", "initialTitle")).lower()]

    rows = [_describe_client(c, psutil) for c in clients]

    if not windowed:
        windowed_pids = {c.get("pid") for c in clients}
        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pid = proc.info["pid"]
                pname = (proc.info.get("name") or "")
                if pid in windowed_pids:
                    continue
                if name and name.lower() not in pname.lower():
                    continue
                mb = proc.memory_info().rss / 1_048_576
                rows.append(f"{pid:>7}  {pname[:28]:<30}{mb:>7.0f} MB")
            except Exception:
                continue

    if not rows:
        what = "windowed applications" if windowed else "processes"
        return ToolResult(ok=True, output=f"No {what} matched.")
    head = "    PID  NAME                            MEMORY  WINDOW"
    return ToolResult(ok=True, output=f"{head}\n" + "\n".join(sorted(rows)),
                      meta={"count": len(rows)})


def open_app(root: Path, name: str, args: str = "") -> ToolResult:
    key = name.lower().strip()

    if key == "browser":
        try:
            out = subprocess.run(["xdg-settings", "get", "default-web-browser"],
                                  capture_output=True, text=True, timeout=5)
            desktop_id = out.stdout.strip()
        except Exception:
            desktop_id = ""
        if desktop_id:
            return _launch_desktop_id(desktop_id, args)
        return ToolResult(ok=False, output="Could not resolve the default browser.")

    target = ALIASES.get(key, name.strip())

    if target.endswith(".desktop"):
        return _launch_desktop_id(target, args)

    resolved = shutil.which(target)
    if not resolved and not Path(target).exists():
        return ToolResult(ok=False, output=(
            f"Could not find '{name}'. Give the full path to the binary, or "
            f"check the name — nothing called '{target}' is on PATH."
        ))

    try:
        cmd = [resolved or target, *args.split()] if args else [resolved or target]
        subprocess.Popen(cmd, cwd=root, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ToolResult(ok=True, output=f"Launched {resolved or target}" + (f" {args}" if args else ""))
    except OSError as e:
        return ToolResult(ok=False, output=f"Could not launch {resolved or target}: {e}")


def _launch_desktop_id(desktop_id: str, args: str = "") -> ToolResult:
    if shutil.which("gtk-launch") is None:
        return ToolResult(ok=False, output="'gtk-launch' is not installed. Install it with: sudo pacman -S gtk3")
    try:
        cmd = ["gtk-launch", desktop_id, *args.split()] if args else ["gtk-launch", desktop_id]
        subprocess.Popen(cmd, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ToolResult(ok=True, output=f"Launched {desktop_id}")
    except OSError as e:
        return ToolResult(ok=False, output=f"Could not launch {desktop_id}: {e}")


def close_app(root: Path, name: str, force: bool = False) -> ToolResult:
    try:
        _require("hyprctl", "this needs to run inside a Hyprland session")
        psutil = _psutil()
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    lowered = name.lower().strip()

    if lowered in CRITICAL:
        return ToolResult(ok=False, output=(
            f"Refused: '{name}' is a critical system process. Closing it "
            f"would crash the session or force a logout."
        ))

    protected = _protected_pids()
    windows = _find(name)
    pids = {c.get("pid") for c in windows if c.get("pid")}
    procs = [p for p in _find_procs(psutil, name) if p.pid not in pids]
    if not windows and not procs:
        return ToolResult(ok=False, output=(
            f"Nothing running matches '{name}'. Use list_apps to see what is open."
        ))

    closed, forced, skipped, failed = [], [], [], []

    for c in windows:
        pid = c.get("pid")
        addr = c.get("address")
        try:
            pname = psutil.Process(pid).name().lower() if pid else ""
        except Exception:
            pname = c.get("class", "").lower()
        if pname in CRITICAL:
            skipped.append(f"{pname} (critical)")
            continue
        if pid in protected:
            skipped.append(f"{pname} pid {pid} (this is Eunoia's own session)")
            continue

        _dispatch_lua(f'hl.dsp.window.close({{ window = "address:{addr}" }})', "closewindow", f"address:{addr}")
        deadline = time.monotonic() + GRACEFUL_WAIT
        gone = False
        while time.monotonic() < deadline:
            if not any(w.get("address") == addr for w in _clients()):
                gone = True
                break
            time.sleep(0.3)
        if gone:
            closed.append(f"{pname} pid {pid}")
            continue
        if force and pid:
            try:
                psutil.Process(pid).kill()
                forced.append(f"{pname} pid {pid}")
            except Exception as e:
                failed.append(f"{pname} pid {pid}: {e}")
        else:
            failed.append(
                f"{pname} pid {pid} did not close in {GRACEFUL_WAIT:.0f}s "
                f"(it may be asking about unsaved work) — retry with force=true"
            )

    for proc in procs:
        try:
            pname = (proc.name() or "").lower()
        except Exception:
            continue
        if pname in CRITICAL:
            skipped.append(f"{pname} (critical)")
            continue
        if proc.pid in protected:
            skipped.append(f"{pname} pid {proc.pid} (this is Eunoia's own session)")
            continue
        try:
            proc.terminate()
            try:
                proc.wait(timeout=GRACEFUL_WAIT)
                closed.append(f"{pname} pid {proc.pid}")
                continue
            except psutil.TimeoutExpired:
                pass
            if force:
                proc.kill()
                proc.wait(timeout=3)
                forced.append(f"{pname} pid {proc.pid}")
            else:
                failed.append(f"{pname} pid {proc.pid} did not close — retry with force=true")
        except psutil.NoSuchProcess:
            closed.append(f"{pname} pid {proc.pid}")
        except psutil.AccessDenied:
            failed.append(f"{pname} pid {proc.pid}: access denied")
        except Exception as e:
            failed.append(f"{pname} pid {proc.pid}: {e}")

    lines = []
    if closed:
        lines.append("Closed: " + ", ".join(closed))
    if forced:
        lines.append("Force-killed: " + ", ".join(forced))
    if skipped:
        lines.append("Skipped: " + ", ".join(skipped))
    if failed:
        lines.append("Failed: " + "; ".join(failed))
    return ToolResult(ok=bool(closed or forced), output="\n".join(lines) or "Nothing done.")


def focus_app(root: Path, name: str) -> ToolResult:
    try:
        _require("hyprctl", "this needs to run inside a Hyprland session")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    matches = _find(name)
    if not matches:
        return _not_found(name)
    c = matches[0]
    addr = c.get("address")
    res = _dispatch_lua(f'hl.dsp.focus({{ window = "address:{addr}" }})', "focuswindow", f"address:{addr}")
    if res.returncode != 0:
        return ToolResult(ok=False, output=f"Could not focus '{c.get('title', name)[:60]}': {res.stderr.strip()}")
    return ToolResult(ok=True, output=f"Focused \"{c.get('title', name)[:60]}\"")


def window_control(root: Path, name: str, action: str) -> ToolResult:
    try:
        _require("hyprctl", "this needs to run inside a Hyprland session")
    except RuntimeError as e:
        return ToolResult(ok=False, output=str(e))
    verb = action.lower().strip()
    valid = {"minimize", "maximize", "restore", "hide", "show"}
    if verb not in valid:
        return ToolResult(ok=False, output=f"action must be one of: {', '.join(sorted(valid))}")

    if verb == "show":
        _dispatch_lua('hl.dsp.workspace.toggle_special("minimized")', "togglespecialworkspace", "minimized")
        return ToolResult(ok=True, output=(
            "Restored the 'minimized' scratchpad. Note: Hyprland has no per-window "
            "minimize state, so this brings back every window parked there, not just one."
        ))

    matches = _find(name)
    if not matches:
        return _not_found(name)
    c = matches[0]
    addr = c.get("address")
    title = c.get("title", name)[:60]

    if verb in ("minimize", "hide"):
        _dispatch_lua(
            f'hl.dsp.window.move({{ window = "address:{addr}", workspace = "special:minimized", follow = false }})',
            "movetoworkspacesilent", f"special:minimized,address:{addr}",
        )
        return ToolResult(ok=True, output=(
            f"Sent \"{title}\" to the minimized scratchpad. Note: this is a shared "
            f"space across every minimized window, not true per-window state like Windows."
        ))

    if verb == "maximize":
        if not c.get("fullscreen"):
            _dispatch_lua(f'hl.dsp.window.fullscreen({{ window = "address:{addr}", mode = "maximized" }})',
                         "fullscreen", "1")
        return ToolResult(ok=True, output=f"Maximized \"{title}\" (keeps gaps/borders, unlike true fullscreen).")

    if verb == "restore":
        if c.get("fullscreen"):
            _dispatch_lua(f'hl.dsp.window.fullscreen({{ window = "address:{addr}", mode = "maximized" }})',
                         "fullscreen", "0")
        elif c.get("floating"):
            _dispatch_lua(f'hl.dsp.window.float({{ window = "address:{addr}", action = "toggle" }})',
                         "togglefloating", f"address:{addr}")
        return ToolResult(ok=True, output=f"Restored \"{title}\" to its tiled layout.")

    return ToolResult(ok=False, output=f"'{verb}' has no equivalent in a tiling window manager.")


TOOLS = [
    Tool(
        name="list_apps", fn=list_apps, writes=False, local_only=True,
        description=(
            "List applications running on this computer, with PID, memory and "
            "window title. Use it before closing or focusing anything, so you "
            "act on what is actually open rather than a guess."
        ),
        params={
            "windowed": ("boolean", "Only apps with a visible window. Default true.", False),
            "name": ("string", "Filter by app or window name. Optional.", False),
        },
    ),
    Tool(
        name="open_app", fn=open_app, writes=True, local_only=True,
        description=(
            "Launch an application. Accepts a friendly name (terminal, files, "
            "chrome, vscode, discord, browser), a .desktop id, or a binary on PATH."
        ),
        params={
            "name": ("string", "App to open, e.g. 'terminal' or 'code'.", True),
            "args": ("string", "Arguments to pass, e.g. a file to open. Optional.", False),
        },
    ),
    Tool(
        name="close_app", fn=close_app, writes=True, local_only=True,
        description=(
            "Close a running application by name. Asks it to close first so it "
            "can prompt about unsaved work; set force only if that fails and "
            "the user accepts losing unsaved changes. Critical system processes "
            "and Eunoia's own session are always refused."
        ),
        params={
            "name": ("string", "App to close, e.g. 'firefox' or 'discord'.", True),
            "force": ("boolean", "Kill it if it will not close. Default false.", False),
        },
    ),
    Tool(
        name="focus_app", fn=focus_app, writes=True, local_only=True,
        description="Bring an application's window to the front.",
        params={"name": ("string", "App or window title to focus.", True)},
    ),
    Tool(
        name="window_control", fn=window_control, writes=True, local_only=True,
        description=(
            "Minimise, maximise, restore, hide or show an application's window. "
            "Hyprland is a tiling compositor: 'minimize'/'hide' park the window in "
            "a shared scratchpad rather than true per-window state, and 'show' "
            "restores everything in that scratchpad at once."
        ),
        params={
            "name": ("string", "App or window title.", True),
            "action": ("string", "minimize | maximize | restore | hide | show", True),
        },
    ),
]


def _plan_close(root: Path, name: str, force: bool = False) -> str:
    lowered = name.lower().strip()
    if lowered in CRITICAL:
        return f"REFUSED: '{name}' is a critical system process."
    try:
        psutil = _psutil()
    except RuntimeError as e:
        return str(e)

    protected = _protected_pids()
    windows = _find(name)
    procs = _find_procs(psutil, name)
    if not windows and not procs:
        return f"Nothing running matches '{name}'."

    lines = []
    for c in windows:
        pid = c.get("pid")
        try:
            pname = psutil.Process(pid).name() if pid else c.get("class", "")
        except Exception:
            pname = c.get("class", "")
        title = c.get("title", "")
        if pname.lower() in CRITICAL:
            lines.append(f"  skip  {pname} (critical)")
        elif pid in protected:
            lines.append(f"  skip  {pname} pid {pid} (Eunoia's own session)")
        else:
            lines.append(f"  close {pname} pid {pid}  \"{title[:50]}\"")
    verb = "FORCE KILL" if force else "close"
    return f"Would {verb} {len(lines)} window(s):\n" + "\n".join(lines)


def _plan_open(root: Path, name: str, args: str = "") -> str:
    key = name.lower().strip()
    if key == "browser":
        return "Would open the default browser (xdg-settings get default-web-browser)"
    target = ALIASES.get(key, name.strip())
    if target.endswith(".desktop"):
        return f"Would launch desktop entry {target}" + (f" {args}" if args else "")
    resolved = shutil.which(target)
    if not resolved and not Path(target).exists():
        return f"'{target}' was not found on PATH."
    return f"Would launch {resolved or target}" + (f" {args}" if args else "")


for _t in TOOLS:
    if _t.name == "close_app":
        _t.plan = _plan_close
    elif _t.name == "open_app":
        _t.plan = _plan_open
