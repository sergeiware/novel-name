"""Coinages and cross-domain metaphors from a project's creative frame."""

from __future__ import annotations

import re
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from naming_engine.generators.combinatorial_permuter import overlap_blend
from naming_engine.lexicon import compound_parts
from naming_engine.models import CandidateSeed
from naming_engine.prefilter import CONSONANT_RUN_RE, estimate_syllables
from naming_engine.profiles import DomainProfile
from naming_engine.relevance import clean_seeds

DEFAULT_DOMAINS = {
    "architecture": ("lintel", "louver", "plinth", "corbel", "cupola", "voussoir"),
    "botany": ("calyx", "bract", "xylem", "anther", "frond", "petiole"),
    "geology": ("talus", "basalt", "scree", "cirque", "moraine", "obsidian"),
    "craft": ("bobbin", "shuttle", "spool", "lathe", "tackle", "mortise"),
    "music": ("coda", "tempo", "fugue", "motet", "cello", "cadence"),
    "chemistry": ("mash", "wort", "ester", "retort", "tannin", "ferment"),
    "civic": ("forum", "quorum", "agora", "charter", "rostrum", "borough"),
}
ENDINGS = ("a", "o", "i", "is", "en", "or", "el", "in", "um", "al", "ar")
WORD = re.compile(r"[a-z]+")
RESPELLINGS = (
    (re.compile(r"ck"), "k"),
    (re.compile(r"ph"), "f"),
    (re.compile(r"c(?=[aou])|c$"), "k"),
    (re.compile(r"([bdfgklmnprstz])\1"), r"\1"),
)
type Riff = tuple[str, str, str, str, str, dict[str, str]]


def _round_robin[T](streams: Iterable[Iterable[T]]) -> Iterator[T]:
    pending = deque(map(iter, streams))
    while pending:
        stream = pending.popleft()
        for item in stream:
            pending.append(stream)
            yield item
            break


def _clippings(root: str) -> Iterator[str]:
    for size in range(min(len(root) - 1, 8), 3, -1):
        middle = (len(root) - size) // 2
        yield from (root[:size], root[-size:], root[middle : middle + size])


def _respellings(root: str) -> Iterator[str]:
    for pattern, replacement in RESPELLINGS:
        variant = pattern.sub(replacement, root)
        if variant != root:
            yield variant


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


def _words(raw: Any) -> tuple[str, ...]:
    return tuple(word for word in clean_seeds(raw) if WORD.fullmatch(word))


class CreativeRiffer:
    """Mix five transformations while capping the output attributed to each domain."""

    name = "creative_riffer"

    def generate(
        self, brief: dict[str, Any], profile: DomainProfile, budget: int
    ) -> Iterator[CandidateSeed]:
        frame = brief.get("frame") or {}
        mechanism = str(frame.get("mechanism") or brief.get("description") or "").strip()
        anchors = (*_words(frame.get("roots")), *_words(frame.get("anchors")))
        anchors = anchors or _words(brief.get("seeds"))
        mechanism = mechanism or (
            f"work involving {', '.join(anchors)}" if anchors else "the tool's job"
        )
        excluded_domains = set(clean_seeds(frame.get("banned_surface_domains")))
        excluded_words = set(clean_seeds(frame.get("banned_words")))
        domains = frame.get("domains")
        lexicon = {
            str(domain).strip().lower(): _words(words)
            for domain, words in (DEFAULT_DOMAINS if domains is None else domains).items()
        }
        for domain in excluded_domains:
            excluded_words.update(lexicon.pop(domain, ()))
        lexicon = {
            domain: tuple(word for word in words if word not in excluded_words)
            for domain, words in lexicon.items()
        }
        domain_of = {word: domain for domain, words in lexicon.items() for word in words}
        roots_by_domain = {domain: [] for domain in lexicon}
        for root in dict.fromkeys(anchors):
            domain = domain_of.get(root, "brief")
            if root not in excluded_words and domain not in excluded_domains:
                roots_by_domain.setdefault(domain, []).append((domain, root))
        for root, domain in domain_of.items():
            if root not in anchors:
                roots_by_domain[domain].append((domain, root))
        roots = list(_round_robin(roots_by_domain.values()))

        cap = int(frame.get("max_per_domain", 12))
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
                if root in domain_of and 4 <= len(root) <= 8 and not compound_parts(root):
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
            riff("phonetic_variant", _respellings, "Respells {root} for a sharper sound"),
            blends(),
            riff("root_derivation", _derivations, "Adds a short ending to {root}"),
        )
        counts: Counter[str] = Counter()
        seen = set(excluded_words)
        prefilter = profile.prefilter
        cluster = int(prefilter.get("max_consonant_cluster", 3))
        vowel_ratio = float(prefilter.get("min_vowel_ratio", 0.22))
        for name, method, domain, root, description, extra in _round_robin(streams):
            if counts[domain] >= cap or name in seen or not 4 <= len(name) <= 8:
                continue
            if method != "cross_domain_transfer" and (
                sum(letter in "aeiouy" for letter in name) / len(name) < vowel_ratio
                or any(len(run) > cluster for run in CONSONANT_RUN_RE.findall(name))
                or estimate_syllables(name) > 3
            ):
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
