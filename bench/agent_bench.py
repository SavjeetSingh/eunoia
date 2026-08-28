"""Accuracy + speed benchmark for the tool-using agent.

Needs Ollama running; costs real time. Run it when changing the agent model,
the system prompt, or any tool description:

    python bench/agent_bench.py                    # current configured model
    python bench/agent_bench.py qwen2.5-coder:3b   # compare another
"""
from __future__ import annotations

import asyncio
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eunoia.agent import Agent          # noqa: E402
from eunoia.config import load          # noqa: E402

# (prompt, substring the answer must contain, must a tool be used?)
# None for the substring means "any answer"; None for the tool means "either".
CASES: list[tuple[str, str | None, bool | None]] = [
    ("hey", None, False),
    ("thanks!", None, False),
    ("what does the yield keyword do in python?", "generator", False),
    ("what is FAST_MODEL set to in eunoia/config.py?", "qwen2.5-coder:3b", True),
    ("which file defines the ToolCard widget?", "eunoia/widgets/messages.py", True),
    ("how many .tcss files are in this project?", "1", True),
    ("what python version is installed?", "3.14", None),
    ("is this a git repository?", None, None),
]


async def one(model: str, prompt: str, must: str | None, want_tool: bool | None):
    s = load()
    s.mode = "auto"
    s.models["agent"] = model
    agent = Agent(s)
    used: list[str] = []
    answer = ""
    t0 = time.time()
    try:
        async for ev in agent.run(prompt):
            if ev.phase == "tool_request":
                used.append(ev.tool)
            elif ev.phase == "answer":
                answer = ev.text
    except Exception as e:                      # a crash is a failure, not a stop
        answer = f"ERROR {type(e).__name__}: {e}"
    elapsed = time.time() - t0

    tool_ok = True if want_tool is None else (bool(used) == want_tool)
    fact_ok = True if must is None else (must.lower() in answer.lower())
    return (tool_ok and fact_ok), used, answer, elapsed


async def bench(model: str, runs: int = 1) -> float:
    print(f"\n=== {model} ===")
    passed = total = 0
    clock = 0.0
    for prompt, must, want_tool in CASES:
        marks = []
        for _ in range(runs):
            ok, used, answer, elapsed = await one(model, prompt, must, want_tool)
            marks.append(ok)
            clock += elapsed
            passed += ok
            total += 1
        flag = "PASS" if all(marks) else ("FLAKY" if any(marks) else "FAIL")
        tool = (used or ["-"])[0]
        print(f"  [{flag:5}] {prompt[:40]:42} {tool[:12]:13} {answer[:44]!r}")
    print(f"  SCORE {passed}/{total}   {clock:.0f}s total   {clock / max(total,1):.1f}s per turn")
    return passed / max(total, 1)


async def main() -> None:
    models = sys.argv[1:] or [load().models["agent"]]
    try:
        for m in models:
            await bench(m)
    finally:
        shutil.rmtree(Path.cwd() / ".eunoia", ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
