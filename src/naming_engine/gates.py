"""Hard candidate gates with stored reasons (length, frequency, owned, phonetics, dictation)."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from naming_engine.dictation import COMMON_SPOKEN_WORDS
from naming_engine.index_snapshots import load_cached_frequency
from naming_engine.lexicon import cmu_entries, english, lemmas
from naming_engine.quality import assess_quality, estimate_syllables, levenshtein

OWNED_NAMES_ENV = "NOVEL_NAME_OWNED_NAMES_FILE"
DEFAULT_MAX_LENGTH = 7
DEFAULT_MIN_LENGTH = 4
DEFAULT_MAX_SYLLABLES = 2
DEFAULT_MAX_FREQUENCY_RANK = 35000

# Free domain-specific technical/scientific terms exempt from the general-English frequency floor
# (condensed matter, alignment, shared states, physics, geometry, and precision craft).
DEFAULT_DOMAIN_ALLOWLIST: frozenset[str] = frozenset(
    {
        "anyon",
        "boson",
        "caliper",
        "clave",
        "cohere",
        "datum",
        "ecton",
        "eigen",
        "exciton",
        "fermion",
        "ferrule",
        "hadron",
        "heddle",
        "lattice",
        "lepton",
        "locus",
        "magnon",
        "mantle",
        "meson",
        "muon",
        "nexus",
        "phason",
        "phonon",
        "photon",
        "pion",
        "plasmon",
        "plumb",
        "polaron",
        "quanta",
        "quark",
        "quorum",
        "roton",
        "skyrmion",
        "soliton",
        "spinon",
        "stasis",
        "stratum",
        "synapse",
        "tecton",
        "tensor",
        "truss",
        "valence",
        "verge",
        "vernier",
        "vortex",
    }
)

_ARCHAIC_MARKERS = (
    "(archaic)",
    "archaic ",
    "(obsolete)",
    "obsolete ",
    "(dated)",
    "(historical)",
    "(dialect)",
    "(scottish)",
    "(british)",
    "an archaic ",
    "obsolete term",
    "archaic term",
)

_G2P_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("ph", "F"),
    ("ch", "CH"),
    ("sh", "SH"),
    ("th", "TH"),
    ("ck", "K"),
    ("qu", "KW"),
    ("wh", "W"),
    ("kn", "N"),
    ("wr", "R"),
    ("gh", ""),
    ("dg", "JH"),
    ("tch", "CH"),
)


def default_owned_names_file() -> Path:
    env = os.environ.get(OWNED_NAMES_ENV, "").strip()
    if env:
        return Path(env).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "novel-name" / "owned-names.txt"


def load_owned_names(owned_names_file: Path | None = None) -> tuple[str, ...]:
    """Read private owned names from a local file (never tracked in the public repo)."""
    path = owned_names_file if owned_names_file is not None else default_owned_names_file()
    if not path.is_file():
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip().lower()
        clean = re.sub(r"[^a-z0-9]", "", line)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return tuple(out)


def _strip_stress(phones: Sequence[str]) -> tuple[str, ...]:
    return tuple(p.rstrip("012") for p in phones if p)


def g2p_skeleton(word: str) -> tuple[str, ...]:
    """Deterministic grapheme-to-phoneme skeleton (handles silent trailing 'e')."""
    clean = re.sub(r"[^a-z]", "", word.strip().lower())
    if not clean:
        return ()
    s = clean
    if (
        len(s) >= 4
        and s.endswith("e")
        and s[-2] not in "aeiouy"
        and any(c in "aeiouy" for c in s[:-1])
    ):
        s = s[:-1]
    tokens: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        matched = False
        for pat, rep in _G2P_DIGRAPHS:
            if s.startswith(pat, i):
                if rep:
                    tokens.append(rep)
                i += len(pat)
                matched = True
                break
        if matched:
            continue
        ch = s[i]
        if i + 1 < n and s[i + 1] == ch:
            i += 1
            continue
        if ch in "aeiouy":
            if not tokens or tokens[-1] != "V":
                tokens.append("V")
        elif ch == "c":
            tokens.append("S" if i + 1 < n and s[i + 1] in "eiy" else "K")
        elif ch == "x":
            tokens.extend(("K", "S"))
        elif ch == "z":
            tokens.append("S")
        else:
            tokens.append(ch.upper())
        i += 1
    return tuple(tokens)


def phonetic_key(word: str) -> tuple[str, ...]:
    """Return a normalized phoneme sequence from CMUdict or a deterministic G2P fallback."""
    clean = re.sub(r"[^a-z]", "", word.strip().lower())
    if not clean:
        return ()
    cmu = cmu_entries()
    if clean in cmu:
        return _strip_stress(cmu[clean][0])
    return g2p_skeleton(clean)


def _seq_edit_distance(a: Sequence[str], b: Sequence[str]) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, start=1):
        curr = [i]
        for j, y in enumerate(b, start=1):
            cost = int(x != y)
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


_BANNED_LEXNAMES: frozenset[str] = frozenset(
    {
        "noun.person",
        "noun.body",
        "noun.animal",
        "noun.food",
        "noun.feeling",
        "noun.motive",
    }
)

_NEGATIVE_DEF_MARKERS = (
    "prostitut",
    "brothel",
    "toilet",
    "latrine",
    "vulgar",
    "slang",
    "pejorative",
    "derogatory",
    "offensive",
    "swindl",
    "fraudulent",
    "cheat or fool",
    "excrement",
    "urine",
    "fecal",
    "corpse",
    "disease",
    "infection",
    "inflamm",
    "mange",
    "narcotic",
    "marijuana",
    "cannabis",
    "parasite",
    "genital",
    "female given name",
    "male given name",
    "death",
    "dying",
    "funeral",
    "murder",
    "slaughter",
    "insult",
    "rebuke",
    "censure",
    "scold",
    "reprimand",
    "clergy",
    "priest",
    "bishop",
    "ecclesiastic",
    "monastery",
    "parish",
    "sermon",
    "liturgy",
    "theolog",
    "religious order",
    "duchy",
    "suburb",
    "residential district",
    "territory ruled",
    "native or inhabitant",
    "a native of",
    "inhabitant of",
    "citizen of",
    "language of",
    "ethnic",
    "indigenous",
    "capital of",
    "city in",
    "town in",
    "country in",
    "province of",
    "pharmaceut",
    "selling again",
    "secondhand",
    "retail",
    "hearth",
    "carpet",
    "rug ",
    "anatomical",
    "loin",
    "pelvis",
    "intestine",
    "part of the body",
    "organ of the body",
    "ailment",
    "syndrome",
    "when something ends",
    "cease to exist",
    "ceasing to exist",
    "time when something ends",
)

_SYSTEM_DICT_PATHS: tuple[Path, ...] = (
    Path("/usr/share/dict/words"),
    Path("/usr/share/dict/american-english"),
    Path("/usr/share/dict/linux.words"),
)


@cache
def _system_dict_words() -> frozenset[str]:
    for path in _SYSTEM_DICT_PATHS:
        if not path.is_file():
            continue
        words: set[str] = set()
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            w = raw.strip()
            if w and w.islower() and w.isalpha() and w.isascii():
                words.add(w)
        if words:
            return frozenset(words)
    return frozenset()


@cache
def _common_word_phone_map() -> dict[tuple[str, ...], tuple[str, ...]]:
    """Map CMU phoneme signatures of common spoken English words to matching common words."""
    cmu = cmu_entries()
    buckets: dict[tuple[str, ...], list[str]] = {}
    extra_common = frozenset(
        {
            "goat",
            "boat",
            "coat",
            "note",
            "vote",
            "rote",
            "moat",
            "tote",
            "gate",
            "mate",
            "rate",
            "date",
            "late",
            "fate",
            "bait",
            "wait",
            "weight",
            "bare",
            "bear",
            "pair",
            "pear",
            "pare",
            "fair",
            "fare",
            "hair",
            "hare",
            "mail",
            "male",
            "sale",
            "sail",
            "tail",
            "tale",
            "pale",
            "pail",
            "pane",
            "pain",
            "rain",
            "rein",
            "reign",
            "vane",
            "vein",
            "vain",
            "ware",
            "wear",
            "where",
            "wood",
            "would",
            "know",
            "no",
            "two",
            "too",
            "to",
            "for",
            "four",
            "fore",
            "read",
            "red",
            "lead",
            "led",
            "right",
            "write",
            "rite",
            "site",
            "sight",
            "cite",
            "soul",
            "sole",
            "role",
            "roll",
            "core",
            "corps",
            "cord",
            "chord",
            "board",
            "bored",
            "peace",
            "piece",
            "peak",
            "peek",
            "pique",
            "week",
            "weak",
            "seam",
            "seem",
            "steel",
            "steal",
            "plain",
            "plane",
            "brake",
            "break",
            "stake",
            "steak",
        }
    )
    freq = load_cached_frequency() or {}
    top_common = {w for w, rank in freq.items() if rank <= 15000}
    for w in sorted(COMMON_SPOKEN_WORDS | extra_common | top_common):
        prons = cmu.get(w)
        if prons:
            for p in prons:
                sig = _strip_stress(p)
                lst = buckets.setdefault(sig, [])
                if w not in lst:
                    lst.append(w)
        if w in (COMMON_SPOKEN_WORDS | extra_common) and len(w) >= 4:
            skel = g2p_skeleton(w)
            if len(skel) >= 3:
                lst = buckets.setdefault(skel, [])
                if w not in lst:
                    lst.append(w)
    return {k: tuple(v) for k, v in buckets.items()}


@cache
def _bad_semantic_category(word: str) -> str | None:
    """Return a stored reason if WordNet classifies *word* in a bad/wrong semantic category."""
    wn_en = english()
    synsets = list(wn_en.synsets(word))
    if not synsets:
        return None
    lexnames: set[str] = set()
    for syn in synsets:
        raw_lex = getattr(syn, "lexfile", None)
        lex = raw_lex() if callable(raw_lex) else (raw_lex or "")
        if lex:
            lexnames.add(lex)
        defn = (syn.definition() or "").lower()
        if any(marker in defn for marker in _NEGATIVE_DEF_MARKERS):
            return "bad_meaning_connotation_or_domain"
    noun_lexes = {lx for lx in lexnames if lx.startswith("noun.")}
    if noun_lexes and noun_lexes.issubset(_BANNED_LEXNAMES):
        return f"wrong_semantic_domain:{sorted(noun_lexes)[0]}"
    return None


@cache
def _has_negative_wordnet_definition(word: str) -> bool:
    return _bad_semantic_category(word) is not None


@cache
def _wordnet_verbs() -> frozenset[str]:
    wn_en = english()
    verbs: set[str] = set()
    for syn in wn_en.synsets(pos="v"):
        for lem in syn.lemmas():
            w = lem.lower()
            if w.isalpha() and w.isascii():
                verbs.add(w)
    return frozenset(verbs)


def check_taste_gate(
    word: str,
    *,
    frequency_ranks: dict[str, int] | None = None,
    domain_allowlist: frozenset[str] = DEFAULT_DOMAIN_ALLOWLIST,
) -> list[str]:
    """General taste and morphology rules (negative defs, -oid, agentive -er, trailing vowel)."""
    if word in domain_allowlist:
        return []
    reasons: list[str] = []
    if word.endswith("oid") and len(word) >= 6:
        reasons.append("taste_oid_suffix")
    known_dict = lemmas()
    ranks = frequency_ranks if frequency_ranks is not None else load_cached_frequency()
    if (
        word not in known_dict
        and len(word) >= 5
        and word[-1] in "aeiou"
        and word[:-1] in known_dict
        and (ranks is None or ranks.get(word[:-1], 999999) <= 20000)
    ):
        reasons.append(f"taste_trailing_vowel_on_word:{word[:-1]}")
    if word in known_dict:
        bad_cat = _bad_semantic_category(word)
        if bad_cat is not None:
            reasons.append(bad_cat)
    if (
        word.startswith("re")
        and len(word) >= 6
        and word[2:] in known_dict
        and word in known_dict
        and ranks is not None
        and ranks.get(word[2:], 999999) <= 10000
    ):
        reasons.append(f"taste_plain_re_prefix:{word[2:]}")
    if word in known_dict and word.endswith("er") and len(word) >= 5:
        verbs = _wordnet_verbs()
        stem = word[:-2]
        doubled_stem = word[:-3] if len(word) >= 5 and word[-3] == word[-4] else ""
        if stem in verbs or (doubled_stem and doubled_stem in verbs):
            reasons.append("taste_agentive_er_noun")
    if word.endswith("ed") and len(word) >= 5 and word not in domain_allowlist:
        stem = word[:-2]
        stem_e = word[:-1]
        if (
            stem in known_dict
            or stem_e in known_dict
            or (
                ranks is not None
                and (ranks.get(stem, 999999) <= 25000 or ranks.get(stem_e, 999999) <= 25000)
            )
        ):
            reasons.append(f"taste_past_tense_ed:{stem}")
    return reasons


@cache
def _is_archaic_in_wordnet(word: str) -> bool:
    wn_en = english()
    synsets = list(wn_en.synsets(word))
    if not synsets:
        return False
    for syn in synsets:
        defn = (syn.definition() or "").lower()
        if not any(marker in defn for marker in _ARCHAIC_MARKERS):
            return False
    return True


@dataclass(frozen=True)
class GateEvaluation:
    name: str
    passed: bool
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def check_length_gate(
    word: str,
    *,
    min_length: int = DEFAULT_MIN_LENGTH,
    max_length: int = DEFAULT_MAX_LENGTH,
    max_syllables: int = DEFAULT_MAX_SYLLABLES,
) -> list[str]:
    reasons: list[str] = []
    if len(word) < min_length:
        reasons.append(f"length_too_short:{len(word)}<{min_length}")
    if len(word) > max_length:
        reasons.append(f"length_too_long:{len(word)}>{max_length}")
    syls = estimate_syllables(word)
    if syls > max_syllables:
        reasons.append(f"too_many_syllables:{syls}>{max_syllables}")
    return reasons


def check_frequency_gate(
    word: str,
    *,
    frequency_ranks: dict[str, int] | None = None,
    max_frequency_rank: int = DEFAULT_MAX_FREQUENCY_RANK,
    domain_allowlist: frozenset[str] = DEFAULT_DOMAIN_ALLOWLIST,
) -> list[str]:
    """Reject archaic/obscure dictionary words and proper-noun surnames unless domain-exempt."""
    if word in domain_allowlist:
        return []
    known_dict = lemmas()
    sys_dict = _system_dict_words()
    cmu = cmu_entries()
    ranks = frequency_ranks if frequency_ranks is not None else load_cached_frequency()
    if word not in known_dict:
        if (
            word in cmu
            and estimate_syllables(word) >= 2
            and (ranks is None or ranks.get(word, 999999) > 15000)
        ):
            return ["proper_noun_or_surname"]
        if word in sys_dict and len(word) >= 6:
            if ranks is not None:
                rank = ranks.get(word)
                if rank is None or rank > max_frequency_rank:
                    return [f"obscure_low_frequency_word:rank={rank or 'unranked'}"]
                return []
            return ["obscure_not_in_spoken_lexicon"]
        if ranks is not None and word in ranks and ranks[word] > max_frequency_rank:
            return [f"obscure_low_frequency_word:rank={ranks[word]}"]
        return []
    if _is_archaic_in_wordnet(word):
        return ["archaic_or_obsolete_word"]
    if ranks is not None:
        rank = ranks.get(word)
        if rank is None or rank > max_frequency_rank:
            return [f"obscure_low_frequency_word:rank={rank or 'unranked'}"]
        return []
    if word not in cmu:
        return ["obscure_not_in_spoken_lexicon"]
    return []


def check_owned_proximity_gate(word: str, owned_names: Sequence[str]) -> list[str]:
    """Reject candidates close in spelling or sound to already-owned names."""
    if not owned_names:
        return []
    word_pk = phonetic_key(word)
    reasons: list[str] = []
    for raw_owned in owned_names:
        owned = raw_owned.strip().lower()
        if not owned:
            continue
        if word == owned:
            reasons.append(f"owned_name_exact:{owned}")
            continue
        dist = levenshtein(word, owned)
        min_len = min(len(word), len(owned))
        if dist <= 1 or (min_len >= 5 and dist <= 2 and word[0] == owned[0]):
            reasons.append(f"too_close_to_owned_spelling:{owned}")
            continue
        owned_pk = phonetic_key(owned)
        if word_pk and owned_pk:
            if word_pk == owned_pk:
                reasons.append(f"too_close_to_owned_sound:{owned}")
                continue
            if min(len(word_pk), len(owned_pk)) >= 3 and _seq_edit_distance(word_pk, owned_pk) <= 1:
                reasons.append(f"too_close_to_owned_sound:{owned}")
                continue
    return reasons


def check_phonetics_gate(
    word: str,
    *,
    max_syllables: int = DEFAULT_MAX_SYLLABLES,
    tone_profile: str = "organic_grounded",
    suite_anchors: Sequence[str] = (),
) -> tuple[list[str], float]:
    """Hard phonetics + homophone gate returning (failure_reasons, quality_score_0_1)."""
    report = assess_quality(
        word,
        suite_anchors=suite_anchors,
        tone_profile=tone_profile,
        max_syllables=max_syllables,
    )
    reasons = [f"phonetics:{flag}" for flag in report.flags]
    common_map = _common_word_phone_map()
    pk = phonetic_key(word)
    if pk in common_map:
        other = next((w for w in common_map[pk] if w != word), None)
        if other is not None:
            reasons.append(f"phonetics_homophone_common_word:{other}")
    return reasons, report.overall


def _extract_misheard_tokens(misheard: Sequence[Any]) -> tuple[list[str], bool]:
    """Return (tokens, is_structured_dicts) extracted from dictation misheard entries."""
    tokens: list[str] = []
    structured = False
    for entry in misheard:
        if isinstance(entry, dict):
            structured = True
            said_set = set(re.findall(r"[a-z]+", str(entry.get("said") or "").lower()))
            heard = re.findall(r"[a-z]+", str(entry.get("heard") or "").lower())
            tokens.extend(w for w in heard if w not in said_set)
        else:
            tok = str(entry).strip().lower()
            if tok:
                tokens.append(tok)
    return tokens, structured


def check_coined_edit_gate(
    word: str,
    *,
    is_coined: bool = False,
    roots: Sequence[str] = (),
    existing_candidates: Sequence[str] = (),
    frequency_ranks: dict[str, int] | None = None,
) -> list[str]:
    """Drop coined words that are only a small edit of a real word or another candidate.

    Allows a coined candidate only when it is itself a real dictionary word or a clear blend
    of two or more distinct roots.
    """
    if not is_coined:
        return []
    clean = word.strip().lower()
    known_dict = lemmas()
    ranks = frequency_ranks if frequency_ranks is not None else load_cached_frequency()
    # Real dictionary words are exempt.
    if clean in known_dict or (ranks is not None and ranks.get(clean, 999999) <= 35000):
        return []
    distinct_roots = {r.strip().lower() for r in roots if r and r.strip()}
    is_two_root_blend = len(distinct_roots) >= 2

    # Always drop small edits of another already-admitted candidate.
    for other in existing_candidates:
        o = other.strip().lower()
        if not o or o == clean:
            continue
        dist = levenshtein(clean, o)
        if dist <= 1 or (min(len(clean), len(o)) >= 5 and dist <= 2 and clean[0] == o[0]):
            return [f"coined_small_edit_of_candidate:{o}"]

    if is_two_root_blend:
        return []

    # Reject small edits of real English words (1-letter swap/insert/delete, or stem + 1-2 suffix).
    if len(clean) >= 4:
        for cut in (1, 2):
            stem = clean[:-cut]
            if len(stem) >= 4 and (
                stem in known_dict or (ranks is not None and ranks.get(stem, 999999) <= 25000)
            ):
                return [f"coined_small_edit_of_word:{stem}"]
        # Check same-length 1-letter swaps against common English words (top 25k + WordNet).
        check_pool = (
            {w for w, r in ranks.items() if r <= 25000 and abs(len(w) - len(clean)) <= 1}
            if ranks is not None
            else {w for w in known_dict if abs(len(w) - len(clean)) <= 1}
        )
        for real in check_pool:
            if real[0] != clean[0] and len(real) != len(clean):
                continue
            dist = levenshtein(clean, real)
            if dist <= 1 or (len(clean) >= 6 and dist == 2 and clean[:2] == real[:2]):
                return [f"coined_small_edit_of_word:{real}"]
    return []


def check_dictation_gate(dictation_info: dict[str, Any] | None) -> list[str]:
    """Hard dictation gate: fail on common-word collision or unrecoverable garbling.

    Coined words that Whisper transcribes as non-common-word spellings (safe for a
    dictation replacement rule) pass the hard gate while keeping their real dictation score.
    """
    if not dictation_info:
        return ["dictation_not_tested"]
    status = str(dictation_info.get("status") or "not_tested")
    if status == "not_tested":
        return ["dictation_not_tested"]
    if status == "passed":
        return []
    misheard = dictation_info.get("misheard") or []
    cmu = cmu_entries()
    tokens, structured = _extract_misheard_tokens(misheard)
    if not structured:
        common_hits = [w for w in tokens if w in COMMON_SPOKEN_WORDS or w in cmu]
        if common_hits:
            return [f"dictation_common_word_collision:{common_hits[0]}"]
        if dictation_info.get("replacement_safe") and dictation_info.get("suggested_replacement"):
            return []
        first_mis = tokens[0] if tokens else status
        return [f"dictation_failed:{first_mis}"]

    total = max(1, int(dictation_info.get("total") or len(misheard)))
    common_trial_hits: list[str] = []
    for entry in misheard:
        if not isinstance(entry, dict):
            continue
        said_set = set(re.findall(r"[a-z]+", str(entry.get("said") or "").lower()))
        heard_words = re.findall(r"[a-z]+", str(entry.get("heard") or "").lower())
        diff = [w for w in heard_words if w not in said_set]
        hit = next((w for w in diff if w in COMMON_SPOKEN_WORDS), None)
        if hit is not None:
            common_trial_hits.append(hit)
    if len(common_trial_hits) * 2 >= total:
        return [f"dictation_common_word_collision:{common_trial_hits[0]}"]
    if dictation_info.get("replacement_safe") and dictation_info.get("suggested_replacement"):
        return []
    if tokens:
        return []
    return [f"dictation_failed:{status}"]


def evaluate_local_gates(
    name: str,
    *,
    min_length: int = DEFAULT_MIN_LENGTH,
    max_length: int = DEFAULT_MAX_LENGTH,
    max_syllables: int = DEFAULT_MAX_SYLLABLES,
    owned_names: Sequence[str] = (),
    rejected_names: set[str] | frozenset[str] = frozenset(),
    skipped_names: set[str] | frozenset[str] = frozenset(),
    frequency_ranks: dict[str, int] | None = None,
    max_frequency_rank: int = DEFAULT_MAX_FREQUENCY_RANK,
    domain_allowlist: frozenset[str] = DEFAULT_DOMAIN_ALLOWLIST,
    tone_profile: str = "organic_grounded",
) -> GateEvaluation:
    """Run all deterministic local hard gates before any network call."""
    word = name.strip().lower()
    reasons: list[str] = []
    if word in rejected_names:
        reasons.append("previously_rejected")
    if word in skipped_names:
        reasons.append("previously_skipped")
    reasons.extend(
        check_length_gate(
            word,
            min_length=min_length,
            max_length=max_length,
            max_syllables=max_syllables,
        )
    )
    reasons.extend(check_owned_proximity_gate(word, owned_names))
    reasons.extend(
        check_frequency_gate(
            word,
            frequency_ranks=frequency_ranks,
            max_frequency_rank=max_frequency_rank,
            domain_allowlist=domain_allowlist,
        )
    )
    reasons.extend(
        check_taste_gate(
            word,
            frequency_ranks=frequency_ranks,
            domain_allowlist=domain_allowlist,
        )
    )
    phonetic_reasons, quality_score = check_phonetics_gate(
        word,
        max_syllables=max_syllables,
        tone_profile=tone_profile,
    )
    reasons.extend(phonetic_reasons)
    return GateEvaluation(
        name=word,
        passed=not reasons,
        reasons=reasons,
        details={
            "length": len(word),
            "syllables": estimate_syllables(word),
            "quality_score": quality_score,
        },
    )
