"""Tool primitives shared by every tool module."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

# param name -> (json type, description, required)
ParamSpec = dict[str, tuple[str, str, bool]]


@dataclass
class ToolResult:
    ok: bool
    output: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    description: str
    fn: Callable[..., ToolResult]
    params: ParamSpec = field(default_factory=dict)
    writes: bool = False          # mutates the filesystem or runs a command
    # Touches the desktop, other applications, or whatever is on screen.
    # Only ever offered to a model running on this machine.
    local_only: bool = False
    needs_root: bool = True       # fn takes `root` as its first argument
    # Optional: (root, args) -> a description of what this call would actually
    # affect, resolved against live state. Shown in the approval modal, so the
    # user approves the real consequence rather than the arguments.
    plan: Callable[..., str] | None = None

    def schema(self) -> dict:
        props = {
            k: {"type": t, "description": d} for k, (t, d, _r) in self.params.items()
        }
        required = [k for k, (_t, _d, r) in self.params.items() if r]
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                },
            },
        }

    def foresee(self, root, args: dict) -> str:
        """What this call would do, if the tool can work it out."""
        if self.plan is None:
            return ""
        try:
            return self.plan(root, **{k: v for k, v in args.items()
                                      if k in self.params})
        except Exception:
            return ""

    def preview(self, args: dict) -> str:
        """One-line human summary shown in the approval modal."""
        bits = []
        for k, v in args.items():
            s = str(v).replace("\n", "⏎")
            bits.append(f"{k}={s[:60]}{'…' if len(s) > 60 else ''}")
        return f"{self.name}({', '.join(bits)})"
