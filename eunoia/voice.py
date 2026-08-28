"""Two-way voice: speech in via Whisper, speech out via the system voice.

Both halves run locally and offline. Whisper is loaded on the CPU in int8 by
default, deliberately: the GPU is already the bottleneck for a local LLM, and
a transcription model competing for the same 4GB would slow both.

Everything here is optional. If the audio packages are missing, `available()`
says so and the rest of Eunoia is unaffected.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from pathlib import Path
from dataclasses import dataclass

SAMPLE_RATE = 16_000
CHANNELS = 1
BLOCK = 1024

# Whisper size. base.en is the sweet spot on CPU: ~1.5x realtime, good enough
# for dictated prose. small.en is more accurate and about 3x slower.
DEFAULT_MODEL = "base.en"


def available() -> tuple[bool, str]:
    """Can we do voice at all? Returns (ok, reason)."""
    try:
        import sounddevice  # noqa: F401
    except (ImportError, OSError) as e:
        return False, f"audio input unavailable: {e}"
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False, "faster-whisper is not installed (pip install faster-whisper)"
    return True, ""


# ------------------------------------------------------------------ listening
class Listener:
    """Push-to-talk recorder plus Whisper transcription.

    `start()` opens the mic and buffers audio; `stop()` closes it and returns
    the transcript. Recording happens on the sounddevice callback thread and
    transcription on whichever thread calls stop(), so neither blocks the UI
    event loop - the app runs both from a Textual worker.
    """

    def __init__(self, model_size: str = DEFAULT_MODEL, device: str = "cpu") -> None:
        self.model_size = model_size
        self.device = device
        self._model = None
        self._stream = None
        self._chunks: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self.recording = False

    # The model is a few hundred MB and takes a moment to load, so it is
    # loaded once, lazily, and kept.
    def load(self) -> None:
        if self._model is not None:
            return
        from faster_whisper import WhisperModel
        self._model = WhisperModel(
            self.model_size, device=self.device, compute_type="int8"
        )

    def start(self) -> None:
        import sounddevice as sd

        with self._lock:
            if self.recording:
                return
            while not self._chunks.empty():        # drop anything stale
                self._chunks.get_nowait()

            def cb(indata, _frames, _time, status):
                if not status:
                    self._chunks.put(indata.copy())

            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=CHANNELS,
                dtype="float32", blocksize=BLOCK, callback=cb,
            )
            self._stream.start()
            self.recording = True

    def stop(self) -> str:
        """Close the mic and transcribe what was captured."""
        import numpy as np

        with self._lock:
            if not self.recording:
                return ""
            self.recording = False
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()
                self._stream = None

        blocks = []
        while not self._chunks.empty():
            blocks.append(self._chunks.get_nowait())
        if not blocks:
            return ""

        audio = np.concatenate(blocks, axis=0).flatten().astype("float32")
        if len(audio) < SAMPLE_RATE * 0.3:          # under 0.3s is a stray tap
            return ""

        self.load()
        segments, _info = self._model.transcribe(
            audio, language="en", vad_filter=True, beam_size=1,
        )
        return " ".join(s.text.strip() for s in segments).strip()


# ------------------------------------------------------------------- speaking
# Kokoro is a small neural TTS that runs on the CPU and sounds nothing like
# the legacy SAPI voices. The model lives outside the repo so it is shared
# across projects and never committed.
KOKORO_DIR = Path.home() / ".eunoia" / "voices"
KOKORO_MODEL = KOKORO_DIR / "kokoro-v1.0.onnx"
KOKORO_VOICES = KOKORO_DIR / "voices-v1.0.bin"
DEFAULT_VOICE = "af_heart"

FEMALE = ["af_heart", "af_bella", "af_nicole", "af_sarah", "af_nova",
          "af_aoede", "af_sky", "af_alloy", "af_jessica", "af_kore",
          "af_river", "bf_emma", "bf_isabella", "bf_lily", "bf_alice"]


def kokoro_ready() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
    except ImportError:
        return False
    return KOKORO_MODEL.is_file() and KOKORO_VOICES.is_file()


class Speaker:
    """Text to speech.

    Prefers Kokoro (local neural, good voices); falls back to the system SAPI
    voice when the model is not installed. Speech runs on a worker thread and
    can be cut off mid-sentence.
    """

    _kokoro = None          # loaded once, shared: the model is 300MB

    def __init__(self, rate: int = 185, voice: str | None = None,
                 speed: float = 1.0) -> None:
        self.rate = rate
        self.voice = voice or DEFAULT_VOICE
        self.speed = speed
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.engine = "kokoro" if kokoro_ready() else "sapi"

    # ------------------------------------------------------------------ setup
    @staticmethod
    def usable() -> bool:
        if kokoro_ready():
            return True
        try:
            import pyttsx3  # noqa: F401
            return True
        except ImportError:
            return False

    @classmethod
    def _load_kokoro(cls):
        if cls._kokoro is None:
            from kokoro_onnx import Kokoro
            cls._kokoro = Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES))
        return cls._kokoro

    def voices(self) -> list[str]:
        if self.engine == "kokoro":
            try:
                return sorted(self._load_kokoro().get_voices())
            except Exception:
                return list(FEMALE)
        try:
            import pyttsx3
            eng = pyttsx3.init()
            names = [v.name for v in eng.getProperty("voices")]
            eng.stop()
            return names
        except Exception:
            return []

    # ------------------------------------------------------------------ speak
    def say(self, text: str) -> None:
        """Speak asynchronously, interrupting anything already playing."""
        self.silence()
        spoken = for_speech(text)
        if not spoken:
            return
        self._stop.clear()
        runner = self._say_kokoro if self.engine == "kokoro" else self._say_sapi
        self._thread = threading.Thread(target=runner, args=(spoken,), daemon=True)
        self._thread.start()

    def _say_kokoro(self, text: str) -> None:
        try:
            import sounddevice as sd
            model = self._load_kokoro()
            # Sentence at a time, so silence() takes effect promptly and the
            # first words start before the whole answer is synthesised.
            for chunk in _sentences(text):
                if self._stop.is_set():
                    return
                audio, rate = model.create(chunk, voice=self.voice,
                                           speed=self.speed, lang="en-us")
                if self._stop.is_set():
                    return
                sd.play(audio, rate)
                while sd.get_stream().active:
                    if self._stop.is_set():
                        sd.stop()
                        return
                    time.sleep(0.05)
        except Exception:
            self._say_sapi(text)      # a bad voice name should still speak

    def _say_sapi(self, text: str) -> None:
        try:
            import pyttsx3
            eng = pyttsx3.init()
            eng.setProperty("rate", self.rate)
            if self.voice and not self.voice.startswith(("af_", "bf_", "am_", "bm_")):
                for v in eng.getProperty("voices"):
                    if self.voice.lower() in v.name.lower():
                        eng.setProperty("voice", v.id)
                        break
            for chunk in _sentences(text):
                if self._stop.is_set():
                    break
                eng.say(chunk)
                eng.runAndWait()
            eng.stop()
        except Exception:
            pass            # a failed utterance must never break a turn

    def preview(self, voice: str, line: str = "") -> bool:
        """Speak one line in a named voice, to audition it. Blocking."""
        line = line or "Hi, I'm Eunoia. This is how I sound."
        was, self.voice = self.voice, voice
        try:
            if self.engine == "kokoro":
                import sounddevice as sd
                audio, rate = self._load_kokoro().create(
                    line, voice=voice, speed=self.speed, lang="en-us")
                sd.play(audio, rate)
                sd.wait()
            else:
                self._say_sapi(line)
            return True
        except Exception:
            return False
        finally:
            self.voice = was

    def silence(self) -> None:
        self._stop.set()
        try:
            import sounddevice as sd
            sd.stop()
        except Exception:
            pass

    @property
    def speaking(self) -> bool:
        return self._thread is not None and self._thread.is_alive()


# -------------------------------------------------------------- text handling
_FENCE = re.compile(r"```.*?```", re.S)
_INLINE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_BULLET = re.compile(r"^\s*[-*+]\s+", re.M)
_HEAD = re.compile(r"^#+\s*", re.M)
_PATH = re.compile(r"\b[\w./\\-]+/[\w./\\-]+\b")


def for_speech(text: str, max_chars: int = 700) -> str:
    """Strip what should not be read aloud.

    Code blocks are the big one: reading a diff out loud is useless and takes
    forever. They are replaced by a short mention instead.
    """
    if not text:
        return ""

    blocks = len(_FENCE.findall(text))
    out = _FENCE.sub(" ", text)
    out = _INLINE.sub(r"\1", out)
    out = _LINK.sub(r"\1", out)
    out = _HEAD.sub("", out)
    out = _BULLET.sub("", out)
    out = re.sub(r"[*_>|]", " ", out)
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r"\n{2,}", ". ", out).replace("\n", " ").strip()

    if blocks:
        out += f" I have put {'the code' if blocks == 1 else 'the code'} on screen."
    if len(out) > max_chars:
        cut = out[:max_chars]
        dot = cut.rfind(". ")
        out = (cut[: dot + 1] if dot > max_chars // 2 else cut) + " The rest is on screen."
    return out.strip()


def _sentences(text: str, size: int = 220) -> list[str]:
    """Split into speakable chunks so `silence()` can interrupt between them."""
    parts, buf = [], ""
    for piece in re.split(r"(?<=[.!?])\s+", text):
        if len(buf) + len(piece) > size and buf:
            parts.append(buf.strip())
            buf = piece
        else:
            buf = f"{buf} {piece}".strip()
    if buf:
        parts.append(buf.strip())
    return parts


# ------------------------------------------------------- transcript repair
@dataclass
class Vocabulary:
    """Project words Whisper will not know.

    Dictated code-speak is where speech recognition falls apart: "eunoia
    widgets messages dot pie" for `eunoia/widgets/messages.py`. Snapping the
    transcript back onto real filenames and symbols recovers most of it.
    """
    files: list[str]
    symbols: list[str]

    _SPOKEN = {
        "dot pie": ".py", "dot p y": ".py", "dot js": ".js", "dot ts": ".ts",
        "dot json": ".json", "dot md": ".md", "dot toml": ".toml",
        "dot txt": ".txt", "dot yaml": ".yaml", "dot html": ".html",
        "dot css": ".css", "slash": "/", "underscore": "_", "dash": "-",
    }

    def repair(self, text: str) -> str:
        if not text:
            return text
        out = text
        low = out.lower()
        for spoken, written in self._SPOKEN.items():
            if spoken in low:
                out = re.sub(re.escape(spoken), written, out, flags=re.I)
                low = out.lower()

        # "eunoia/widgets/messages.py" said aloud arrives spaced out; if the
        # words of a real path appear in order, put the real path back.
        for rel in self.files:
            stem = rel.rsplit("/", 1)[-1]
            spoken = stem.replace("_", " ").replace(".", " ").lower()
            if len(spoken) > 6 and spoken in out.lower():
                out = re.sub(re.escape(spoken), rel, out, flags=re.I)

        # Symbols arrive spoken as words: "tool card" for ToolCard,
        # "parse content tool calls" for parse_content_tool_calls. Longest
        # first, so a specific name wins over a prefix of it.
        for sym in sorted(self.symbols, key=len, reverse=True):
            spaced = _spoken_form(sym)
            if len(spaced) > 6 and spaced != sym.lower() and spaced in out.lower():
                out = re.sub(re.escape(spaced), sym, out, flags=re.I)
        return out


def _spoken_form(symbol: str) -> str:
    """How a symbol sounds when read aloud: ToolCard -> 'tool card',
    parse_content_tool_calls -> 'parse content tool calls'."""
    spaced = symbol.replace("_", " ")
    spaced = re.sub(r"(?<!^)(?=[A-Z])", " ", spaced)
    return re.sub(r"\s+", " ", spaced).strip().lower()


_SAY = re.compile(r"^[ \t>*\-]*SAY[:：]\s*(.+?)\s*$", re.M | re.I)


def split_spoken(answer: str) -> tuple[str, str]:
    """Separate the written answer from the line meant to be said aloud.

    The model is asked to end with `SAY: ...`. That line is for the speaker,
    never the screen, so it is stripped from what gets displayed.

    Falls back to the first real sentence when the model does not comply -
    still far better than reading a whole formatted answer out loud.
    """
    if not answer:
        return answer, ""

    matches = list(_SAY.finditer(answer))
    if matches:
        last = matches[-1]
        spoken = last.group(1).strip()
        shown = (answer[:last.start()] + answer[last.end():]).strip()
        return shown, spoken

    return answer, _opening_sentence(answer)


# Openers that describe the process rather than the answer. A small model
# often leads with one, and reading it aloud says nothing useful.
_META = re.compile(
    r"^(it (appears|seems|looks)|let'?s|let us|let me|i'?ll|i will|"
    r"i'?m going to|first,? |now,? |okay|sure|here('s| is| are)|"
    r"to (do|answer|find)|based on|according to|i (don'?t|do not) have|"
    r"i cannot|i can'?t|we (can|should|could) )\b",
    re.I,
)


def _opening_sentence(answer: str) -> str:
    """A usable spoken line when the model gave no SAY: of its own.

    Prefers the first sentence that states something, skipping headings, code,
    bullets and process narration. If the answer is mostly a list, it says how
    many items there are instead of reading them out.
    """
    body = _FENCE.sub(" ", answer)
    sentences: list[str] = []
    bullets = 0

    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.match(r"^([-*+]|\d+[.)])\s+", line):
            bullets += 1
            continue
        if line.startswith(("#", "|", ">", "`")):
            continue
        line = _INLINE.sub(r"\1", _LINK.sub(r"\1", line))
        line = re.sub(r"[*_`|]", "", line).strip()
        if len(line) < 12:
            continue
        for piece in re.split(r"(?<=[.!?])\s+", line):
            piece = piece.strip()
            if len(piece) >= 12:
                sentences.append(piece)

    substantive = [s for s in sentences if not _META.match(s)]
    lead = (substantive or sentences or [""])[0]
    # A line ending in ':' introduces a list rather than finishing a thought.
    lead = lead.rstrip(":").strip()

    if bullets >= 3:
        # Only announce the count if the lead has not already said it -
        # "three permission modes. There are 3, on screen" says it twice.
        if lead and _states_count(lead, bullets):
            return _join(lead[:200], "They are on screen.")
        count = f"There are {bullets}, on screen."
        return _join(lead[:150], count) if lead else count
    return lead[:240]


def _join(lead: str, tail: str) -> str:
    """Glue two spoken fragments without doubling the full stop."""
    lead = lead.rstrip()
    if not lead.endswith((".", "!", "?")):
        lead += "."
    return f"{lead} {tail}"


_NUMBER_WORDS = {
    1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six",
    7: "seven", 8: "eight", 9: "nine", 10: "ten",
}


def _states_count(text: str, n: int) -> bool:
    """Does this sentence already tell the listener how many there are?"""
    low = text.lower()
    word = _NUMBER_WORDS.get(n)
    return bool(re.search(rf"\b{n}\b", low) or (word and re.search(rf"\b{word}\b", low)))
