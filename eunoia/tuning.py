"""Per-model tuning profiles.

Different models need different handling, and the differences are measurable:

- qwen2.5-coder writes tool calls into prose instead of the tool channel, and
  misreads long files at higher temperature.
- llama3.1:8b reaches for a tool to answer "hi" unless told not to.
- Small models need explicit scaffolding - finish what you start, trust the
  tool over your training, answer greetings directly. Every one of those lines
  was added to fix a failure I actually observed on a 7B.
- A frontier model needs none of it. That scaffolding is prompt bloat written
  for a weaker model: it spends context, and instructions aimed at a failure
  mode the model does not have can push it toward behaviour nobody wanted.

So the system prompt is assembled per model rather than fixed, and sampling
parameters come from the same place.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

# ---------------------------------------------------------------- scaffolding
# Blocks added only for models that need them. Each exists because a specific
# model failed a specific benchmark case without it.

GREETINGS = """\
Most messages need no tools. Greetings, thanks, small talk, and general
programming questions you already know: just reply. Never run a tool to
answer "hi"."""

TRUST_TOOLS = """\
What a tool returns is the present reality of this machine. Your training is
older than the machine you are running on, so when the two disagree the tool
is right and you are out of date. Report what you observed; never tell the
user their own output must be a typo."""

FINISH = """\
Finish what you start. If you say you are going to change something, make that
change in the same turn - never describe an edit you have not made and then
stop. "Let's fix that" must be followed by the actual call, not by the end of
your reply."""

VERIFY = """\
When you change code, run the thing you touched and read the output. A failure
is information: fix the real cause instead of guessing again. Then say plainly
whether you verified it - "the tests pass" and "I ran nothing" are very
different claims."""

ONE_AT_A_TIME = """\
Work one tool at a time and read each result before deciding the next move."""

NO_JSON = """\
Your final answer must be ordinary prose, never JSON."""

SPEAKING = """\
Your answers are spoken aloud as well as shown on screen, and those are two
different jobs. The screen gets the full answer - structure, code, detail.

For the speech, finish every reply with one final line:

SAY: <what you would actually say out loud>

Say it the way you would say it to someone sitting next to you. One or two
sentences. No lists, no headings, no file paths read out character by
character, no code. If the screen shows five options, the spoken line says
there are five and names the one you would pick. If you fixed a bug, it says
what was wrong and that it is fixed - not the diff.

"I fixed it - the config was pointing at the wrong model, and the tests pass
now" is right. Reading out the patch is not."""

ALL_SCAFFOLDS = [GREETINGS, TRUST_TOOLS, FINISH, VERIFY, ONE_AT_A_TIME, NO_JSON]


@dataclass
class Profile:
    """How to drive one family of models."""
    label: str = "default"
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    # Some Modelfiles bake in a presence penalty tuned for chat, where not
    # repeating yourself is a virtue. Code is the opposite: the same
    # identifiers, keywords and brackets have to recur exactly, and a model
    # pushed away from tokens it has already emitted will rename a variable
    # mid-function or reach for a synonym that is not in the API.
    # qwen3.5 ships presence_penalty 1.5, so pin it to 0 for coding work.
    # Length is NOT the reason: measured both ways it moves in either
    # direction depending on the prompt (-42% on one long generation, +37%
    # on three short ones). The reason is correctness, not speed.
    # Only sent when set, so a profile that says nothing keeps model defaults.
    presence_penalty: float | None = None
    # Scaffolding blocks appended to the core prompt, weakest models get most.
    scaffolds: list[str] = field(default_factory=list)
    # Parse tool calls out of prose when the tool channel comes back empty.
    parse_prose_calls: bool = True
    # How many tool rounds before the loop gives up.
    max_steps: int = 8
    # Supports parallel tool calls in one assistant turn.
    parallel_tools: bool = True
    # Let a reasoning model think before answering. Off by default: on local
    # hardware the extra tokens cost far more time than the accuracy is worth
    # (measured 33.6s vs 2.5s for the same answer on qwen3.5:4b).
    thinking: bool = False
    notes: str = ""


