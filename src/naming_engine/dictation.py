"""Dictation stage: say a name in ordinary sentences and see whether speech-to-text gets it."""

from __future__ import annotations

import io
import re
import wave
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Protocol

from naming_engine.lexicon import cmu_entries
from naming_engine.storage.adapter import data_dir

INSTALL_HINT = 'install the extra: pip install "novel-name[dictation]"'
WHISPER_RATE = 16000

DICTATION_DEFAULTS: dict[str, Any] = {
    "speaker": "piper",
    "transcriber": "faster_whisper",
    "voices": ["en_US-ljspeech-medium", "en_US-joe-medium"],
    "models": ["base.en", "small.en"],
    # Share of the readings that must come back as the name.
    "pass_share": 0.75,
    "sentences": [
        "Open the {} repo and run the tests.",
        "We need to restart {} on the server.",
    ],
}

# Everyday spoken English words that must never be used as Spokenly replacements.
COMMON_SPOKEN_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "after",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "back",
        "bad",
        "be",
        "been",
        "before",
        "big",
        "but",
        "by",
        "call",
        "can",
        "check",
        "code",
        "come",
        "could",
        "data",
        "day",
        "did",
        "do",
        "down",
        "even",
        "file",
        "find",
        "first",
        "fix",
        "for",
        "from",
        "get",
        "give",
        "go",
        "good",
        "had",
        "has",
        "have",
        "he",
        "her",
        "here",
        "him",
        "his",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "keep",
        "kilo",
        "know",
        "last",
        "let",
        "like",
        "line",
        "list",
        "log",
        "long",
        "look",
        "made",
        "make",
        "man",
        "many",
        "may",
        "me",
        "more",
        "most",
        "move",
        "much",
        "must",
        "my",
        "name",
        "need",
        "new",
        "next",
        "no",
        "not",
        "now",
        "of",
        "off",
        "old",
        "on",
        "one",
        "only",
        "open",
        "or",
        "other",
        "our",
        "out",
        "over",
        "own",
        "part",
        "path",
        "plan",
        "pull",
        "push",
        "put",
        "read",
        "real",
        "repo",
        "right",
        "run",
        "said",
        "same",
        "say",
        "see",
        "send",
        "set",
        "she",
        "should",
        "show",
        "side",
        "so",
        "some",
        "start",
        "still",
        "stop",
        "such",
        "sure",
        "take",
        "tell",
        "test",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "thing",
        "think",
        "this",
        "those",
        "time",
        "to",
        "too",
        "top",
        "try",
        "turn",
        "two",
        "under",
        "up",
        "us",
        "use",
        "very",
        "want",
        "was",
        "way",
        "we",
        "well",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "work",
        "would",
        "write",
        "year",
        "yes",
        "yet",
        "you",
        "your",
    }
)


class EngineUnavailableError(RuntimeError):
    """The speaker or transcriber cannot run on this machine."""


@dataclass(frozen=True)
class Audio:
    """Mono samples as a float32 numpy array between -1 and 1."""

    samples: Any
    rate: int


class Speaker(Protocol):
    name: str

    def speak(self, text: str, voice: str) -> Audio: ...


class Transcriber(Protocol):
    name: str

    def transcribe(self, audio: Audio, model: str) -> str: ...


@dataclass(frozen=True)
class DictationResult:
    name: str
    status: str  # passed, failed or not_tested
    heard: int = 0
    total: int = 0
    pass_share: float = 0.0
    engine: str = ""
    misheard: list[dict[str, str]] = field(default_factory=list)
    reason: str = ""
    replacement_safe: bool = False
    suggested_replacement: str | None = None

    @property
    def share(self) -> float | None:
        return round(self.heard / self.total, 4) if self.total else None

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "share": self.share}


