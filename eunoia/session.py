"""Conversation persistence.

Sessions live in .eunoia/sessions/ as one JSON file each, so a conversation
survives quitting and can be picked back up with /resume.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

DIR = ".eunoia/sessions"
KEEP = 40          # most recent sessions retained on disk
TITLE_CHARS = 60


def _dir(root: Path) -> Path:
    d = root / DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class SessionInfo:
    sid: str
    title: str
    turns: int
    updated: float
    path: Path

    @property
    def age(self) -> str:
        secs = max(0, time.time() - self.updated)
        if secs < 90:
            return "just now"
        if secs < 3600:
            return f"{int(secs // 60)}m ago"
        if secs < 86400:
            return f"{int(secs // 3600)}h ago"
        return f"{int(secs // 86400)}d ago"


def new_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def title_from(history: list[dict]) -> str:
    """First thing the user actually said, trimmed."""
    for m in history:
        if m.get("role") == "user":
            text = " ".join(str(m.get("content", "")).split())
            if text:
                return text[:TITLE_CHARS] + ("…" if len(text) > TITLE_CHARS else "")
    return "(empty)"


def save(root: Path, sid: str, history: list[dict], notes: list[str] | None = None) -> Path:
    """Write the conversation. Called after every completed turn."""
    p = _dir(root) / f"{sid}.json"
    payload = {
        "id": sid,
        "cwd": str(root),
        "updated": time.time(),
        "title": title_from(history),
        "history": history,
        "notes": notes or [],   # compaction summaries, oldest first
    }
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    tmp.replace(p)   # atomic, so an interrupted write cannot corrupt a session
    _prune(root)
    return p


def load(root: Path, sid: str | None = None) -> tuple[list[dict], list[str], str] | None:
    """Load a session by id, or the most recent one. Returns (history, notes, sid)."""
    if sid is None:
        recent = listing(root)
        if not recent:
            return None
        sid = recent[0].sid
    p = _dir(root) / f"{sid}.json"
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data.get("history", []), data.get("notes", []), data.get("id", sid)


def listing(root: Path, limit: int = 12) -> list[SessionInfo]:
    out: list[SessionInfo] = []
    for p in _dir(root).glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        hist = data.get("history", [])
        out.append(SessionInfo(
            sid=data.get("id", p.stem),
            title=data.get("title") or title_from(hist),
            turns=sum(1 for m in hist if m.get("role") == "user"),
            updated=float(data.get("updated", 0)),
            path=p,
        ))
    out.sort(key=lambda s: s.updated, reverse=True)
    return out[:limit]


def _prune(root: Path) -> None:
    sessions = sorted(_dir(root).glob("*.json"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    for old in sessions[KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass
