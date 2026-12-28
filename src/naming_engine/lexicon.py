"""Shared access to Open English WordNet: lookup, morphology and closed compounds."""

from __future__ import annotations

import re
import threading
from functools import cache, lru_cache

import cmudict
import wn
from wn.morphy import Morphy

wn.config.allow_multithreading = True
_WN_LOCK = threading.RLock()

DEFAULT_LEXICON = "oewn:2024"
MIN_COMPOUND_PART = 3
# Word-forming endings that are also dictionary words, so "spineless" is not a compound.
ENDINGS = frozenset(
    {"able", "age", "ate", "ful", "hood", "ion", "ism", "less", "like", "man", "men", "ship"}
    | {"some", "ward", "wards", "wise", "woman", "women"}
)


class WordNetUnavailableError(RuntimeError):
    """The WordNet data is not installed and could not be downloaded."""


@lru_cache(maxsize=1)
def english() -> wn.Wordnet:
    with _WN_LOCK:
        installed = {lex.specifier() for lex in wn.lexicons()}
        if DEFAULT_LEXICON not in installed:
            try:
                wn.download(DEFAULT_LEXICON)
            except Exception as exc:
                raise WordNetUnavailableError(
                    f"WordNet data {DEFAULT_LEXICON} is missing and could not be downloaded. "
                    f"Run: python -m wn download {DEFAULT_LEXICON}"
                ) from exc
        return wn.Wordnet(DEFAULT_LEXICON)


@lru_cache(maxsize=1)
def cmu_entries() -> dict[str, list[list[str]]]:
    return cmudict.dict()


@lru_cache(maxsize=1)
def lemmas() -> frozenset[str]:
    """Single lowercase words in WordNet, which leaves out proper nouns."""
    with _WN_LOCK:
        return frozenset(
            w for w in english().lemmas() if w.islower() and w.isalpha() and w.isascii()
        )


@lru_cache(maxsize=1)
def _morphy() -> Morphy:
    with _WN_LOCK:
        return Morphy(english())


@cache
def base_forms(word: str) -> frozenset[str]:
    """Dictionary forms this word may be an inflection of, by spelling alone."""
    with _WN_LOCK:
        return frozenset(b for found in _morphy()(word).values() for b in found if b != word)


@cache
def is_inflected(word: str) -> bool:
    """True for plurals, participles and gerunds, false for words like bed and spring.

    Morphy alone reads "bed" as the past tense of "be". A word with its own entry therefore
    counts as inflected only when WordNet ties that entry to the base form.
    """
    with _WN_LOCK:
        bases = {
            (pos, base) for pos, found in _morphy()(word).items() for base in found if base != word
        }
        if not bases:
            return False
        own = [w for w in english().words(word) if w.lemma() == word]
        if not own or any(pos == "n" for pos, _ in bases):
            return True
        own_pos = {w.pos for w in own}
        verbs = {base for pos, base in bases if pos == "v"}
        if not verbs or "v" in own_pos:
            return False
        if own_pos & {"a", "s"}:
            return True
        derived = {
            target.word().lemma()
            for entry in own
            for sense in entry.senses()
            for target in sense.get_related("derivation")
        }
        return bool(verbs & derived)


def _phones(word: str) -> list[list[str]]:
    return [[p.rstrip("012") for p in phones] for phones in cmu_entries().get(word, [])]


def _is_compound(word: str, left: str, right: str) -> bool:
    """Tell "hubcap" from accidents such as "rigidly", which is not rig plus idly."""
    whole = _phones(word)
    if whole:
        return any(a + b in whole for a in _phones(left) for b in _phones(right))
    if min(len(left), len(right)) > MIN_COMPOUND_PART:
        return True
    with _WN_LOCK:
        text = " ".join(s.definition() or "" for s in english().synsets(word)).lower()
    return any(re.search(rf"\b{part}\b", text) for part in (left, right))


@cache
def is_pure_adjective(word: str) -> bool:
    """True when WordNet lists the word only as an adjective (no noun or verb senses)."""
    with _WN_LOCK:
        entries = [w for w in english().words(word) if w.lemma() == word]
        if not entries:
            return False
        pos = {w.pos for w in entries}
    return bool(pos) and pos <= {"a", "s"}


@cache
def is_pure_verb(word: str) -> bool:
    """True when WordNet lists the word only as a verb (no noun senses)."""
    with _WN_LOCK:
        entries = [w for w in english().words(word) if w.lemma() == word]
        if not entries:
            return False
        pos = {w.pos for w in entries}
    return pos == {"v"}


@cache
def compound_parts(word: str) -> tuple[str, str] | None:
    """Split a closed compound such as "paddlewheel" into its two words."""
    known, spoken = lemmas(), cmu_entries()
    if word not in known:
        return None
    for cut in range(len(word) - MIN_COMPOUND_PART, MIN_COMPOUND_PART - 1, -1):
        left, right = word[:cut], word[cut:]
        if right in ENDINGS or not all(p in known and p in spoken for p in (left, right)):
            continue
        if _is_compound(word, left, right):
            return left, right
    return None
