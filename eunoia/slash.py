"""Slash commands handled locally, without touching the model."""
from __future__ import annotations

from dataclasses import dataclass

from .config import MODES, PERSONAS


@dataclass
class Command:
    name: str
    args: str
    help: str


COMMANDS: dict[str, str] = {
    "help": "Show this list",
    "mode": "Switch permission mode: /mode readonly|confirm|auto",
    "model": "Open the model picker, or /model <persona|provider:model> directly",
    "tools": "List the tools Eunoia can use right now",
    "providers": "Show every model provider and whether its key is set",
    "keys": "Show which API keys are loaded, and from where",
    "tuning": "Show the tuning profile in use for the current model",
    "theme": "Switch the colour theme: /theme dark|light",
    "voice": "Voice: /voice on|off|in|out, or /voice voice <name> to change it",
    "models": "List models a provider offers: /models openai",
    "diff": "Show the working-tree diff",
    "status": "Show git status",
    "commit": "Draft a commit message from the staged diff and commit it",
    "review": "Review the current diff for bugs",
    "tree": "Show the project tree",
    "graph": "Rebuild the code graph and show what it knows",
    "run": "Run a shell command directly: /run pytest -q",
    "undo": "Roll back the last file change Eunoia made",
    "resume": "Continue an earlier session: /resume, or /resume <id>",
    "sessions": "List saved sessions in this project",
    "compact": "Summarise the conversation so far to free up context",
    "clear": "Clear the transcript and forget the conversation",
    "quit": "Exit Eunoia",
}

# Slash commands that are really just canned prompts to the agent.
PROMPTS: dict[str, str] = {
    "commit": (
        "Call git_diff with staged=true to see the staged changes. If nothing is "
        "staged, call git_diff with staged=false instead. Then call git_log to match "
        "the repo's style, write a concise commit message, and call git_commit with it."
    ),
    "review": (
        "Call git_diff to see the current changes, then review them for bugs, "
        "edge cases and mistakes. Be specific and cite file and line."
    ),
    "diff": "Call git_diff and summarise what changed, file by file.",
    "status": "Call git_status and tell me the state of the repo.",
    "tree": "Call tree to show the project layout, then describe the structure briefly.",
}


def split(text: str) -> tuple[str, str]:
    body = text[1:].strip()
    if not body:
        return "", ""
    head, _, rest = body.partition(" ")
    return head.lower(), rest.strip()


def suggestions(prefix: str) -> list[str]:
    p = prefix.lstrip("/").lower()
    return [f"/{c}" for c in COMMANDS if c.startswith(p)]


def score_path(rel: str, needle: str) -> int | None:
    """Rank a path against what the user has typed after '@'.

    Exact prefix on the filename wins, then filename substring, then a
    subsequence match anywhere in the path - so 'ewm' finds
    'eunoia/widgets/messages.py'. None means no match.
    """
    if not needle:
        return 0
    rel_l, need = rel.lower(), needle.lower()
    name = rel_l.rsplit("/", 1)[-1]

    if name.startswith(need):
        return 0
    if rel_l.startswith(need):
        return 1
    if need in name:
        return 2
    if need in rel_l:
        return 3

    i = 0                      # subsequence over the whole path
    for ch in rel_l:
        if i < len(need) and ch == need[i]:
            i += 1
    return 4 if i == len(need) else None


def help_text() -> str:
    rows = [f"  /{name:<9} {desc}" for name, desc in COMMANDS.items()]
    return (
        "commands\n" + "\n".join(rows)
        + "\n\nmodes    " + " · ".join(MODES)
        + "\npersonas " + " · ".join(PERSONAS)
        + "\n\n  @path/to/file    pull a file in (tab completes)"
        + "\n  ctrl+o           model picker   ·   ctrl+g  talk"
        + "\n  ctrl+z           undo the last file change"
        + "\n  ctrl+l           clear   ·   ctrl+r  mode   ·   ctrl+c  quit"
    )
