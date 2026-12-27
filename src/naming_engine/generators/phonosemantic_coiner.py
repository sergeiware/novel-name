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
        "loggia": "Italian loggia, a roofed gallery open along one side",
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
        "viola": "Italian viola, the alto member of the violin family",
        "tenuto": "Italian tenuto, held, a direction to sustain the note's full value",
        "motet": "Old French motet, a vocal composition built from independent parts",
    },
    "mythology": {
        "selene": "Greek Selene, the personification of the moon and its recurring passage",
        "vesta": "Latin Vesta, the Roman goddess of the hearth and its tended flame",
        "atlas": "Greek Atlas, the Titan who bears the weight of the sky",
    },
}
# A stem, its source sense, and a productive ending with its own contribution.
MORPHEMES = {
    "craft": ("text", "Latin textus, woven fabric", "ile", "capable of being worked"),
    "architecture": ("arc", "Latin arcus, a bow or arch", "ant", "an active bearer"),
    "botany": ("germin", "Latin germen, a bud or sprout", "al", "pertaining to a beginning"),
    "geology": ("lith", "Greek lithos, stone", "or", "an agent or instrument"),
    "music": ("son", "Latin sonus, sound", "ic", "pertaining to sound"),
    "mythology": ("numin", "Latin numen, divine presence", "is", "a compact Latin-style ending"),
}
OVERLAPS = {
    "craft": ("text", "Latin textus, woven fabric", "tenon", "a joint cut to fit a mortise"),
    "architecture": ("arc", "Latin arcus, arch", "catena", "Latin catena, a chain"),
    "geology": ("lith", "Greek lithos, stone", "thala", "Greek thalassa, sea"),
}
PALETTES = {
    "organic": ("lmnr", "aoeu", "lnrm"),
    "grounded": ("bdg", "aeou", "nrld"),
    "lively": ("vsz", "eiou", "snrv"),
    "organic_grounded": ("lmnrbdg", "aoeu", "lnrmd"),
}


def _coinages(tone: str) -> Iterator[tuple[str, str, str, str]]:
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
                if (i + offset) % 2 == 0:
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
            # Preserve the meaningful stem and choose a productive noun ending if the
            # adjective is already an ordinary word.
            ending, role = "on", "a compact noun naming a thing"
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
        domains, banned_domains, seen = frame_domains(
            frame, {domain: tuple(words) for domain, words in BORROWINGS.items()}
        )
        tone = frame.get("tone_profile", "organic_grounded")
        mechanism = frame.get("mechanism") or brief.get("description") or "the tool's job"
        counts: Counter[str] = Counter()
        known = quality_lexicon()
        streams = (_coinages(tone), _compressions(domains, seen), _borrowings(domains))
        for name, method, domain, reasoning in round_robin(streams):
            if domain in banned_domains or counts[domain] >= cap or name in seen:
                continue
            if method != "cross_linguistic_borrowing" and (name in known or name in cmu_entries()):
                continue
            if not (5 <= len(name) <= 9 and 2 <= estimate_syllables(name) <= 3):
                continue
            if not score_candidate_quality(name, tone_profile=tone).passed:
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
