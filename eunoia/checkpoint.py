"""File checkpoints.

Every mutating tool call snapshots the files it is about to touch, so a bad
edit is one /undo away. This matters most in auto mode, and in projects that
are not git repositories - where nothing else would catch it.
"""
from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

DIR = ".eunoia/checkpoints"
KEEP = 30


@dataclass
class Checkpoint:
    seq: int
    label: str          # the tool call that caused it
    when: float
    # project-relative path -> saved copy, or None if the file did not exist
    files: dict[str, Path | None] = field(default_factory=dict)

    @property
    def summary(self) -> str:
        names = ", ".join(sorted(self.files)) or "nothing"
        return f"#{self.seq}  {self.label} → {names}"


class Checkpoints:
    """A session's undo stack."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.store = root / DIR
        self.stack: list[Checkpoint] = []
        self._seq = 0

    # ------------------------------------------------------------------ take
    def take(self, label: str, paths: list[str]) -> Checkpoint | None:
        """Snapshot `paths` before they are modified."""
        real = [p for p in dict.fromkeys(paths) if p]
        if not real:
            return None

        self._seq += 1
        cp = Checkpoint(seq=self._seq, label=label, when=time.time())
        slot = self.store / f"{self._seq:04d}"

        for rel in real:
            src = (self.root / rel).resolve()
            try:
                src.relative_to(self.root.resolve())
            except ValueError:
                continue          # outside the project; the tools refuse it anyway
            if src.is_file():
                slot.mkdir(parents=True, exist_ok=True)
                dst = slot / src.name
                # Two files can share a basename; disambiguate by index.
                if dst.exists():
                    dst = slot / f"{len(list(slot.iterdir()))}_{src.name}"
                try:
                    shutil.copy2(src, dst)
                    cp.files[rel] = dst
                except OSError:
                    continue
            else:
                cp.files[rel] = None      # it did not exist: undo means delete

        if not cp.files:
            self._seq -= 1
            return None

        self.stack.append(cp)
        self._prune()
        return cp

    # ------------------------------------------------------------------ undo
    def undo(self) -> tuple[Checkpoint, list[str]] | None:
        """Roll back the most recent checkpoint. Returns (cp, what changed)."""
        if not self.stack:
            return None
        cp = self.stack.pop()
        done: list[str] = []
        for rel, saved in cp.files.items():
            target = self.root / rel
            try:
                if saved is None:
                    if target.is_file():
                        target.unlink()
                        done.append(f"removed {rel}")
                elif saved.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(saved, target)
                    done.append(f"restored {rel}")
            except OSError as e:
                done.append(f"could not restore {rel}: {e}")
        return cp, done

    def _prune(self) -> None:
        while len(self.stack) > KEEP:
            old = self.stack.pop(0)
            for saved in old.files.values():
                if saved is not None:
                    try:
                        shutil.rmtree(saved.parent, ignore_errors=True)
                    except OSError:
                        pass

    def clear(self) -> None:
        self.stack.clear()
        shutil.rmtree(self.store, ignore_errors=True)


# Which argument of each mutating tool names the file it will touch.
TOUCHES: dict[str, str] = {
    "write_file": "path",
    "edit_file": "path",
}


def targets(tool_name: str, args: dict) -> list[str]:
    """Files a tool call is about to modify, if we can tell statically."""
    key = TOUCHES.get(tool_name)
    if key and isinstance(args.get(key), str):
        return [args[key]]
    return []
