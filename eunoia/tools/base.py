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
    needs_root: bool = True       # fn takes `root` as its first argument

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

    def preview(self, args: dict) -> str:
        """One-line human summary shown in the approval modal."""
        bits = []
        for k, v in args.items():
            s = str(v).replace("\n", "⏎")
            bits.append(f"{k}={s[:60]}{'…' if len(s) > 60 else ''}")
        return f"{self.name}({', '.join(bits)})"
