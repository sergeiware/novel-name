"""Deterministic spelling, sound and suite checks for candidate names."""

from __future__ import annotations

import re
import string
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from naming_engine.generators.phonetic_synth import syllable_count
from naming_engine.lexicon import (
    cmu_entries,
    is_inflected,
    is_pure_adjective,
    is_pure_verb,
    lemmas,
)

VOWELS = "aeiouy"
CONSONANT_RUN_RE = re.compile(r"[bcdfghjklmnpqrstvwxz]+")
VOWEL_GROUP_RE = re.compile(r"[aeiouy]+")
PURE_CV3_RE = re.compile(r"^(?:[bcdfghjklmnpqrstvwxz][aeiou]){3,}$")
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
PHARMA_LATIN_SUFFIXES = ("ala", "in", "or", "al", "is", "on", "ix", "ex")
NONSENSE_COINAGE_SUFFIXES = ("am", "um", "un", "ur", "ar", "ok")
SHORT_COMPOUND_PREFIXES = (
    "way",
    "out",
    "off",
    "sub",
    "pre",
    "non",
    "mid",
    "top",
    "low",
    "run",
    "box",
    "key",
    "net",
    "web",
    "app",
    "dev",
    "ops",
    "eye",
    "sun",
    "ray",
    "sky",
    "air",
    "bar",
    "hub",
    "bay",
    "gun",
    "lap",
    "mop",
    "hay",
    "inn",
    "tan",
    "bed",
)
SHORT_COMPOUND_SUFFIXES = (
    "box",
    "hub",
    "bay",
    "way",
    "net",
    "app",
    "ops",
    "run",
    "bar",
    "kit",
    "pad",
    "pod",
    "map",
    "log",
    "lab",
    "top",
    "lid",
    "bag",
    "bed",
    "arm",
    "rig",
    "lot",
)
ALWAYS_BAD_SUBSTRINGS = ("fail", "null", "dud", "bad", "ugh", "lash", "comic", "sex")
COINED_BAD_SUBSTRINGS = ("cant", "err", "rot")
CRUDE_RHYME_TAILS = (
    "ectum",
    "allus",
    "anus",
    "uck",
    "unt",
    "itch",
    "shit",
    "cock",
    "dick",
    "turd",
    "piss",
    "crap",
    "fart",
)
ESTABLISHED_SCIENCE_TERMS = frozenset(
    {"heddle", "plasmon", "phonon", "magnon", "spinon", "roton", "phason", "ecton"}
)
GENERIC_CS_PRIMITIVES = frozenset(
    {
        "trace",
        "stack",
        "queue",
        "cache",
        "proxy",
        "parse",
        "token",
        "index",
        "query",
        "debug",
        "build",
        "fetch",
        "patch",
        "merge",
        "clone",
        "route",
        "state",
        "store",
        "event",
        "graph",
        "frame",
        "batch",
        "mutex",
        "async",
        "await",
        "bytes",
        "codec",
        "macro",
    }
)


@dataclass(frozen=True)
class QualityReport:
    overall: float
    anti_tackiness: float
    phonotactic_flow: float
    phonosemantic_fit: float
    suite_separation: float
    flags: list[str]
    passed: bool

    @property
    def pass_gate(self) -> bool:
        return self.passed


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
    # Include established specialist/physics terms omitted by this edition of WordNet.
    return lemmas() | ESTABLISHED_SCIENCE_TERMS


def _has_crude_rhyme(word: str) -> bool:
    return any(word.endswith(tail) and len(word) >= len(tail) + 1 for tail in CRUDE_RHYME_TAILS)


def _is_pharma_latin_coinage(word: str, lexicon: set[str] | frozenset[str]) -> bool:
    if word in lexicon:
        return False
    for suffix in PHARMA_LATIN_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return True
    if word.endswith("ant"):
        stem = word[:-3]
        if len(stem) >= 3 and (len(stem) <= 4 or stem not in lexicon):
            return True
    return False


def _is_hollow_truncation(
    word: str,
    lexicon: set[str] | frozenset[str],
    *,
    use_cmu: bool = True,
) -> bool:
    cmu = cmu_entries() if use_cmu else {}
    if len(word) < 5 or word in lexicon or word in cmu:
        return False
    return any((word + ch) in lexicon or (word + ch) in cmu for ch in string.ascii_lowercase)


