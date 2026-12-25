"""Tone filter: slurs, sexual words and strongly negative words never become names."""

from __future__ import annotations

import json
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import wn

from naming_engine.lexicon import base_forms, compound_parts, english

TONE_WORDS_FILE = Path(__file__).resolve().parent / "tone_words.json"
# VADER scores run from -4 to 4.
DEFAULT_MIN_VALENCE = -1.8
# Synsets of oewn:2024, the pinned lexicon.
ETHNIC_SLUR = "oewn-06731706-n"
VULGARISM = "oewn-07139048-n"
DISPARAGEMENT = "oewn-06730109-n"
SEXUAL_ROOTS = ("oewn-05520953-n", "oewn-00845915-n")


@lru_cache(maxsize=1)
def _word_lists() -> dict[str, Any]:
    data = json.loads(TONE_WORDS_FILE.read_text(encoding="utf-8"))
    return {"offensive": frozenset(data["offensive"]), "valence": data["valence"]}


def _exemplars(synset_id: str) -> set[str]:
    return {target.id for target in english().synset(synset_id).get_related("is_exemplified_by")}


def _below(synset: wn.Synset, seen: set[str]) -> set[str]:
    if synset.id not in seen:
        seen.add(synset.id)
        for child in synset.get_related("hyponym", "mero_part"):
            _below(child, seen)
    return seen


@lru_cache(maxsize=1)
def _slur_synsets() -> frozenset[str]:
    return frozenset(_exemplars(ETHNIC_SLUR))


@lru_cache(maxsize=1)
def _unfit_synsets() -> frozenset[str]:
    found = _exemplars(VULGARISM) | _exemplars(DISPARAGEMENT)
    for root in SEXUAL_ROOTS:
        _below(english().synset(root), found)
    return frozenset(found)


def _offensive_meaning(word: str) -> bool:
    """A slur in any sense, or a word whose main sense is sexual, vulgar or an insult."""
    senses = [s.id for s in english().synsets(word)]
    slur = any(i in _slur_synsets() for i in senses)
    return slur or (bool(senses) and senses[0] in _unfit_synsets())


@cache
def tone_problem(word: str, min_valence: float = DEFAULT_MIN_VALENCE) -> str | None:
    """Return "offensive" or "negative_tone" when a word is unfit as a name."""
    lists = _word_lists()
    forms = {word, *base_forms(word), *(compound_parts(word) or ()), *word.split("-")}
    if any(form in lists["offensive"] for form in forms) or _offensive_meaning(word):
        return "offensive"
    if any(lists["valence"].get(form, 0.0) <= min_valence for form in forms):
        return "negative_tone"
    return None