# Matched in order; first glob that fits the *model* half of the string wins.
PROFILES: list[tuple[str, Profile]] = [
    ("qwen2.5-coder:3b*", Profile(
        label="tiny-coder",
        temperature=0.1,
        scaffolds=ALL_SCAFFOLDS,
        parse_prose_calls=True,
        max_steps=6,
        parallel_tools=False,
        notes="Fast but hallucinates instead of checking. Needs every guardrail.",
    )),
    ("qwen*coder*", Profile(
        label="qwen-coder",
        temperature=0.2,
        scaffolds=ALL_SCAFFOLDS,
        parse_prose_calls=True,
        max_steps=8,
        parallel_tools=False,
        notes="Emits tool calls as raw JSON in content. Low temp: it misreads "
              "code above ~0.3. Benchmarked 8/8 with this profile.",
    )),
    ("llama3*", Profile(
        label="llama-3",
        temperature=0.3,
        scaffolds=ALL_SCAFFOLDS,
        parse_prose_calls=True,
        max_steps=8,
        notes="Native tool calls, but over-triggers them and misreads config "
              "files. Benchmarked 4/6 against qwen's 6/6.",
    )),
    # Large open models on fast free tiers - competent, still open-weight.
    ("*70b*", Profile(
        label="large-open",
        temperature=0.3,
        scaffolds=[GREETINGS, FINISH, VERIFY],
        parse_prose_calls=True,
        max_steps=12,
        notes="Capable, but still reaches for a tool to answer 'hey' without "
              "GREETINGS - measured on nemotron-3-super, 7/8 without it.",
    )),
    ("*120b*", Profile(label="large-open", temperature=0.3,
                       scaffolds=[GREETINGS, FINISH, VERIFY], max_steps=12)),
    ("*nemotron*", Profile(label="large-open", temperature=0.3,
                           scaffolds=[GREETINGS, FINISH, VERIFY], max_steps=12)),
    ("deepseek*", Profile(label="deepseek", temperature=0.2,
                          scaffolds=[GREETINGS, FINISH, VERIFY], max_steps=12)),
    ("qwen3*", Profile(
        label="qwen3", temperature=0.3, presence_penalty=0.0,
        scaffolds=[GREETINGS, FINISH, VERIFY], max_steps=12,
        notes="Reasoning model. Thinking is left off: it answered 17*23 in "
              "2.5s without it and 33.6s with, for the same result. The "
              "Modelfile's presence_penalty 1.5 is pinned to 0 so the model "
              "is free to repeat identifiers exactly.",
    )),
    ("*qwen3*", Profile(label="qwen3", temperature=0.3, presence_penalty=0.0,
                        scaffolds=[GREETINGS, FINISH, VERIFY], max_steps=12)),
    # Frontier models: no scaffolding, they already work this way.
    ("claude-*", Profile(
        label="claude",
        scaffolds=[],
        parse_prose_calls=False,
        max_steps=16,
        notes="Native tool use is reliable; the prose parser would only risk "
              "false positives. Sampling params are rejected on 4.6+ models, "
              "so they are left unset.",
    )),
    ("gpt-*", Profile(label="gpt", scaffolds=[], parse_prose_calls=False,
                      max_steps=16)),
    ("o1*", Profile(label="reasoning", scaffolds=[], parse_prose_calls=False,
                    max_steps=16)),
    ("o3*", Profile(label="reasoning", scaffolds=[], parse_prose_calls=False,
                    max_steps=16)),
    ("gemini-*", Profile(label="gemini", temperature=0.3, scaffolds=[FINISH],
                         parse_prose_calls=False, max_steps=12)),
    ("mistral*", Profile(label="mistral", temperature=0.3,
                         scaffolds=[FINISH, VERIFY], max_steps=10)),
]

# Anything unmatched: assume a mid-sized open model that needs some help.
DEFAULT = Profile(
    label="default",
    temperature=0.3,
    scaffolds=[FINISH, VERIFY, ONE_AT_A_TIME],
    parse_prose_calls=True,
    max_steps=10,
)


def for_model(model_string: str) -> Profile:
    """Pick the profile for a full 'provider:model' string."""
    from . import providers

    _provider, model = providers.split(model_string)
    needle = model.lower()
    for pattern, profile in PROFILES:
        if fnmatch.fnmatch(needle, pattern):
            return profile
    return DEFAULT


def thinking(model_string: str) -> bool:
    return for_model(model_string).thinking


def options(model_string: str) -> dict:
    """Sampling parameters to send, if this model accepts them."""
    p = for_model(model_string)
    out = {}
    for name in ("temperature", "top_p", "top_k", "presence_penalty"):
        value = getattr(p, name)
        if value is not None:
            out[name] = value
    return out


def describe(model_string: str) -> str:
    p = for_model(model_string)
    bits = [f"profile: {p.label}"]
    if p.temperature is not None:
        bits.append(f"temp {p.temperature}")
    bits.append(f"{len(p.scaffolds)} scaffold block(s)")
    bits.append(f"max {p.max_steps} steps")
    bits.append("prose-call parser on" if p.parse_prose_calls else "native tools only")
    line = "  " + " · ".join(bits)
    return f"{line}\n  {p.notes}" if p.notes else line