def _is_empty_cv_nonsense(word: str, lexicon: set[str] | frozenset[str]) -> bool:
    if word in lexicon or word in cmu_entries():
        return False
    if PURE_CV3_RE.match(word) and sum(ch in "bdg" for ch in word) >= 2:
        return True
    if len(word) >= 5 and any(word.endswith(suf) for suf in NONSENSE_COINAGE_SUFFIXES):
        return True
    return len(word) >= 5 and word[-1] == word[-3] and word[-1] in "bdgkp" and word[-2] in "aeiou"


def _spelling_flags(
    word: str, lexicon: set[str] | frozenset[str], *, use_cmu: bool = True
) -> list[str]:
    flags = []
    if word not in lexicon:
        ck_swaps: tuple[tuple[str, str], ...] = (
            (("k", "c"), ("c", "k"), ("k", "ck")) if len(word) >= 5 else ()
        )
        for flag, changes in (
            ("tacky_ck_swap", ck_swaps),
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
    compound_vocab = lexicon | cmu_entries().keys() if use_cmu else lexicon
    first_cut = 3 if word.startswith(SHORT_COMPOUND_PREFIXES) else 4
    last_cut = len(word) - 2 if word.endswith(SHORT_COMPOUND_SUFFIXES) else len(word) - 3
    if any(
        word[:cut] in compound_vocab and word[cut:] in compound_vocab
        for cut in range(first_cut, last_cut)
    ):
        flags.append("clunky_compound")
    if any(
        word.endswith(suffix)
        and len(word) - len(suffix) >= 3
        and (suffix == "hq" or word not in lexicon)
        for suffix in SUFFIXES
    ):
        flags.append("tacky_suffix")
    if _is_pharma_latin_coinage(word, lexicon):
        flags.append("pharma_latin_suffix")
    if any(sub in word for sub in ALWAYS_BAD_SUBSTRINGS) or (
        word not in lexicon and any(sub in word for sub in COINED_BAD_SUBSTRINGS)
    ):
        flags.append("awkward_connotation")
    if _has_crude_rhyme(word):
        flags.append("crude_rhyme")
    if _is_hollow_truncation(word, lexicon, use_cmu=use_cmu):
        flags.append("hollow_truncation")
    if _is_empty_cv_nonsense(word, lexicon):
        flags.append("empty_cv_nonsense")
    if word in GENERIC_CS_PRIMITIVES:
        flags.append("generic_cs_primitive")
    if use_cmu and is_inflected(word):
        flags.append("inflected_form")
    if use_cmu and is_pure_adjective(word) and not (word.endswith("ic") and len(word) >= 7):
        flags.append("pure_adjective")
    if use_cmu and is_pure_verb(word):
        flags.append("pure_verb")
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
    max_syllables: int | None = None,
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
    flags = _spelling_flags(word, known, use_cmu=lexicon is None)
    ratio = sum(ch in VOWELS for ch in word) / len(word)
    syllables = estimate_syllables(word)
    clusters = [len(run) for run in CONSONANT_RUN_RE.findall(word)]
    # A single vowel can carry a short word with legal edges, as in "spring".
    if not 1 / 6 <= ratio <= 0.75 or _awkward_clusters(word):
        flags.append("alien_gibberish")
    if max_syllables is not None and syllables > max_syllables:
        flags.append("too_many_syllables")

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
        flags.insert(0, "too_close_to_suite")
    fit = _tone_fit(word, tone_profile)
    flow = max(0.0, flow)
    overall = 0.55 * anti_tackiness + 0.30 * flow + 0.10 * fit + 0.05 * separation
    if flags:
        overall = min(overall, max(0.0, 0.45 - 0.05 * (len(flags) - 1)))
    return QualityReport(
        round(overall, 4),
        round(anti_tackiness, 4),
        round(flow, 4),
        round(fit, 4),
        round(separation, 4),
        flags,
        not flags,
    )


def assess_quality(
    name: str,
    *,
    suite_anchors: Sequence[str] = (),
    tone_profile: str = "organic_grounded",
    lexicon: set[str] | None = None,
    max_syllables: int = 2,
) -> QualityReport:
    """Assess candidate quality with a default 2-syllable budget for repos and CLIs."""
    return score_candidate_quality(
        name,
        suite_anchors=suite_anchors,
        tone_profile=tone_profile,
        lexicon=lexicon,
        max_syllables=max_syllables,
    )
