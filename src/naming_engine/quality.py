"""Deterministic spelling, sound and suite checks for candidate names."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from naming_engine.generators.phonetic_synth import syllable_count
from naming_engine.lexicon import cmu_entries, lemmas

VOWELS = "aeiouy"
CONSONANT_RUN_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]+")
VOWEL_GROUP_RE = re.compile(r"[aeiouy]+")
ONSET = frozenset(
    [
        "bl",
        "br",
        "ch",
        "cl",
        "cr",
        "dr",
        "dw",
        "fl",
        "fr",
        "gl",
        "gr",
        "kn",
        "ph",
        "pl",
        "pr",
        "qu",
        "sc",
        "sh",
        "sk",
        "sl",
        "sm",
        "sn",
        "sp",
        "st",
        "sw",
        "th",
        "tr",
        "tw",
        "wh",
        "wr",
        "sch",
        "scr",
        "shr",
        "spl",
        "spr",
        "squ",
        "str",
        "thr",
    ]
)
CODA = frozenset(
    [
        "ck",
        "ct",
        "ft",
        "ld",
        "lf",
        "lk",
        "ll",
        "lm",
        "ln",
        "lp",
        "ls",
        "lt",
        "mb",
        "mp",
        "nd",
        "ng",
        "nk",
        "ns",
        "nt",
        "ph",
        "ps",
        "pt",
        "rb",
        "rc",
        "rd",
        "rf",
        "rg",
        "rk",
        "rl",
        "rm",
        "rn",
        "rp",
        "rs",
        "rt",
        "rz",
        "sh",
        "sk",
        "sp",
        "ss",
        "st",
        "th",
        "tr",
        "tch",
        "xt",
        "nth",
        "rch",
        "rst",
    ]
)
SUFFIXES = ("ify", "ly", "hq", "io")


@dataclass(frozen=True)
class QualityReport:
    overall: float
    anti_tackiness: float
    phonotactic_flow: float
    phonosemantic_fit: float
    suite_separation: float
    flags: list[str]
    passed: bool


def estimate_syllables(word: str) -> int:
    clean = re.sub(r"[^a-z]", "", word.lower())
    if not clean:
        return 0
    entries = cmu_entries()
    if clean in entries:
        return syllable_count(entries[clean][0])
    groups = len(VOWEL_GROUP_RE.findall(clean))
    if clean.endswith("e") and groups > 1:
        groups -= 1
    return max(1, groups)


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = int(ch_a != ch_b)
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


@cache
def quality_lexicon() -> frozenset[str]:
    # WordNet avoids mistaking surnames from CMUdict for established English words.
    # Include the specialist weaving term omitted by this edition of WordNet.
    return lemmas() | {"heddle"}


def _spelling_flags(word: str, lexicon: set[str] | frozenset[str]) -> list[str]:
    flags = []
    if word not in lexicon:
        for flag, changes in (
            ("tacky_ck_swap", (("k", "c"), ("c", "k"), ("k", "ck"))),
            ("tacky_sz_or_ph_swap", (("z", "s"), ("f", "ph"))),
        ):
            if any(
                word[:i] + dst + word[i + len(src) :] in lexicon
                for src, dst in changes
                for i in range(len(word))
                if word.startswith(src, i)
            ):
                flags.append(flag)
        if any(
            word[:i] + ch + word[i:] in lexicon
            for i, ch in enumerate(word)
            if ch not in VOWELS and ch.isalpha()
        ):
            flags.append("tacky_double_drop")
    # "Way" remains a productive short compound head (waystation, waymarker).
    first_cut = 3 if word.startswith("way") else 4
    if any(
        word[:cut] in lexicon and word[cut:] in lexicon for cut in range(first_cut, len(word) - 3)
    ):
        flags.append("clunky_compound")
    if any(
        word.endswith(suffix)
        and len(word) - len(suffix) >= 3
        and (suffix == "hq" or word not in lexicon)
        for suffix in SUFFIXES
    ):
        flags.append("tacky_suffix")
    return flags


def _onset(run: str) -> bool:
    return len(run) == 1 and run not in "qx" or run in ONSET


def _coda(run: str) -> bool:
    return len(run) == 1 and run not in "hjqvw" or run in CODA


def _awkward_clusters(word: str) -> bool:
    # Handle 'qu' as a unit even though its written u follows the consonant.
    spelling = word.replace("qu", "kw")
    for match in CONSONANT_RUN_RE.finditer(spelling):
        run = match[0].replace("kw", "qu")
        if match.start() == 0:
            legal = _onset(run)
        elif match.end() == len(spelling):
            legal = _coda(run)
        else:
            legal = (
                _onset(run)
                or _coda(run)
                or any(_coda(run[:i]) and _onset(run[i:]) for i in range(1, len(run)))
            )
        if not legal:
            return True
    return False


def tone_family(tone_profile: str) -> str:
    cues = set(re.findall(r"[a-z]+", tone_profile.lower()))
    if cues & {"speed", "fast", "quick", "crisp", "lively", "alive", "aliveness"}:
        return "lively"
    if cues & {"organic", "warm", "vast", "gentle", "open"}:
        return "organic_grounded" if "grounded" in cues else "organic"
    if cues & {"grounded", "solid", "reliable", "sturdy"}:
        return "grounded"
    return "organic_grounded"


def _tone_fit(word: str, tone_profile: str) -> float:
    organic = min(1.0, sum(ch in "lrmnao" for ch in word) / (len(word) * 0.55))
    grounded = min(1.0, sum(ch in "bdg" for ch in word) / (len(word) * 0.22))
    lively = min(1.0, sum(ch in "vsz" for ch in word) / (len(word) * 0.22))
    return {
        "organic": organic,
        "grounded": grounded,
        "lively": lively,
        "organic_grounded": 0.7 * organic + 0.3 * grounded,
    }[tone_family(tone_profile)]


def score_candidate_quality(
    name: str,
    *,
    suite_anchors: Sequence[str] = (),
    tone_profile: str = "organic_grounded",
    lexicon: set[str] | None = None,
) -> QualityReport:
    """Score a candidate from 0 to 1. Each flagged failure blocks a pass."""
    word = name.strip().lower()
    distance = min(
        (levenshtein(word, anchor.strip().lower()) for anchor in suite_anchors if anchor.strip()),
        default=3,
    )
    separation = min(1.0, distance / 3)
    if not re.fullmatch(r"[a-z]+", word):
        flags = ["alien_gibberish"]
        if distance <= 2:
            flags.append("too_close_to_suite")
        return QualityReport(0.0, 0.0, 0.0, 0.0, round(separation, 4), flags, False)

    known = quality_lexicon() if lexicon is None else lexicon
    flags = _spelling_flags(word, known)
    ratio = sum(ch in VOWELS for ch in word) / len(word)
    syllables = estimate_syllables(word)
    clusters = [len(run) for run in CONSONANT_RUN_RE.findall(word)]
    # A single vowel can carry a short word with legal edges, as in "spring".
    if not 1 / 6 <= ratio <= 0.75 or _awkward_clusters(word):
        flags.append("alien_gibberish")

    # Two short beats are easiest. Longer unstressed strings and a late silent-e
    # spelling introduce more work even if the result is a pronounceable word.
    flow = 1.0 - 0.55 * abs(ratio - 0.42)
    flow -= 0.035 * max(0, max(clusters, default=1) - 2)
    flow -= 0.08 * min(4, max(0, 4 - len(word), len(word) - 9))
    flow -= 0.05 if syllables == 1 else 0.07 if syllables == 3 else 0.0
    flow -= 0.16 if syllables > 3 else 0.0
    if len(word) >= 8 and syllables >= 3:
        flow -= 0.13
        if word.endswith("e") or word not in cmu_entries():
            flow -= 0.10
    if "alien_gibberish" in flags:
        flow *= 0.25

    anti_tackiness = 0.2 ** len(flags)
    if distance <= 2:
        flags.append("too_close_to_suite")
    fit = _tone_fit(word, tone_profile)
    flow = max(0.0, flow)
    overall = 0.55 * anti_tackiness + 0.30 * flow + 0.10 * fit + 0.05 * separation
    return QualityReport(
        round(overall, 4),
        round(anti_tackiness, 4),
        round(flow, 4),
        round(fit, 4),
        round(separation, 4),
        flags,
        not flags,
    )
