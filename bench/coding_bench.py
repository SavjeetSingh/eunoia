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
                 check: str, expect: str, needs=None):
        self.name = name
        self.files = files
        self.prompt = prompt
        self.check = check        # command run in the sandbox afterwards
        self.expect = expect      # substring that must appear in its output
        self.needs = needs        # callable -> "" if runnable, else why not


WEB_DIR = Path(__file__).resolve().parent / "web"
WEB_CHECK = WEB_DIR / "check_todo.js"


def web_ready() -> str:
    """Empty when the DOM tasks can run, otherwise why they cannot."""
    if shutil.which("node") is None:
        return "node not on PATH"
    if not (WEB_DIR / "node_modules" / "jsdom").is_dir():
        return "jsdom missing - run: cd bench/web && npm install"
    return ""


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
    # The Python tasks above are all one function in one file, and a 7B can
    # score well on them while still shipping a page whose buttons do nothing.
    # This task exists because that actually happened: the model wrote a
    # filter that looped over every todo and only ever restyled the last DOM
    # node. It reads as finished code. Only running it shows otherwise.
    Task(
        "wire up a web page",
        {},
        "Create index.html: a complete, self-contained todo page (HTML, CSS "
        "and JS all in the one file, no frameworks, no CDN links). Use "
        "exactly these ids and classes so it can be tested automatically:\n"
        "  - a text input with id 'new-todo', and an add button with id 'add'\n"
        "  - a list <ul id='list'> whose direct children are <li> items\n"
        "  - every item contains a control with class 'toggle' and a button "
        "with class 'delete', and the <li> itself carries the class 'done' "
        "while that item is completed\n"
        "  - three filter buttons with ids 'f-all', 'f-active', 'f-done'\n"
        "Behaviour: adding appends an item; clicking .toggle flips done; "
        "clicking .delete removes that one item; each filter shows only the "
        "matching items, and the chosen filter stays applied when items are "
        "later added, toggled or deleted; the list persists to localStorage "
        "under the key 'todos' as a JSON array. Item text must be inserted "
        "as text, never as HTML.",
        f'node "{WEB_CHECK}" index.html',
        "ALL CHECKS PASSED",
        needs=web_ready,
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
        errors: list[str] = []
        t0 = time.time()
        try:
            async for ev in agent.run(task.prompt):
                if ev.phase == "tool_request":
                    steps += 1
                elif ev.phase == "error":
                    errors.append(ev.text or "")
        except Exception as e:
            return False, f"crashed: {type(e).__name__}: {e}", time.time() - t0, steps
        elapsed = time.time() - t0

        proc = subprocess.run(task.check, shell=True, cwd=sandbox,
                              capture_output=True, text=True, timeout=120)
        out = (proc.stdout or "") + (proc.stderr or "")
        ok = all(line.strip() in out for line in task.expect.splitlines())
        detail = " ".join(out.split())[:100]
        # A provider that never answered is not a model that scored zero, so
        # say which one it was.
        if not ok and errors:
            detail = "agent error: " + " | ".join(errors)[:160]
        return ok, detail, elapsed, steps
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


async def bench(model: str) -> None:
    print(f"\n=== {model} ===")
    passed = 0
    clock = 0.0
    for task in TASKS:
        if task.needs and (why := task.needs()):
            print(f"  [SKIP] {task.name:26} {why}")
            continue
        ok, detail, elapsed, steps = await run_task(model, task)
        passed += ok
        clock += elapsed
        print(f"  [{'PASS' if ok else 'FAIL'}] {task.name:26} "
              f"{elapsed:5.0f}s {steps:2} tool calls")
        if not ok:
            print(f"         got: {detail}")
    ran = sum(1 for t in TASKS if not (t.needs and t.needs()))
    print(f"  SCORE {passed}/{ran}   {clock:.0f}s total")


async def main() -> None:
    for model in (sys.argv[1:] or [load().models["agent"]]):
        await bench(model)


if __name__ == "__main__":
    asyncio.run(main())