class PiperSpeaker:
    """Local speech from Piper. Voices download once into the data directory."""

    name = "piper"

    def __init__(self) -> None:
        self._voices: dict[str, Any] = {}

    def _voice(self, voice: str) -> Any:
        if voice in self._voices:
            return self._voices[voice]
        try:
            from piper_tts import PiperVoice
            from piper_tts.download_voices import download_voice
        except ImportError as exc:
            raise EngineUnavailableError(f"piper-tts is not installed; {INSTALL_HINT}") from exc
        folder = data_dir() / "voices"
        folder.mkdir(parents=True, exist_ok=True)
        model = folder / f"{voice}.onnx"
        try:
            if not (model.is_file() and Path(f"{model}.json").is_file()):
                download_voice(voice, folder)
            self._voices[voice] = PiperVoice.load(str(model))
        except Exception as exc:
            raise EngineUnavailableError(f"cannot load the Piper voice {voice}: {exc}") from exc
        return self._voices[voice]

    def speak(self, text: str, voice: str) -> Audio:
        loaded = self._voice(voice)
        import numpy as np

        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            loaded.synthesize_wav(text, out)
        buffer.seek(0)
        with wave.open(buffer, "rb") as wav:
            rate = wav.getframerate()
            pcm = np.frombuffer(wav.readframes(wav.getnframes()), np.int16)
        return Audio((pcm / 32768.0).astype(np.float32), rate)


class FasterWhisperTranscriber:
    """Local transcription from faster-whisper. Models download once into its own cache."""

    name = "faster_whisper"

    def __init__(self) -> None:
        self._models: dict[str, Any] = {}

    def _model(self, model: str) -> Any:
        if model in self._models:
            return self._models[model]
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise EngineUnavailableError(
                f"faster-whisper is not installed; {INSTALL_HINT}"
            ) from exc
        try:
            self._models[model] = WhisperModel(
                model, device="cpu", compute_type="int8", cpu_threads=4
            )
        except Exception as exc:
            raise EngineUnavailableError(f"cannot load the Whisper model {model}: {exc}") from exc
        return self._models[model]

    def transcribe(self, audio: Audio, model: str) -> str:
        # An array skips faster-whisper's file decoding, which fails on recent PyAV releases.
        segments, _ = self._model(model).transcribe(_resample(audio), language="en", beam_size=1)
        return "".join(segment.text for segment in segments).strip()


