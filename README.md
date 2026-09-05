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
| `web_search` `read_page` | · | Search the web, read an article with the markup stripped |
| `youtube_search` | · | Find videos, channels, durations |
| `list_apps` | · | What is running on the computer, with window titles |
| `get_volume` `get_brightness` `clipboard_read` (Linux) | · | Read volume, brightness, clipboard |
| `write_file` `edit_file` | ! | Create or modify files |
| `open_app` `close_app` | ! | Launch and close desktop applications |
| `focus_app` `window_control` | ! | Bring a window forward, minimise, maximise |
| `set_volume` `set_brightness` `send_notification` `clipboard_write` `take_screenshot` (Linux) | ! | Adjust volume/brightness, notify, copy, screenshot |
| `youtube_play` | ! | Open a video in the browser |
| `run_command` | ! | Run any shell command |
| `git_commit` | ! | Commit staged work |

Paths are confined to the project directory; `../..` escapes are refused.

### Web and research

`web_search` runs through DuckDuckGo with **no API key**. If `TAVILY_API_KEY`
or `BRAVE_API_KEY` is set it uses that instead — both return cleaner results
built for agents.

`read_page` fetches a URL and strips navigation, ads and markup, so the model
reads the article rather than the page furniture. That pairing is what makes
research work: search, then actually read the sources.

```
research what changed in Python 3.14's free-threading vs 3.13, cite sources
find me a video on textual widgets and play it
```

Both search tools are read-only, so they stay available in `readonly` mode.

### Local-only capabilities

**Anything that touches this computer is offered only to a model running on
this computer.** Everything Eunoia reads off the screen — a window, an inbox,
a chat thread — is sent to whichever model is driving. A hosted API must never
be on the receiving end of that.

| | local model | remote model |
|---|---|---|
| Read/edit project files, git, code graph, web search | yes | yes |
| `list_apps` `open_app` `close_app` `focus_app` `window_control` | yes | **withheld** |
| `ui_windows` `ui_inspect` `ui_read` `ui_type` `ui_click` `ui_keys` | yes | **withheld** |
| Linux only: `get_volume` `set_volume` `get_brightness` `set_brightness` `send_notification` `clipboard_read` `clipboard_write` `take_screenshot` | yes | **withheld** |
| `run_command` | yes | **withheld** by default |

`run_command` is on that list because a shell can do everything the desktop
tools can. Without it gated, a remote model asked to list your windows simply
runs `Get-Process` instead — which is exactly what happened the first time this
was tested. Set `remote_shell = true` in `eunoia.toml` only if you accept that.

The gate is enforced three times over: the tool schemas are never sent to a
remote model, the agent refuses the call before it reaches approval, and
`tools.run` blocks it at execution. The status bar shows `local` or `remote`,
and `/tools` marks withheld tools with `⌂`.

**Screen reads are redacted.** `ui_read` masks anything shaped like a
credential — `sk-`/`csk-` keys, GitHub and Slack tokens, AWS ids, JWTs, long
base64 blobs, and `password:`/`token=` lines — before the text reaches the
model. Ordinary messages pass through untouched.

### Controlling applications

Eunoia can drive the desktop: *"close chrome"*, *"open notepad with today's
log"*, *"minimise everything except vscode"*.

Three rules hold regardless of permission mode:

- **Critical system processes are always refused** — on Windows `lsass`,
  `csrss`, `winlogon`, `svchost` and friends; on Linux `systemd`, `Hyprland`,
  `Xwayland`, `NetworkManager` and the other session-critical daemons.
  Closing one crashes or reboots the machine (or, on Linux, tears down the
  whole graphical session).
- **Eunoia never kills its own session.** Its process and every parent are
  protected — on Linux this also keeps it from ever matching its own
  terminal window by name, which would otherwise happen: Omarchy tags every
  agent-terminal window with a shared class but leaves the underlying
  terminal program's name in `initialTitle`, so asking to focus or close
  "foot" (or whatever terminal you run Eunoia in) could otherwise hit the
  session answering you first.
- **Closing is graceful first.** The app is asked to close so it can prompt
  about unsaved work; `force` is a separate, explicit argument.

