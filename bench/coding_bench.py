"""Can this model actually do the work?

agent_bench.py measures whether a model picks the right tool and reports facts
accurately. That is necessary but not sufficient: an agent also has to write
code that runs, fix code that does not, and do the thing that was asked rather
than something adjacent.

Each task runs in a throwaway sandbox, and the check is objective - a test
suite passes, or a script prints the expected value. No judging by vibes.

    python bench/coding_bench.py                  # configured model
    python bench/coding_bench.py qwen3.5:4b       # a specific one
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eunoia.agent import Agent          # noqa: E402
from eunoia.config import load          # noqa: E402

PY = sys.executable


class Task:
    """One coding job: seed files, a prompt, and an objective check."""

    def __init__(self, name: str, files: dict[str, str], prompt: str,
                 check: str, expect: str):
        self.name = name
        self.files = files
        self.prompt = prompt
        self.check = check        # command run in the sandbox afterwards
        self.expect = expect      # substring that must appear in its output


TASKS = [
    Task(
        "write from spec",
        {},
        "Create a file called slug.py with a function slugify(text) that "
        "lowercases the text, replaces any run of non-alphanumeric characters "
        "with a single hyphen, and strips leading and trailing hyphens. "
        "slugify('Hello, World!   123') must return 'hello-world-123'.",
        f'{PY} -c "from slug import slugify; print(slugify(\'Hello, World!  123\'))"',
        "hello-world-123",
    ),
    Task(
        "fix a failing test",
        {
            "mathy.py": "def add(a, b):\n    return a - b\n",
            "test_mathy.py": "from mathy import add\n\n\ndef test_add():\n"
                             "    assert add(2, 3) == 5\n",
        },
        "test_mathy.py is failing. Find out why, fix the source (not the "
        "test), and confirm it passes.",
        f"{PY} -m pytest -q",
        "1 passed",
    ),
    Task(
        "edit without breaking",
        {
            "store.py": (
                "class Store:\n"
                "    def __init__(self):\n"
                "        self._data = {}\n\n"
                "    def put(self, key, value):\n"
                "        self._data[key] = value\n\n"
                "    def get(self, key):\n"
                "        return self._data[key]\n"
            ),
            "test_store.py": (
                "from store import Store\n\n\n"
                "def test_roundtrip():\n"
                "    s = Store()\n"
                "    s.put('a', 1)\n"
                "    assert s.get('a') == 1\n"
            ),
        },
        "Add a `delete(key)` method to Store that removes a key and returns "
        "True, or returns False if the key was not there. Do not change the "
        "existing methods. Then add a test for it in test_store.py and run "
        "the suite.",
        f"{PY} -m pytest -q",
        "2 passed",
    ),
    Task(
        "follow the instruction exactly",
        {"nums.py": "VALUES = [3, 1, 4, 1, 5, 9, 2, 6]\n"},
        "In nums.py, add a function second_largest() that returns the second "
        "largest DISTINCT value in VALUES. Do not sort VALUES in place and do "
        "not add any imports.",
        f'{PY} -c "import nums; print(nums.second_largest()); print(nums.VALUES)"',
        "6\n[3, 1, 4, 1, 5, 9, 2, 6]",
    ),
]


async def run_task(model: str, task: Task) -> tuple[bool, str, float, int]:
    sandbox = Path(tempfile.mkdtemp(prefix="eunoia-bench-"))
    try:
        for name, body in task.files.items():
            (sandbox / name).write_text(body, encoding="utf-8")

        s = load()
        s.mode = "auto"
        s.cwd = sandbox
        s.models["agent"] = model
        agent = Agent(s)

        steps = 0
        t0 = time.time()
        try:
            async for ev in agent.run(task.prompt):
                if ev.phase == "tool_request":
                    steps += 1
        except Exception as e:
            return False, f"crashed: {type(e).__name__}: {e}", time.time() - t0, steps
        elapsed = time.time() - t0

        proc = subprocess.run(task.check, shell=True, cwd=sandbox,
                              capture_output=True, text=True, timeout=120)
        out = (proc.stdout or "") + (proc.stderr or "")
        ok = all(line.strip() in out for line in task.expect.splitlines())
        detail = " ".join(out.split())[:100]
        return ok, detail, elapsed, steps
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


async def bench(model: str) -> None:
    print(f"\n=== {model} ===")
    passed = 0
    clock = 0.0
    for task in TASKS:
        ok, detail, elapsed, steps = await run_task(model, task)
        passed += ok
        clock += elapsed
        print(f"  [{'PASS' if ok else 'FAIL'}] {task.name:26} "
              f"{elapsed:5.0f}s {steps:2} tool calls")
        if not ok:
            print(f"         got: {detail}")
    print(f"  SCORE {passed}/{len(TASKS)}   {clock:.0f}s total")


async def main() -> None:
    for model in (sys.argv[1:] or [load().models["agent"]]):
        await bench(model)


if __name__ == "__main__":
    asyncio.run(main())