def _resample(audio: Audio) -> Any:
    import numpy as np

    length = len(audio.samples)
    if audio.rate == WHISPER_RATE or not length:
        return audio.samples
    wanted = int(length * WHISPER_RATE / audio.rate)
    spectrum = np.fft.rfft(audio.samples)[: wanted // 2 + 1]
    return (np.fft.irfft(spectrum, wanted) * wanted / length).astype(np.float32)


_CUSTOM_SPEAKERS: dict[str, Speaker] = {}
_CUSTOM_TRANSCRIBERS: dict[str, Transcriber] = {}


def register_speaker(plugin: Speaker) -> None:
    _CUSTOM_SPEAKERS[plugin.name] = plugin


def register_transcriber(plugin: Transcriber) -> None:
    _CUSTOM_TRANSCRIBERS[plugin.name] = plugin


def _find(kind: str, wanted: str, builtin: type, custom: dict[str, Any]) -> Any:
    if wanted in custom:
        return custom[wanted]
    for ep in entry_points(group=f"naming_engine.{kind}s", name=wanted):
        loaded = ep.load()
        return loaded() if isinstance(loaded, type) else loaded
    if wanted == builtin.name:
        return builtin()
    raise ValueError(f"Unknown dictation {kind}: {wanted!r}")


def dictation_settings(profile_dictation: dict[str, Any]) -> dict[str, Any]:
    settings = {**DICTATION_DEFAULTS, **profile_dictation}
    for key in ("voices", "models"):
        if len(set(settings[key])) < 2:
            raise ValueError(f"dictation.{key} needs at least two entries")
    if not settings["sentences"] or not all("{}" in s for s in settings["sentences"]):
        raise ValueError("dictation.sentences needs sentences that each contain {}")
    if not 0 < float(settings["pass_share"]) <= 1:
        raise ValueError("dictation.pass_share must be above 0 and at most 1")
    return settings


def count_name(name: str, text: str) -> int:
    """Count the name in the text as whole words, ignoring case, spaces and hyphens.

    Matching whole words keeps "then no" from counting as "enno", and "keels" as "keel".
    """
    target = re.sub(r"[^a-z0-9]", "", name.lower())
    # Whisper sometimes writes "the keel repo" as "the KeelRepo".
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    words = re.findall(r"[a-z0-9]+", spaced.lower())
    found = 0
    for start in range(len(words)):
        joined = ""
        for word in words[start:]:
            joined += word
            if not target.startswith(joined):
                break
            if joined == target:
                found += 1
                break
    return found


def _extract_heard_token(sentence: str, text: str) -> str | None:
    """Extract the single substituted word when the surrounding sentence matches intact."""
    if sentence.count("{}") != 1:
        return None
    before, after = sentence.lower().split("{}")
    prefix = re.findall(r"[^\W_]+", before)
    suffix = re.findall(r"[^\W_]+", after)
    words = re.findall(r"[^\W_]+", text.lower())
    if len(words) != len(prefix) + len(suffix) + 1:
        return None
    if words[: len(prefix)] != prefix or words[len(prefix) + 1 :] != suffix:
        return None
    token = words[len(prefix)]
    if len(token) >= 3 and token.isascii() and token.isalpha():
        return token
    return None


def _replacement_token(sentence: str, text: str) -> str | None:
    """Extract one rare non-dictionary token when the words around the name were intact."""
    token = _extract_heard_token(sentence, text)
    if token is None:
        return None
    if token not in cmu_entries() and token not in COMMON_SPOKEN_WORDS:
        return token
    return None


def _is_common_word(token: str) -> bool:
    low = token.lower()
    return low in COMMON_SPOKEN_WORDS or low in cmu_entries()


def _check_name(
    name: str, settings: dict[str, Any], speaker: Speaker, transcriber: Transcriber
) -> DictationResult:
    heard = total = 0
    misheard: list[dict[str, str]] = []
    replacements: Counter[str] = Counter()
    common_collisions: Counter[str] = Counter()
    target_norm = re.sub(r"[^a-z0-9]", "", name.lower())
    for sentence in settings["sentences"]:
        said = sentence.replace("{}", name.replace("-", " "))
        for voice in settings["voices"]:
            audio = speaker.speak(said, voice)
            for model in settings["models"]:
                text = transcriber.transcribe(audio, model)
                total += 1
                if count_name(name, text) >= count_name(name, said):
                    heard += 1
                else:
                    misheard.append({"voice": voice, "model": model, "said": said, "heard": text})
                    heard_tok = _extract_heard_token(sentence, text)
                    if heard_tok and heard_tok != target_norm:
                        if _is_common_word(heard_tok):
                            common_collisions[heard_tok] += 1
                        else:
                            replacements[heard_tok] += 1
    share = float(settings["pass_share"])
    common_hits = sum(common_collisions.values())
    common_word_failed = common_hits > 0 and common_hits * 4 >= total
    passed = (heard / total >= share) and not common_word_failed
    replacement = (
        next((token for token, count in replacements.items() if count * 10 >= total * 7), None)
        if not passed and not common_collisions
        else None
    )
    reason = ""
    if not passed and common_collisions:
        top_word = common_collisions.most_common(1)[0][0]
        reason = f"common_word_collision:{top_word}"
    return DictationResult(
        name=name,
        status="passed" if passed else "failed",
        heard=heard,
        total=total,
        pass_share=share,
        engine=f"{speaker.name}+{transcriber.name}",
        misheard=misheard,
        reason=reason,
        replacement_safe=replacement is not None,
        suggested_replacement=replacement,
    )


def check_names(names: list[str], settings: dict[str, Any]) -> Iterator[DictationResult]:
    """Yield one result per name. Names are not_tested when the engines cannot run here."""
    speaker = _find("speaker", settings["speaker"], PiperSpeaker, _CUSTOM_SPEAKERS)
    transcriber = _find(
        "transcriber", settings["transcriber"], FasterWhisperTranscriber, _CUSTOM_TRANSCRIBERS
    )
    for name in names:
        try:
            yield _check_name(name, settings, speaker, transcriber)
        except EngineUnavailableError as exc:
            yield DictationResult(name=name, status="not_tested", reason=str(exc))
