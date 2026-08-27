This repo holds two things that share one Ollama backend:

- **`eunoia`** — a full-screen terminal agent with tools ([jump](#eunoia))
- **`aicli`** — one-shot commands for single tasks ([jump](#aicli))

---

# Eunoia

A local AI agent that lives in your terminal. It has tools, so it reads your
files, runs your tests, and inspects your git history instead of guessing.

```powershell
eunoia
```

### Permission modes

Cycle with `ctrl+r`, or `/mode <name>`.

| Mode | Behaviour |
|---|---|
| `readonly` | Write tools are withheld from the model entirely. Nothing can change. |
| `confirm` | **Default.** Every write or command opens an approval modal — `y` / `n`. |
| `auto` | Runs everything unattended, minus a hard deny-list. |

### Tools

| Tool | Writes | What it does |
|---|---|---|
| `read_file` `list_dir` `tree` | · | Look around the project |
| `find_files` `grep` | · | Locate files by glob, search contents by regex |
| `git_status` `git_diff` `git_log` | · | Inspect repo state |
| `graph_query` `graph_explain` `graph_affected` `graph_route` | · | Ask the code graph about structure without opening files |
| `write_file` `edit_file` | ! | Create or modify files |
| `run_command` | ! | Run any shell command |
| `git_commit` | ! | Commit staged work |

Paths are confined to the project directory; `../..` escapes are refused.

### Commands

```
/help                 list everything
/mode readonly|confirm|auto
/model agent|debug|test|frontend|backend|codegen|ask
/commit               read the staged diff, write a message, commit
/review               review the current diff for bugs
/graph                rebuild the code graph and show what it knows
/diff  /status  /tree
/run pytest -q        run a command directly, no model involved
/undo                 roll back the last file change Eunoia made
/resume [id]          continue an earlier session
/sessions             list saved sessions in this project
/compact              summarise the conversation to free up context
/tools  /clear  /quit
```

`@path/to/file` pulls a file into the prompt. Typing `@` fuzzy-matches as you
go — `@ewm` finds `eunoia/widgets/messages.py` — and **tab** accepts the top hit.

### Keys

`ctrl+r` mode · `ctrl+t` tools · `ctrl+z` undo · `ctrl+l` clear ·
`tab` complete · `esc` interrupt · `ctrl+c` quit

### Sessions, undo and context

**Sessions** are saved to `.eunoia/sessions/` after every turn. Eunoia tells
you on launch when there is a recent one; `/resume` picks it back up and
replays the transcript. The last 40 are kept.

**Undo.** Every `write_file` and `edit_file` snapshots the file first, so
`/undo` or `ctrl+z` puts it back — including deleting a file that did not
exist before. This is the only safety net in a project that is not a git repo,
and it matters most in `auto` mode.

**Context.** Ollama defaults `num_ctx` to 2048 and truncates anything longer
*silently*, taking the system prompt with it. Eunoia always sends an explicit
`num_ctx` (16384 by default). The status bar shows `ctx used/total`, amber past
70% and red past 90%. At 70% the older half of the conversation is summarised
into a note and the recent six turns are kept verbatim, so a long session
degrades gracefully instead of quietly losing its head. `/compact` forces it.

### Environment

The briefing tells the agent what it can actually run here — the interpreter
version, `pytest`, `ruff`, npm scripts — so it stops guessing `unittest` in a
pytest project. `run_command` puts the nearest virtualenv first on `PATH`, so
`python -m pytest` means the project's Python, not the system one.

Weights are held in memory between turns (`keep_alive`) and preloaded at
launch, so the first message does not pay a cold start.

### The code graph

Eunoia keeps a graph of the project — every symbol and how they connect —
so it can answer structural questions without reading files to find its way.

It is built by [graphify](https://github.com/Graphify-Labs/graphify) from the
AST via tree-sitter. No model, no API key, no network: it stays as local as
the rest of Eunoia. The graph lives in `graphify-out/` and persists between
sessions.

Two things use it, both automatic:

- **The briefing.** Cluster and hub counts are folded into the system prompt
  at session start, so the model knows the shape of the codebase before it
  calls anything. Costs about 400 characters.
- **The `graph_*` tools.** `graph_query` answers a plain-English structural
  question, `graph_explain` describes one symbol, `graph_affected` shows what
  breaks if you change it, `graph_route` traces how two symbols connect.
  Each answer cites `file:line`, so the follow-up is one targeted `read_file`
  instead of four exploratory ones.

The graph refreshes in the background on start. It is incremental and silent
when nothing moved, so it costs a few seconds at most. `/graph` rebuilds on
demand; `graph = false` in `eunoia.toml` turns the whole thing off.

`graphify-out/` is gitignored — it is generated output, and a fresh clone
rebuilds it on the first run.

### Personas

`agent` is the tool-using mode and runs on `qwen2.5-coder:7b`. It beat
`llama3.1:8b` 6/6 to 4/6 on tool choice and code-reading accuracy, so it is the
default even though it needs Eunoia's fallback tool-call parser. The other
personas (`debug`, `test`, `frontend`, `backend`, `codegen`, `ask`) are plain
chat with no tools, reusing the `aicli-*` profiles.

Configure any of it in `eunoia.toml`.

---

# aicli

One-shot commands. Each task is handled by a small model served by
[Ollama](https://ollama.com).

| Command | Task | Backing model |
|---|---|---|
| `aicli debug`    | root-cause a bug, give a fix   | qwen2.5-coder:7b |
| `aicli test`     | generate a test suite         | qwen2.5-coder:7b |
| `aicli frontend` | UI / React / CSS              | qwen2.5-coder:7b |
| `aicli backend`  | APIs / DB / system design     | qwen2.5-coder:7b |
| `aicli codegen`  | generate complete code        | qwen2.5-coder:7b |
| `aicli ask`      | general Q&A                   | llama3.1:8b |

All six `qwen` commands share one set of weights on disk; only the system
prompt differs (defined in `modelfiles/`).

## Install

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
aicli setup          # creates the aicli-* profiles in Ollama
aicli models         # verify
```

## Use

```powershell
aicli codegen "python LRU cache with TTL"
aicli debug "why KeyError here" -f app/handler.py
pytest 2>&1 | aicli debug "these fail"
aicli test "cover edge cases" -f aicli/context.py
aicli ask "asyncio.gather vs TaskGroup" --md
aicli backend "rate limiter design" --fast
```

Flags: `-f/--file` (repeatable), `--fast` (3B model), `--md` (render Markdown),
`--model NAME` (override).

## Configure

Edit `aicli.toml` to remap tasks to other models or point at a remote Ollama host.

---

## License

MIT — see [LICENSE](LICENSE).
