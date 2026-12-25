"""How closely a word is tied to the seed words, from WordNet links and definitions."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import wn

from naming_engine.lexicon import compound_parts, english, lemmas

DEFAULT_HOPS = 3
MIN_ACTIVATION = 0.05
LINK_WEIGHTS = {
    "hypernym": 0.7,
    "hyponym": 0.7,
    "mero_part": 0.8,
    "holo_part": 0.8,
    "mero_member": 0.6,
    "holo_member": 0.6,
    "mero_substance": 0.4,
    "holo_substance": 0.4,
    "similar": 0.7,
    "also": 0.6,
    "has_domain_topic": 0.5,
    "domain_topic": 0.5,
    "entails": 0.5,
    "causes": 0.5,
}
DEFINITION_WEIGHT = 0.75
# One seed on its own cannot make a word fully relevant; agreement between seeds can.
SEED_WEIGHT = 0.6
UNSUPPORTED_SENSE_WEIGHT = 0.4


@dataclass(frozen=True)
class Tie:
    """The strongest link between a word and the seeds."""

    score: float
    seeds: tuple[str, ...]
    relation: str
    hop: int
    synset: str = ""
    definition: str = ""


@dataclass(frozen=True)
class _Reach:
    strength: float
    hop: int
    relation: str


def _fan_out(count: int) -> float:
    return 1 / (1 + 0.35 * math.log(max(1, count)))


def _spread(starts: dict[str, _Reach], hops: int) -> dict[str, _Reach]:
    reached: dict[str, _Reach] = {}
    frontier = dict(starts)
    net = english()
    while frontier:
        following: dict[str, _Reach] = {}
        for synset_id, reach in frontier.items():
            known = reached.get(synset_id)
            if known and known.strength >= reach.strength:
                continue
            reached[synset_id] = reach
            if reach.hop >= hops:
                continue
            for relation, targets in net.synset(synset_id).relations().items():
                weight = LINK_WEIGHTS.get(relation)
                if weight is None:
                    continue
                strength = reach.strength * weight * _fan_out(len(targets))
                if strength < MIN_ACTIVATION:
                    continue
                for target in targets:
                    best = following.get(target.id)
                    if best is None or strength > best.strength:
                        following[target.id] = _Reach(strength, reach.hop + 1, relation)
        frontier = following
    return reached


@lru_cache(maxsize=1)
def _definition_index() -> dict[str, frozenset[str]]:
    """Map every word used in a definition to the synsets it helps define."""
    index: dict[str, set[str]] = defaultdict(set)
    for synset in english().synsets():
        for word in set(re.findall(r"[a-z]+", (synset.definition() or "").lower())):
            index[word].add(synset.id)
    return {word: frozenset(ids) for word, ids in index.items()}


def _seed_reach(seeds: tuple[str, ...], hops: int) -> dict[str, dict[str, _Reach]]:
    """Spread from every seed, trusting the senses that the other seeds also reach."""
    senses = {seed: [s.id for s in english().synsets(seed)] for seed in seeds}
    first = {
        seed: _spread({i: _Reach(1.0, 0, "seed") for i in ids}, hops)
        for seed, ids in senses.items()
    }
    result: dict[str, dict[str, _Reach]] = {}
    for seed, ids in senses.items():
        support = {
            i: sum(
                reach[i].strength for other, reach in first.items() if other != seed and i in reach
            )
            for i in ids
        }
        top = max(support.values(), default=0.0)
        rest = 1 - UNSUPPORTED_SENSE_WEIGHT
        starts = {
            i: _Reach(UNSUPPORTED_SENSE_WEIGHT + rest * support[i] / top if top else 1.0, 0, "seed")
            for i in ids
        }
        reached = _spread(starts, hops)
        defined = _definition_index().get(seed, frozenset())
        strength = DEFINITION_WEIGHT * _fan_out(len(defined))
        for synset_id in defined:
            known = reached.get(synset_id)
            if known is None or strength > known.strength:
                reached[synset_id] = _Reach(strength, 1, "definition")
        result[seed] = reached
    return result


def _specificity(synset: wn.Synset) -> float:
    """Discount broad concepts such as "device", which sit near everything."""
    return 1 / (1 + 0.5 * math.log10(1 + len(synset.hyponyms())))


@lru_cache(maxsize=8)
def _related(seeds: tuple[str, ...], hops: int) -> dict[str, Tie]:
    by_synset: dict[str, dict[str, _Reach]] = defaultdict(dict)
    for seed, reached in _seed_reach(seeds, hops).items():
        for synset_id, reach in reached.items():
            by_synset[synset_id][seed] = reach

    net = english()
    ties: dict[str, Tie] = {}
    for synset_id, reaches in by_synset.items():
        synset = net.synset(synset_id)
        missed = math.prod(1 - SEED_WEIGHT * r.strength for r in reaches.values())
        base = (1 - missed) * _specificity(synset)
        order = sorted(reaches, key=lambda s: (-reaches[s].strength, s))
        nearest = reaches[order[0]]
        for lemma in synset.lemmas():
            if lemma not in lemmas():
                continue
            score = base / (1 + 0.15 * math.log(len(net.synsets(lemma)) or 1))
            if lemma in ties and ties[lemma].score >= score:
                continue
            ties[lemma] = Tie(
                score=round(score, 4),
                seeds=tuple(order[:3]),
                relation=nearest.relation,
                hop=nearest.hop,
                synset=synset_id,
                definition=(synset.definition() or "")[:160],
            )
    for seed in seeds:
        ties[seed] = Tie(1.0, (seed,), "seed", 0)
    for word in lemmas():
        tie = _compound_tie(word, ties, seeds)
        if tie and (word not in ties or tie.score > ties[word].score):
            ties[word] = tie
    return ties


def _compound_tie(word: str, ties: dict[str, Tie], seeds: tuple[str, ...]) -> Tie | None:
    """A compound is related when one half is a seed or both halves are related."""
    parts = compound_parts(word)
    if parts is None or word in seeds:
        return None
    scores = [ties[p].score if p in ties else 0.0 for p in parts]
    if any(p in seeds for p in parts):
        score = 0.5 + 0.3 * min(scores)
    elif all(scores):
        score = 0.9 * min(scores)
    else:
        return None
    synsets = english().synsets(word)
    return Tie(
        score=round(score, 4),
        seeds=tuple(dict.fromkeys(s for p in parts if p in ties for s in ties[p].seeds))[:3],
        relation="compound",
        hop=1,
        synset=synsets[0].id if synsets else "",
        definition=(synsets[0].definition() or "")[:160] if synsets else "",
    )


def clean_seeds(raw: list[Any] | None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(s).strip().lower() for s in raw or [] if str(s).strip()))


def related_words(brief: dict[str, Any]) -> dict[str, Tie]:
    """Every dictionary word with a tie to the brief's seeds, mapped to its strongest tie."""
    seeds = clean_seeds(brief.get("seeds"))
    return _related(seeds, int(brief.get("wordnet_hops", DEFAULT_HOPS))) if seeds else {}