The approval modal shows **what would actually be affected**, not the
arguments. `close_app(name="notepad")` matches by name, which can catch a
window holding your own work — so the prompt resolves it live:

```
◆ eunoia wants to close_app

Would close 1 process(es):
  close Notepad.exe pid 12056  "api keys.txt - Notepad"
```

On Linux the same preview resolves against `hyprctl clients`:

```
◆ eunoia wants to close_app

Would close 1 window(s):
  close code pid 33524  "eunoia - Visual Studio Code"
```

That is the difference between approving a word and approving a consequence.

### UI automation on Wayland

Wayland's security model deliberately forbids one application from reading or
driving another's widget tree, so there is no cross-desktop equivalent of
Windows UI Automation here. What actually works, honestly:

- `ui_inspect` and `ui_read` need the app to expose an AT-SPI accessibility
  tree — true for most GTK and Qt apps, generally **not** true for Electron
  apps (Discord, Slack, and similar) unless built with accessibility enabled.
  Asking on an app that doesn't expose one returns a plain "not accessible"
  result rather than a silent empty list.
- `ui_type` sets a named control's text directly when AT-SPI can see it
  (precise, no keystrokes involved); otherwise it falls back to `wtype`,
  which sends keystrokes to whatever currently holds focus in the window —
  there is no per-control targeting in that fallback.
- `ui_click` needs either AT-SPI's Action interface or `ydotool` clicking at
  a resolved coordinate. `ydotool` needs a one-time privileged setup (a udev
  rule, `input` group membership, a running daemon) that Eunoia does not
  perform for you — without it, clicking a control that isn't AT-SPI-exposed
  is refused rather than faked.

Everything here degrades to a specific, honest `ok=false` message naming what
is missing (a tool to install, or the app's own lack of accessibility
support) rather than pretending to succeed.

On Omarchy, `set_volume`/`set_brightness`/`take_screenshot` prefer the
matching `omarchy-*` script when present (better multi-sink and multi-monitor
handling) and fall back to the portable `wpctl`/`brightnessctl`/`grim`
primitive on any other Hyprland setup.

### Commands

```
/help                 list everything
/mode readonly|confirm|auto
/model <persona> or provider:model
/providers            list backends and which keys are set
/models <provider>    list a provider's models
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

### Switching models

`/model` with no argument, or **ctrl+o**, opens a picker: type to filter,
arrows to move, enter to switch.

```
  ● openrouter  nvidia/nemotron-3-super-120b-a12b:free   8/8 · 4.4s/turn · free
    ollama      qwen2.5-coder:7b                         8/8 · 11.7s/turn · local
    ollama      qwen2.5-coder:3b                         3/4 · fast but guesses
    ○ anthropic claude-opus-5                            no API key
