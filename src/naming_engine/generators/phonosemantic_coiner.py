"""Sound-symbolic coinage, classical compression and craft vocabulary."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from typing import Any

from naming_engine.generators.combinatorial_permuter import overlap_blend
from naming_engine.generators.creative_frame import frame_domains, round_robin
from naming_engine.lexicon import cmu_entries
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.quality import (
    estimate_syllables,
    quality_lexicon,
    score_candidate_quality,
    tone_family,
)

# Each borrowing retains its attested spelling. The gloss explains the source sense.
BORROWINGS = {
    "craft": {
        "tenon": "Old French tenon, a tongue cut to fit a mortise",
        "batik": "Javanese batik, a wax-resist dyeing technique",
        "heddle": "a weaving term for the eye that lifts a warp thread",
    },
    "architecture": {
        "stoa": "Greek stoa, a covered colonnade",
        "torus": "Latin torus, a rounded moulding at the foot of a column",
        "plinth": "Greek plinthos, a squared base supporting a column",
    },
    "botany": {
        "calyx": "Greek kalyx, the cup of sepals protecting a bud",
        "anther": "Greek anthos, flower, via the pollen-bearing part of a stamen",
        "petiole": "Latin petiolus, little stalk, now a leaf's connecting stalk",
    },
    "geology": {
        "talus": "French talus, a slope or apron of fallen rock",
        "basalt": "a geological term for dark, fine-grained volcanic rock",
        "moraine": "French moraine, debris carried and left by a glacier",
    },
    "music": {
        "motet": "Old French motet, a vocal composition built from independent parts",
        "coda": "Italian coda, the concluding passage of a musical piece",
        "timbre": "French timbre, the distinct acoustic color of an instrument",
    },
    "mythology": {
        "selene": "Greek Selene, the personification of the moon and its recurring passage",
        "vesta": "Latin Vesta, the Roman goddess of the hearth and its tended flame",
        "atlas": "Greek Atlas, the Titan who bears the weight of the sky",
    },
}
# Crisp, non-pharma stem compressions using attested vowel/sonorant endings.
MORPHEMES = {
    "craft": ("tect", "Greek tekton, builder or maker", "a", "a clean open-vowel noun ending"),
    "architecture": (
        "stoa",
        "Greek stoa, covered colonnade",
        "ra",
        "a compact architectural cadence",
    ),
    "botany": ("flor", "Latin flos, blossom", "et", "a compact diminutive noun ending"),
    "geology": ("strata", "Latin stratum, layered bed", "ko", "a crisp clipped cadence"),
    "music": ("melo", "Greek melos, song or limb", "va", "a warm resonant vowel close"),
    "mythology": ("vesp", "Latin vesper, evening star", "a", "a compact open-vowel ending"),
}
OVERLAPS = {
    "craft": ("text", "Latin textus, woven fabric", "tenon", "a joint cut to fit a mortise"),
    "architecture": (
        "plinth",
        "Greek plinthos, squared base",
        "thol",
        "Greek tholos, circular hall",
    ),
    "geology": ("talus", "French talus, rock slope", "lustre", "Latin lustrare, soft sheen"),
}
PALETTES = {
    "organic": ("lmnr", "aoeu", "lrmk"),
    "grounded": ("bdg", "aeou", "rdkm"),
    "lively": ("vsz", "eiou", "vkrm"),
    "organic_grounded": ("lmnrbdg", "aoeu", "lrmk"),
}


def _coinages(tone: str, max_syllables: int = 2) -> Iterator[tuple[str, str, str, str]]:
    family = tone_family(tone)
    onsets, vowels, codas = PALETTES[family]
    for offset in range(len(codas)):
        for first_vowel in range(len(vowels)):
            for i, onset in enumerate(onsets):
                v1 = vowels[(first_vowel + i) % len(vowels)]
                v2 = vowels[(first_vowel + i + offset + 1) % len(vowels)]
                bridge = onsets[(i + offset + first_vowel + 1) % len(onsets)]
                if bridge == onset:
                    bridge = onsets[(i + 1) % len(onsets)]
                coda = codas[(i + offset) % len(codas)]
                if max_syllables <= 2 or (i + offset) % 2 == 0:
                    beats = (onset + v1, bridge + v2 + coda)
                    finish = f"closes on {coda}"
                else:
                    v3 = vowels[(first_vowel + i + 2) % len(vowels)]
                    beats = (onset + v1, bridge + v2, coda + v3)
                    finish = f"ends with the vowel {v3}"
                yield (
                    "".join(beats),
                    "phonosemantic_coinage",
                    "sound",
                    f"Shapes {'–'.join(beats)} with the {family.replace('_', ' ')} "
                    f"sound palette. It gives each vowel a clear beat and {finish}",
                )


def _compressions(
    domains: dict[str, tuple[str, ...]], excluded: set[str]
) -> Iterator[tuple[str, str, str, str]]:
    for domain, words in domains.items():
        if not words:
            continue
        if domain in OVERLAPS:
            left, left_gloss, right, right_gloss = OVERLAPS[domain]
            name = overlap_blend(left, right)
            if name and left not in excluded and right not in excluded:
                seam = left[len(name) - len(right) :]
                yield (
                    name,
                    "morpheme_compression",
                    domain,
                    f"Joins {left}- ({left_gloss}) and {right} ({right_gloss}) at shared {seam}",
                )
        if domain not in MORPHEMES:
            continue
        stem, gloss, ending, role = MORPHEMES[domain]
        if stem in excluded:
            continue
        name = stem + ending
        if name in quality_lexicon():
            ending, role = "a", "a compact open-vowel noun ending"
            name = stem + ending
        yield (
            name,
            "morpheme_compression",
            domain,
            f"Compresses {gloss} to {stem}- and joins -{ending} ({role}) "
            "at the consonant–vowel seam",
        )


def _borrowings(domains: dict[str, tuple[str, ...]]) -> Iterator[tuple[str, str, str, str]]:
    def entries(domain: str, words: tuple[str, ...]) -> Iterator[tuple[str, str, str, str]]:
        for word in words:
            gloss = BORROWINGS.get(domain, {}).get(word)
            if gloss:
                yield word, "cross_linguistic_borrowing", domain, f"Borrows {gloss}"

    yield from round_robin(entries(domain, words) for domain, words in domains.items())


class PhonosemanticCoiner:
    """Offer coined sounds, condensed stems and attested cross-domain words."""

    name = "phonosemantic_coiner"

    def generate(
        self, brief: dict[str, Any], profile: DomainProfile, budget: int
    ) -> Iterator[CandidateSeed]:
        frame = brief.get("frame") or {}
        cap = int(frame.get("max_per_domain", 12))
        if budget <= 0 or cap <= 0:
            return
        max_syl = min(
            profile.max_syllables,
            int(profile.prefilter.get("max_syllables", profile.max_syllables)),
        )
        domains, banned_domains, seen = frame_domains(
            frame, {domain: tuple(words) for domain, words in BORROWINGS.items()}
        )
        tone = frame.get("tone_profile", "organic_grounded")
        mechanism = frame.get("mechanism") or brief.get("description") or "the tool's job"
        counts: Counter[str] = Counter()
        known = quality_lexicon()
        streams = (_coinages(tone, max_syl), _compressions(domains, seen), _borrowings(domains))
        for name, method, domain, reasoning in round_robin(streams):
            if domain in banned_domains or counts[domain] >= cap or name in seen:
                continue
            if method != "cross_linguistic_borrowing" and (name in known or name in cmu_entries()):
                continue
            if not (5 <= len(name) <= 9 and 1 <= estimate_syllables(name) <= max_syl):
                continue
            if not score_candidate_quality(
                name, tone_profile=tone, max_syllables=max_syl
            ).passed:
                continue
            seen.add(name)
            counts[domain] += 1
            yield CandidateSeed(
                name,
                self.name,
                {
                    "method": method,
                    "domain": domain,
                    "reasoning": f"{reasoning} to evoke the role described as “{mechanism}”.",
                },
            )
            budget -= 1
            if budget == 0:
                return
