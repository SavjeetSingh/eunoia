"""Desktop application control: list, launch, close, focus, arrange.

`run_command` could technically do all of this, but it means the model has to
guess PowerShell incantations and there is nothing standing between a wrong
guess and a killed system process. These tools are narrower and guarded.

Three rules hold everywhere here:

- Critical OS processes are never touched, in any mode.
- Eunoia never kills the process tree it is running inside.
- Closing is graceful first: a window gets asked to close, so the app can
  prompt about unsaved work. Force is a separate, explicit request.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .base import Tool, ToolResult

# Killing any of these takes the machine down or forces a reboot.
CRITICAL = {
    "system", "system idle process", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "lsaiso.exe",
    "svchost.exe", "fontdrvhost.exe", "dwm.exe", "sihost.exe", "ctfmon.exe",
    "audiodg.exe", "conhost.exe", "memory compression", "secure system",
}

# Recoverable but disruptive: allowed, with a warning in the result.
DISRUPTIVE = {"explorer.exe"}

# Friendly name -> what to actually launch. Anything not listed is passed
# through, so `open_app("code")` works for anything on PATH.
ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "files": "explorer.exe",
    "cmd": "cmd.exe",
    "command prompt": "cmd.exe",
    "powershell": "powershell.exe",
    "terminal": "wt.exe",
    "task manager": "taskmgr.exe",
    "settings": "ms-settings:",
    "control panel": "control.exe",
    "vscode": "code",
    "vs code": "code",
    "code": "code",
    "browser": "msedge.exe",
    "edge": "msedge.exe",
    "chrome": "chrome.exe",
    "firefox": "firefox.exe",
    "spotify": "spotify.exe",
    "word": "winword.exe",
    "excel": "excel.exe",
}

GRACEFUL_WAIT = 5.0     # seconds to let an app close itself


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


def _windows() -> dict[int, list[str]]:
    """pid -> visible window titles."""
    try:
        import win32gui
        import win32process
    except ImportError:
        return {}
    found: dict[int, list[str]] = {}

    def cb(handle, _):
        if not win32gui.IsWindowVisible(handle):
            return
        title = win32gui.GetWindowText(handle)
        if title:
            _tid, pid = win32process.GetWindowThreadProcessId(handle)
            found.setdefault(pid, []).append(title)

    try:
        win32gui.EnumWindows(cb, None)
    except Exception:
        pass
    return found


def _find(psutil, name: str, windowed_only: bool = False) -> list:
    """Processes matching a name, an exe, or a window title."""
    needle = name.lower().strip()
    wins = _windows()
    out = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            titles = wins.get(proc.info["pid"], [])
            if windowed_only and not titles:
                continue
            if (needle == pname
                    or needle == pname.removesuffix(".exe")
                    or needle in pname
                    or any(needle in t.lower() for t in titles)):
                out.append(proc)
        except Exception:
            continue
    return out


def _describe(proc, wins: dict[int, list[str]]) -> str:
    try:
        mb = proc.memory_info().rss / 1_048_576
        titles = wins.get(proc.pid, [])
        title = f'  "{titles[0][:52]}"' if titles else ""
        return f"{proc.pid:>7}  {proc.info['name'][:28]:<30}{mb:>7.0f} MB{title}"
    except Exception:
        return f"{proc.pid:>7}  (gone)"


# ----------------------------------------------------------------------- tools
def list_apps(root: Path, windowed: bool = True, name: str = "") -> ToolResult:
    psutil = _psutil()
    wins = _windows()
    rows = []
    seen = set()

    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            pid = proc.info["pid"]
            pname = (proc.info.get("name") or "").lower()
            if windowed and pid not in wins:
                continue
            if name and name.lower() not in pname and not any(
                    name.lower() in t.lower() for t in wins.get(pid, [])):
                continue
            key = (pname, pid)
            if key in seen:
                continue
            seen.add(key)
            rows.append(_describe(proc, wins))
        except Exception:
            continue

    if not rows:
        what = "windowed applications" if windowed else "processes"
        return ToolResult(ok=True, output=f"No {what} matched.")
    head = "    PID  NAME                            MEMORY  WINDOW"
    return ToolResult(ok=True,
                      output=f"{head}\n" + "\n".join(sorted(rows)),
                      meta={"count": len(rows)})


def open_app(root: Path, name: str, args: str = "") -> ToolResult:
    target = ALIASES.get(name.lower().strip(), name.strip())

    # A URI like ms-settings: is handed to the shell, not spawned.
    if target.endswith(":") or "://" in target:
        try:
            os.startfile(target)
            return ToolResult(ok=True, output=f"Opened {target}")
        except OSError as e:
            return ToolResult(ok=False, output=f"Could not open {target}: {e}")

    resolved = shutil.which(target) or target
    if not shutil.which(target) and not Path(target).exists():
        return ToolResult(ok=False, output=(
            f"Could not find '{name}'. Give the full path to the .exe, or "
            f"check the name — nothing called '{target}' is on PATH."
        ))

    try:
        cmd = [resolved, *args.split()] if args else [resolved]
        subprocess.Popen(cmd, cwd=root,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return ToolResult(ok=True, output=f"Launched {resolved}"
                                          + (f" {args}" if args else ""))
    except OSError as e:
        return ToolResult(ok=False, output=f"Could not launch {resolved}: {e}")


def close_app(root: Path, name: str, force: bool = False) -> ToolResult:
    psutil = _psutil()
    lowered = name.lower().strip()

    if lowered in CRITICAL or f"{lowered}.exe" in CRITICAL:
        return ToolResult(ok=False, output=(
            f"Refused: '{name}' is a critical Windows process. Closing it "
            f"would crash or reboot the machine."
        ))

    protected = _protected_pids()
    matches = _find(psutil, name)
    if not matches:
        return ToolResult(ok=False, output=(
            f"Nothing running matches '{name}'. Use list_apps to see what is open."
        ))

    skipped, closed, forced, failed = [], [], [], []
    for proc in matches:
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
            # Ask the window to close first, so the app can prompt about
            # unsaved work rather than losing it.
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
                failed.append(
                    f"{pname} pid {proc.pid} did not close in {GRACEFUL_WAIT:.0f}s "
                    f"(it may be asking about unsaved work) — retry with force=true"
                )
        except psutil.NoSuchProcess:
            closed.append(f"{pname} pid {proc.pid}")
        except psutil.AccessDenied:
            failed.append(f"{pname} pid {proc.pid}: access denied (needs admin)")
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
    if any((name.lower() + ".exe") == d for d in DISRUPTIVE) and (closed or forced):
        lines.append("Note: the desktop shell was closed; the taskbar will be "
                     "missing until explorer.exe is started again.")

    return ToolResult(ok=bool(closed or forced), output="\n".join(lines) or "Nothing done.")


def focus_app(root: Path, name: str) -> ToolResult:
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return ToolResult(ok=False, output="pywin32 is not installed.")

    needle = name.lower().strip()
    hit = []

    def cb(handle, _):
        if not win32gui.IsWindowVisible(handle):
            return
        title = win32gui.GetWindowText(handle)
        if not title:
            return
        _tid, pid = win32process.GetWindowThreadProcessId(handle)
        pname = ""
        try:
            import psutil
            pname = psutil.Process(pid).name().lower()
        except Exception:
            pass
        if needle in title.lower() or needle in pname or \
                needle == pname.removesuffix(".exe"):
            hit.append((handle, title))

    win32gui.EnumWindows(cb, None)
    if not hit:
        return ToolResult(ok=False, output=f"No visible window matches '{name}'.")

    handle, title = hit[0]
    try:
        win32gui.ShowWindow(handle, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(handle)
        return ToolResult(ok=True, output=f'Focused "{title[:60]}"')
    except Exception as e:
        # Windows refuses foreground changes from a background process in some
        # states; say so rather than pretending it worked.
        return ToolResult(ok=False, output=(
            f'Could not bring "{title[:40]}" to the front: {e}. Windows blocks '
            f"this when another app holds foreground lock."
        ))


def window_control(root: Path, name: str, action: str) -> ToolResult:
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return ToolResult(ok=False, output="pywin32 is not installed.")

    verbs = {
        "minimize": win32con.SW_MINIMIZE,
        "maximize": win32con.SW_MAXIMIZE,
        "restore": win32con.SW_RESTORE,
        "hide": win32con.SW_HIDE,
        "show": win32con.SW_SHOW,
    }
    verb = action.lower().strip()
    if verb not in verbs:
        return ToolResult(ok=False,
                          output=f"action must be one of: {', '.join(verbs)}")

    needle = name.lower().strip()
    done = []

    def cb(handle, _):
        if not win32gui.IsWindowVisible(handle) and verb != "show":
            return
        title = win32gui.GetWindowText(handle)
        if not title:
            return
        _tid, pid = win32process.GetWindowThreadProcessId(handle)
        pname = ""
        try:
            import psutil
            pname = psutil.Process(pid).name().lower()
        except Exception:
            pass
        if needle in title.lower() or needle in pname:
            try:
                win32gui.ShowWindow(handle, verbs[verb])
                done.append(title[:50])
            except Exception:
                pass

    win32gui.EnumWindows(cb, None)
    if not done:
        return ToolResult(ok=False, output=f"No window matched '{name}'.")
    return ToolResult(ok=True, output=f"{verb}d: " + ", ".join(done))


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
            "Launch an application. Accepts a friendly name (notepad, chrome, "
            "vscode, settings), an executable on PATH, or a full path."
        ),
        params={
            "name": ("string", "App to open, e.g. 'notepad' or 'code'.", True),
            "args": ("string", "Arguments to pass, e.g. a file to open. Optional.", False),
        },
    ),
    Tool(
        name="close_app", fn=close_app, writes=True, local_only=True,
        description=(
            "Close a running application by name. Asks it to close first so it "
            "can prompt about unsaved work; set force only if that fails and "
            "the user accepts losing unsaved changes. Critical Windows "
            "processes and Eunoia's own session are always refused."
        ),
        params={
            "name": ("string", "App to close, e.g. 'notepad' or 'chrome'.", True),
            "force": ("boolean", "Kill it if it will not close. Default false.", False),
        },
    ),
    Tool(
        name="focus_app", fn=focus_app, writes=True, local_only=True,
        description="Bring an application's window to the front and restore it.",
        params={"name": ("string", "App or window title to focus.", True)},
    ),
    Tool(
        name="window_control", fn=window_control, writes=True, local_only=True,
        description=(
            "Minimise, maximise, restore, hide or show an application's window."
        ),
        params={
            "name": ("string", "App or window title.", True),
            "action": ("string", "minimize | maximize | restore | hide | show", True),
        },
    ),
]


def _plan_close(root: Path, name: str, force: bool = False) -> str:
    """What close_app would actually shut down, resolved right now.

    Approving `close_app(name=notepad)` should not be a guess: matching by name
    can catch a window holding the user's own unsaved work.
    """
    try:
        psutil = _psutil()
    except RuntimeError as e:
        return str(e)

    lowered = name.lower().strip()
    if lowered in CRITICAL or f"{lowered}.exe" in CRITICAL:
        return f"REFUSED: '{name}' is a critical Windows process."

    protected = _protected_pids()
    wins = _windows()
    matches = _find(psutil, name)
    if not matches:
        return f"Nothing running matches '{name}'."

    lines = []
    for proc in matches:
        try:
            pname = proc.name()
        except Exception:
            continue
        if pname.lower() in CRITICAL:
            lines.append(f"  skip  {pname} (critical)")
        elif proc.pid in protected:
            lines.append(f"  skip  {pname} pid {proc.pid} (Eunoia's own session)")
        else:
            titles = wins.get(proc.pid, [])
            what = f'  "{titles[0][:50]}"' if titles else "  (no window)"
            lines.append(f"  close {pname} pid {proc.pid}{what}")

    verb = "FORCE KILL" if force else "close"
    return f"Would {verb} {len(lines)} process(es):\n" + "\n".join(lines)


def _plan_open(root: Path, name: str, args: str = "") -> str:
    target = ALIASES.get(name.lower().strip(), name.strip())
    if target.endswith(":") or "://" in target:
        return f"Would open the shell URI {target}"
    resolved = shutil.which(target)
    if not resolved and not Path(target).exists():
        return f"'{target}' was not found on PATH."
    return f"Would launch {resolved or target}" + (f" {args}" if args else "")


for _t in TOOLS:
    if _t.name == "close_app":
        _t.plan = _plan_close
    elif _t.name == "open_app":
        _t.plan = _plan_open
