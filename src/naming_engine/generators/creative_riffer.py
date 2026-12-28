"""Coinages and cross-domain metaphors from a project's creative frame."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from naming_engine.generators.combinatorial_permuter import overlap_blend
from naming_engine.generators.creative_frame import frame_domains, frame_words, round_robin
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.quality import (
    CONSONANT_RUN_RE,
    estimate_syllables,
    score_candidate_quality,
)

DEFAULT_DOMAINS = {
    "architecture": (
        "lintel",
        "louver",
        "plinth",
        "corbel",
        "trellis",
        "alcove",
        "terrace",
        "turret",
        "belfry",
        "cloister",
    ),
    "botany": (
        "calyx",
        "bract",
        "xylem",
        "frond",
        "sorrel",
        "sumac",
        "clover",
        "linden",
        "alder",
        "juniper",
    ),
    "geology": (
        "talus",
        "basalt",
        "scree",
        "cirque",
        "moraine",
        "caldera",
        "atoll",
        "geyser",
        "quartz",
        "beryl",
    ),
    "craft": (
        "bobbin",
        "shuttle",
        "spool",
        "lathe",
        "mortise",
        "tenon",
        "bevel",
        "rivet",
        "anvil",
        "easel",
    ),
    "music": (
        "coda",
        "tempo",
        "fugue",
        "cello",
        "rondo",
        "chime",
        "timbre",
        "stanza",
        "chorus",
        "brio",
    ),
    "chemistry": (
        "mash",
        "wort",
        "ester",
        "retort",
        "tannin",
        "ferment",
        "alembic",
        "cobalt",
        "xenon",
        "boron",
    ),
    "civic": (
        "forum",
        "quorum",
        "agora",
        "charter",
        "rostrum",
        "borough",
        "piazza",
        "podium",
        "stoa",
        "plaza",
    ),
    "navigation": (
        "compass",
        "beacon",
        "sextant",
        "bearing",
        "rudder",
        "keel",
        "harbor",
        "marina",
        "cairn",
        "buoy",
    ),
    "optics": (
        "prism",
        "lens",
        "mirror",
        "gleam",
        "glint",
        "luster",
        "halo",
        "corona",
        "shimmer",
        "flare",
    ),
    "astronomy": (
        "pulsar",
        "quasar",
        "nebula",
        "zenith",
        "nadir",
        "orbit",
        "solstice",
        "comet",
        "nova",
        "umbra",
    ),
    "textiles": (
        "loom",
        "warp",
        "weft",
        "twill",
        "linen",
        "satin",
        "velvet",
        "tartan",
        "braid",
        "pleat",
    ),
    "games": (
        "gambit",
        "rally",
        "volley",
        "slalom",
        "wicket",
        "domino",
        "tangram",
        "mancala",
        "checkers",
        "curling",
    ),
}
ENDINGS = ("o", "a", "i", "en", "el")
RESPELLINGS = (
    (re.compile(r"ck"), "k"),
    (re.compile(r"ph"), "f"),
    (re.compile(r"c(?=[aou])|c$"), "k"),
    (re.compile(r"([bdfgklmnprstz])\1"), r"\1"),
)
type Riff = tuple[str, str, str, str, str, dict[str, str]]


def _clippings(root: str) -> Iterator[str]:
    for size in range(min(len(root) - 1, 8), 3, -1):
        middle = (len(root) - size) // 2
        yield from (root[:size], root[-size:], root[middle : middle + size])


def _vowel_riffs(root: str) -> Iterator[str]:
    """Single-vowel shifts on crisp 4-7 letter roots (e.g. bento -> binto, benta)."""
    if not (4 <= len(root) <= 7):
        return
    for idx, ch in enumerate(root):
        if ch in "aeiou":
            for alt in "aeiou":
                if alt != ch:
                    yield root[:idx] + alt + root[idx + 1 :]


def _respellings(root: str) -> Iterator[str]:
    for pattern, replacement in RESPELLINGS:
        for match in pattern.finditer(root):
            yield root[: match.start()] + match.expand(replacement) + root[match.end() :]


def _derivations(root: str) -> Iterator[str]:
    for ending in ENDINGS:
        if root[-1] not in "aeiou" or len(ending) > 1:
            yield root + ending


def _blend(left: str, right: str) -> Iterator[str]:
    # Keep a front piece and a back piece, joined only where their letters overlap.
    for left_size in range(min(len(left), 6), 2, -1):
        for right_size in range(min(len(right), 6), 2, -1):
            joined = overlap_blend(left[:left_size], right[-right_size:])
            if joined and 4 <= len(joined) <= 8 and joined not in (left, right):
                yield joined


class CreativeRiffer:
    """Mix five transformations while capping the output attributed to each domain."""

    name = "creative_riffer"

    def generate(
        self, brief: dict[str, Any], profile: DomainProfile, budget: int
    ) -> Iterator[CandidateSeed]:
        frame = brief.get("frame") or {}
        mechanism = str(frame.get("mechanism") or brief.get("description") or "").strip()
        anchors = (*frame_words(frame.get("roots")), *frame_words(frame.get("anchors")))
        anchors = anchors or frame_words(brief.get("seeds"))
        mechanism = mechanism or (
            f"work involving {', '.join(anchors)}" if anchors else "the tool's job"
        )
        lexicon, excluded_domains, excluded_words = frame_domains(frame, DEFAULT_DOMAINS)
        domain_of = {word: domain for domain, words in lexicon.items() for word in words}
        roots_by_domain: dict[str, list[tuple[str, str]]] = {}
        for root in dict.fromkeys(anchors):
            domain = domain_of.get(root, "brief")
            if root not in excluded_words and domain not in excluded_domains:
                roots_by_domain.setdefault(domain, []).append((domain, root))
        for domain in lexicon:
            roots_by_domain.setdefault(domain, [])
        for root, domain in domain_of.items():
            if root not in anchors:
                roots_by_domain[domain].append((domain, root))
        roots = list(round_robin(roots_by_domain.values()))

        cap = int(frame.get("max_per_domain", 25))
        if budget <= 0 or cap <= 0:
            return

        def riff(
            method: str, transform: Callable[[str], Iterable[str]], description: str
        ) -> Iterator[Riff]:
            for domain, root in roots:
                for name in transform(root):
                    yield name, method, domain, root, description.format(root=root), {}

        def transfers() -> Iterator[Riff]:
            for domain, root in roots:
                if root in domain_of and 4 <= len(root) <= 8:
                    description = f"Borrows the image of {root} from {domain}"
                    yield root, "cross_domain_transfer", domain, root, description, {}

        def blends() -> Iterator[Riff]:
            for domain, left in roots:
                if domain == "brief":
                    continue
                for other_domain, right in roots:
                    if other_domain in (domain, "brief"):
                        continue
                    for name in _blend(left, right):
                        yield (
                            name,
                            "portmanteau",
                            domain,
                            left,
                            f"Blends {left} from {domain} with {right} from {other_domain}",
                            {"secondary_root": right, "secondary_domain": other_domain},
                        )

        streams = (
            transfers(),
            riff("clipping", _clippings, "Keeps a compact piece of {root}"),
            blends(),
            riff("root_derivation", _derivations, "Adds a short ending to {root}"),
            riff("vowel_riff", _vowel_riffs, "Shifts a vowel in {root} for a fresh open variant"),
        )
        if frame.get("allow_respellings") is True:
            streams = (
                *streams[:2],
                riff("phonetic_variant", _respellings, "Respells {root} for a sharper sound"),
                *streams[2:],
            )
        tone = frame.get("tone_profile", "organic_grounded")
        counts: Counter[str] = Counter()
        seen = set(excluded_words)
        prefilter = profile.prefilter
        cluster = int(prefilter.get("max_consonant_cluster", 3))
        vowel_ratio = float(prefilter.get("min_vowel_ratio", 0.22))
        max_syl = min(
            profile.max_syllables,
            int(prefilter.get("max_syllables", profile.max_syllables)),
        )
        for name, method, domain, root, description, extra in round_robin(streams):
            if counts[domain] >= cap or name in seen or not 4 <= len(name) <= 8:
                continue
            if method != "cross_domain_transfer" and (
                sum(letter in "aeiouy" for letter in name) / len(name) < vowel_ratio
                or any(len(run) > cluster for run in CONSONANT_RUN_RE.findall(name))
                or estimate_syllables(name) > max_syl
            ):
                continue
            if not score_candidate_quality(name, tone_profile=tone, max_syllables=max_syl).passed:
                continue
            seen.add(name)
            counts[domain] += 1
            yield CandidateSeed(
                name=name,
                generator_name=self.name,
                generation_meta={
                    "method": method,
                    "domain": domain,
                    "source_root": root,
                    "reasoning": f"{description} to evoke the role described as “{mechanism}”.",
                    **extra,
                },
            )
            budget -= 1
            if budget == 0 or all(counts[domain] >= cap for domain in roots_by_domain):
                return