```

The current model is pinned to the top, local models come next (they always
work), then free ones. Models measured with `bench/agent_bench.py` carry their
score, so the list says what is actually known rather than implying every
option is equal. `○` means the provider has no API key set.

Filtering matches provider, name and note — `free`, `claude`, `nemotron super`.
Local models and suggestions appear instantly; the full remote listing (400+
models) loads behind them.

Or switch directly, which is what the picker does for you:

```
/model anthropic:claude-opus-5
/model openai:gpt-4o
/model openrouter:anthropic/claude-sonnet-5
/model groq:llama-3.3-70b-versatile
/model qwen2.5-coder:7b            # no prefix = Ollama, still local and free
```

`/providers` lists every backend and whether its key is set; `/models <provider>`
lists what that provider offers.

| Provider | Env var | Notes |
|---|---|---|
| `ollama` | - | local, free, offline |
| `anthropic` | `ANTHROPIC_API_KEY` | Claude, via the official SDK |
| `openai` | `OPENAI_API_KEY` | GPT |
| `openrouter` | `OPENROUTER_API_KEY` | hundreds of models behind one key |
| `groq` | `GROQ_API_KEY` | very fast inference |
| `deepseek` | `DEEPSEEK_API_KEY` | cheap coding models |
| `together` `mistral` `xai` | matching `*_API_KEY` | open and frontier models |
| `lmstudio` | - | local LM Studio on port 1234 |

**API keys are read from the environment only** - never from `eunoia.toml`, so
the config file stays safe to commit. Point Eunoia at any other OpenAI-compatible
server (vLLM, a colleague's box) with a `[providers.name]` block in `eunoia.toml`.

Anything with an OpenAI-compatible `/chat/completions` endpoint works through one
adapter; Claude has its own, since its message shape differs. Both fall back to
parsing tool calls out of prose, which is what makes open-weight models usable
as agents at all.

### Fitting the model to your GPU

The single biggest thing that decides how fast a local model feels is whether
it fits in VRAM. Ollama does not refuse a model that is too big - it quietly
runs the overflow on the CPU, and the same model is then three to five times
slower with no error to tell you why. `ollama ps` is where this shows up:

```
NAME          SIZE      PROCESSOR          CONTEXT
qwen3.5:4b    4.2 GB    56%/44% CPU/GPU    16384      <- half of it is on the CPU
```

Measured on a 4GB RTX 3050 laptop, same prompt, same machine:

| Model | `num_ctx` | Loaded | Speed |
|---|---|---|---|
| `qwen3.5:4b` | 16384 | 56% CPU / 44% GPU | 13 tok/s |
| `qwen3.5:4b` | 4096 | 50% CPU / 50% GPU | 15 tok/s |
| `qwen2.5-coder:7b-instruct-q3_K_M` | 8192 | 49% CPU / 51% GPU | 13 tok/s |
| `qwen2.5-coder:3b` | 16384 | 19% CPU / 81% GPU | 50 tok/s |
| `qwen2.5-coder:3b` | 8192 | **100% GPU** | **73 tok/s** |

The jump is not gradual: it happens the moment the weights *plus* the KV cache
for `num_ctx` stop fitting. Below the line you get full speed, above it you pay
CPU rates for the whole model. So the two knobs are the model and `num_ctx`,
and lowering `num_ctx` only helps if it actually gets you under the line -
dropping 16384 to 4096 bought 2 tok/s on a model that was too big either way.

Things that sound like they should help here and did not: `OLLAMA_KV_CACHE_TYPE=q8_0`
shrank the cache enough to fit `qwen2.5-coder:3b` at 16384 entirely on the GPU
but ran it at 32 tok/s rather than 50, because the dequantisation costs more
than the offload saved. Measure it on your own card before believing it.

**The honest limit.** On 4GB, the models that fit are 3B-class, and a 3B writes
a page whose buttons do not work. That is not a settings problem and no amount
of tuning fixes it - see `bench/coding_bench.py`, whose "wire up a web page"
task exists precisely to make that failure visible. If you have a small card,
the answer is to keep the agent local and send the code writing somewhere else,
which is what a model chain is for:

```toml
[models]
agent    = "qwen3.5:4b"                              # local: drives the tools
frontend = "cerebras:gpt-oss-120b|qwen3.5:4b"        # hosted if the key is set
```

A `|`-separated chain means "the first one whose provider has a key". A missing
key falls through to the next option instead of failing on the first message,
so the same config works on a machine with keys and one without. Put a local
model last.

### Free API keys

The free tiers worth having, in order of usefulness for an agent. What matters
is the **daily token budget**, not speed: one agent turn burns 3-8K tokens, so
a 100K/day cap is ~15-20 turns.

| Provider | Free allowance | Sign up |
|---|---|---|
| **Cerebras** | ~1M tokens/day | [cloud.cerebras.ai](https://cloud.cerebras.ai) |
| **OpenRouter** | 50 req/day on `:free` models | [openrouter.ai/keys](https://openrouter.ai/keys) |
| Groq | ~100K tokens/day, very fast | [console.groq.com](https://console.groq.com) |
| SambaNova | 200K tokens/day | [cloud.sambanova.ai](https://cloud.sambanova.ai) |
| Gemini | free tier, no card | [aistudio.google.com](https://aistudio.google.com) |

Set the key in your environment and restart:

```powershell
[Environment]::SetEnvironmentVariable("CEREBRAS_API_KEY", "csk-...", "User")
[Environment]::SetEnvironmentVariable("OPENROUTER_API_KEY", "sk-or-...", "User")
```

Then `/providers` shows a filled dot, `/models cerebras` lists what it serves,
and `/model cerebras:llama-3.3-70b` switches to it.

### Per-model tuning

Models differ, and the differences are measurable, so the system prompt is
assembled per model rather than fixed. `/tuning` shows the active profile.

| Profile | Applies to | Temp | Scaffolds | Steps |
|---|---|---|---|---|
| `tiny-coder` | qwen 3B | 0.1 | 6 | 6 |
| `qwen-coder` | qwen coder 7B+ | 0.2 | 6 | 8 |
| `llama-3` | llama 3.x | 0.3 | 6 | 8 |
| `large-open` | 70B+ open models | 0.3 | 2 | 12 |
| `claude` / `gpt` | frontier | - | 0 | 16 |

**Scaffolds** are prompt blocks that patch failure modes small models have —
"never run a tool to answer hi", "trust the tool over your training", "finish
what you start". Every one was added to fix a benchmark case a 7B actually
failed. A frontier model does not have those failure modes, so it does not get
the text: that scaffolding is prompt bloat written for a weaker model. Claude
gets a 1829-character prompt where qwen gets 2882.

The profile also decides sampling parameters (Claude 4.6+ rejects `temperature`
outright, so its profile sends none), the tool-step budget, and whether the
prose tool-call parser runs at all.

### Voice

Two-way, and entirely local — Whisper in, the system voice out. Nothing is sent
anywhere.

```powershell
pip install -e ".[voice]"
```

```
/voice on              listen and speak
/voice in              listen only   ·   /voice out   speak only
/voice off
/voice voices          list the available voices
/voice voice af_bella  switch, and hear it immediately
ctrl+g                 press to start talking, press again to send
```

**Speech out is Kokoro**, an 82M-parameter neural TTS that runs on the CPU —
about 1.5 seconds to synthesise 4 seconds of speech, entirely offline. It
sounds nothing like the legacy SAPI voices, which are the fallback if the
model is not installed.

15 female voices (`af_heart` `af_bella` `af_nicole` `af_sarah` `af_nova`
`bf_emma` `bf_isabella` …) plus male and non-English ones — 54 in total.
The 300MB model lives in `~/.eunoia/voices/`, outside the repo.

Transcripts land **in the composer, not straight into a turn**, so a misheard
word is fixable before it becomes a command.

Dictated code-speak is where speech recognition normally falls apart. Eunoia
repairs it against the project itself: the file list and the code graph's
symbols are used to snap words back onto real identifiers, so *"open messages
py"* becomes `eunoia/widgets/messages.py` and *"the tool card widget"* becomes
`ToolCard`.

Speech out strips code blocks rather than reading a diff aloud — it says the
code is on screen and reads the prose. Whisper runs on the **CPU** by default,
so it never competes with a local model for the GPU.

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

On Linux, create the venv with `--system-site-packages` using your **system**
Python (not a pyenv/mise/asdf-managed one) so it can import `gi`/AT-SPI for
`ui_inspect`/`ui_read`/precise `ui_type`/`ui_click`:

```bash
sudo pacman -S python-gobject at-spi2-core   # or your distro's equivalents
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
```

If `python3 -m venv` picks up a version manager's Python instead of the
system one, `import gi` will fail even with the system packages installed —
call the system interpreter by its full path (`/usr/bin/python3`) to be sure.

### Running `eunoia` from anywhere

A launcher at `~/.eunoia/bin/eunoia.cmd` calls the project virtualenv, and that
one directory is on your user PATH. Only `eunoia` is exposed — the venv's other
executables (`python`, `pip`, `ruff`, `pytest`) stay out of your PATH, so
nothing gets shadowed.

Because it is a shim rather than a copy, edits to the source take effect on the
next launch. No reinstall.

**Config resolution.** Eunoia looks for `eunoia.toml` walking up from the
current directory, then falls back to `~/.eunoia/eunoia.toml`. So a project
with its own config wins locally, and everywhere else you still get your model,
voice and mode instead of silently reverting to defaults.

```
~/.eunoia/
  eunoia.toml     global settings
  .env            API keys
  bin/eunoia.cmd  the launcher
  voices/         Kokoro TTS model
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
