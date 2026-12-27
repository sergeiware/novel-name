"""Held-out deterministic regression cases for the creative generators."""

from collections import Counter
from typing import Any

from naming_engine.generators import run_generators
from naming_engine.profiles import load_profile
from naming_engine.quality import score_candidate_quality

GENERATORS = ("creative_riffer", "phonosemantic_coiner")
FRAME = {
    "mechanism": "keep parallel work in step when updates arrive at different times",
    "roots": ["escrow", "lattice", "canton"],
    "tone_profile": "organic_grounded",
    "banned_surface_domains": ["botany", "chemistry"],
    "max_per_domain": 6,
}
POSITIVE = (
    "coral",
    "atrium",
    "vigil",
    "canton",
    "lattice",
    "anthropic",
    "valorant",
    "strunk",
    "togi",
)
NEGATIVE = {
    "kanton": "tacky_ck_swap",
    "korbel": "tacky_ck_swap",
    "latice": "tacky_double_drop",
    "openwater": "clunky_compound",
    "shopfloor": "clunky_compound",
    "propolis": None,
    "esplanade": None,
    "beakon": "tacky_ck_swap",
    "comons": "tacky_double_drop",
}
CASES = (
    "anti_tackiness_zero_slop",
    "held_out_taste_separation",
    "cross_domain_diversity",
    "reasoning_completeness",
)


def _separation() -> dict[str, Any]:
    positive = [score_candidate_quality(word).overall for word in POSITIVE]
    negative = {word: score_candidate_quality(word) for word in NEGATIVE}
    pairs = [left > right.overall for left in positive for right in negative.values()]
    pairwise = sum(pairs) / len(pairs)
    positive_mean = sum(positive) / len(positive)
    negative_mean = sum(report.overall for report in negative.values()) / len(negative)
    missed = [word for word, flag in NEGATIVE.items() if flag and flag not in negative[word].flags]
    return {
        "passed": pairwise >= 0.9 and positive_mean - negative_mean >= 0.15 and not missed,
        "pairwise_separation": round(pairwise, 4),
        "positive_mean": round(positive_mean, 4),
        "negative_mean": round(negative_mean, 4),
        "missed_flags": missed,
    }


def run_eval_suite(case: str | None = None) -> dict[str, Any]:
    """Return JSON-ready case metrics and an aggregate gate result."""
    if case is not None and case not in CASES:
        raise ValueError(f"Unknown eval case: {case}. Choose from {', '.join(CASES)}.")
    selected = CASES if case is None else (case,)
    results = {}
    if set(selected) - {"held_out_taste_separation"}:
        profile = load_profile("oss-creative")
        batches = {
            generator: run_generators([generator], {"frame": FRAME}, profile, limit=48)
            for generator in GENERATORS
        }
        rows = [row for batch in batches.values() for row in batch]
        sample_sizes = {generator: len(batch) for generator, batch in batches.items()}
        populated = all(sample_sizes.values())
        if "anti_tackiness_zero_slop" in selected:
            violations = {}
            for row in rows:
                report = score_candidate_quality(row.name, tone_profile=FRAME["tone_profile"])
                if report.flags:
                    violations[row.name] = report.flags
            results["anti_tackiness_zero_slop"] = {
                "passed": populated and not violations,
                "sample_sizes": sample_sizes,
                "violations": violations,
            }
        if "cross_domain_diversity" in selected:
            counts = {
                generator: Counter(row.generation_meta.get("domain", "") for row in batch)
                for generator, batch in batches.items()
            }
            banned = [
                row.name
                for row in rows
                if any(
                    row.generation_meta.get(key) in FRAME["banned_surface_domains"]
                    for key in ("domain", "secondary_domain")
                )
            ]
            diverse = all(
                len(domains) >= 2
                and "" not in domains
                and max(domains.values()) <= FRAME["max_per_domain"]
                for domains in counts.values()
            )
            results["cross_domain_diversity"] = {
                "passed": populated and diverse and not banned,
                "counts_by_generator": counts,
                "banned_candidates": banned,
                "max_per_domain": FRAME["max_per_domain"],
            }
        if "reasoning_completeness" in selected:
            incomplete = []
            for row in rows:
                reasoning = row.generation_meta.get("reasoning")
                if not isinstance(reasoning, str) or len(set(reasoning.lower().split())) < 8:
                    incomplete.append(row.name)
            results["reasoning_completeness"] = {
                "passed": populated and not incomplete,
                "sample_size": len(rows),
                "incomplete_candidates": incomplete,
            }
    if "held_out_taste_separation" in selected:
        results["held_out_taste_separation"] = _separation()
    return {
        "passed": all(result["passed"] for result in results.values()),
        "cases": [{"id": name, **results[name]} for name in selected],
    }
