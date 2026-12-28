"""Held-out deterministic regression cases for the creative generators, gates, and judge."""

from collections import Counter
from typing import Any

from naming_engine.generators import run_generators
from naming_engine.judge import HeuristicCalibrationJudge, build_judge_prompt
from naming_engine.profiles import load_profile
from naming_engine.quality import assess_quality, score_candidate_quality
from naming_engine.ranking import score_candidate_composite
from naming_engine.review_doc import render_review_markdown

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
LOOP2_REJECTED_EXEMPLARS = (
    "verdan",
    "arborin",
    "arcant",
    "terral",
    "lithala",
    "lithor",
    "outcrop",
    "cupola",
    "overlook",
    "trace",
    "comical",
    "lashing",
    "steelworker",
    "barnstorm",
    "badod",
    "dogelu",
)
LOOP2_POSITIVE_REPO_ANCHORS = (
    "coral",
    "canton",
    "lattice",
    "morpheme",
    "togi",
    "flok",
    "strunk",
    "tecta",
)
CASES = (
    "anti_tackiness_zero_slop",
    "held_out_taste_separation",
    "cross_domain_diversity",
    "reasoning_completeness",
    "pharma_suffix_and_slop_rejection",
    "hard_registry_availability_gate",
    "judge_exemplar_calibration",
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


def _pharma_suffix_and_slop_rejection() -> dict[str, Any]:
    repo_profile = load_profile("oss-creative")
    startup_profile = load_profile("startup-company")

    missed_rejects: dict[str, dict[str, Any]] = {}
    for word in LOOP2_REJECTED_EXEMPLARS:
        report = assess_quality(word, max_syllables=repo_profile.max_syllables)
        if report.pass_gate or report.overall > 0.45:
            missed_rejects[word] = {
                "overall": report.overall,
                "passed": report.pass_gate,
                "flags": report.flags,
            }

    failed_anchors: dict[str, dict[str, Any]] = {}
    for word in LOOP2_POSITIVE_REPO_ANCHORS:
        report = assess_quality(word, max_syllables=repo_profile.max_syllables)
        if not report.pass_gate:
            failed_anchors[word] = {
                "overall": report.overall,
                "flags": report.flags,
            }

    anthropic_startup = assess_quality("anthropic", max_syllables=startup_profile.max_syllables)
    cupola_repo = assess_quality("cupola", max_syllables=repo_profile.max_syllables)
    syllable_budget_ok = anthropic_startup.pass_gate and not cupola_repo.pass_gate

    return {
        "passed": not missed_rejects and not failed_anchors and syllable_budget_ok,
        "repo_max_syllables": repo_profile.max_syllables,
        "startup_max_syllables": startup_profile.max_syllables,
        "missed_rejects": missed_rejects,
        "failed_anchors": failed_anchors,
        "anthropic_passes_startup": anthropic_startup.pass_gate,
        "three_syllable_fails_repo": not cupola_repo.pass_gate,
    }


def _hard_registry_availability_gate() -> dict[str, Any]:
    oss_profile = load_profile("oss-creative")
    web_profile = load_profile("web-ui")

    # Taken on PyPI & crates.io for oss-creative even though free on Homebrew
    oss_taken = score_candidate_composite(
        "coral",
        collisions={
            "pypi": {"status": "taken"},
            "crates": {"status": "taken"},
            "homebrew": {"status": "available"},
        },
        required_surfaces=oss_profile.required_surfaces,
        max_syllables=oss_profile.max_syllables,
    )
    # Free on PyPI & crates.io for oss-creative even if taken on Homebrew & npm
    oss_free = score_candidate_composite(
        "tecta",
        collisions={
            "pypi": {"status": "available"},
            "crates": {"status": "available"},
            "npm": {"status": "taken"},
            "homebrew": {"status": "taken"},
        },
        required_surfaces=oss_profile.required_surfaces,
        max_syllables=oss_profile.max_syllables,
    )
    # Taken on npm for web-ui even though free on Homebrew & PyPI
    web_taken = score_candidate_composite(
        "canton",
        collisions={
            "npm": {"status": "taken"},
            "pypi": {"status": "available"},
            "homebrew": {"status": "available"},
        },
        required_surfaces=web_profile.required_surfaces,
        max_syllables=web_profile.max_syllables,
    )

    survivors = [
        {
            "name": "coral",
            "generation_meta": {"reasoning": "Reef structure for layered state."},
            "dictation": {"status": "passed", "heard": 20, "total": 20},
            "collisions": {
                "pypi": {"status": "taken"},
                "crates": {"status": "taken"},
                "homebrew": {"status": "available"},
            },
        },
        {
            "name": "tecta",
            "generation_meta": {"reasoning": "Protective covering for shared memory."},
            "dictation": {"status": "passed", "heard": 20, "total": 20},
            "collisions": {
                "pypi": {"status": "available"},
                "crates": {"status": "available"},
                "homebrew": {"status": "taken"},
            },
        },
    ]
    default_md = render_review_markdown(
        {"slug": "gate-demo", "domain_profile": "oss-creative"},
        survivors,
        [],
        [],
        profile=oss_profile,
    )
    with_disq_md = render_review_markdown(
        {"slug": "gate-demo", "domain_profile": "oss-creative"},
        survivors,
        [],
        [],
        profile=oss_profile,
        include_disqualified=True,
    )

    checks = {
        "homebrew_never_required": "homebrew" not in oss_profile.required_surfaces
        and "homebrew" not in web_profile.required_surfaces,
        "oss_taken_disqualified": not oss_taken.registry_gate_passed
        and oss_taken.composite_score == 0.0,
        "oss_free_passes": oss_free.registry_gate_passed and oss_free.composite_score > 0.0,
        "web_taken_disqualified": not web_taken.registry_gate_passed
        and web_taken.composite_score == 0.0,
        "excluded_from_default_export": "`coral`" not in default_md and "`tecta`" in default_md,
        "included_when_requested": "`coral`" in with_disq_md and "`tecta`" in with_disq_md,
    }
    return {"passed": all(checks.values()), "checks": checks}


def _judge_exemplar_calibration() -> dict[str, Any]:
    profile = load_profile("oss-creative")
    judge = HeuristicCalibrationJudge()
    all_candidates = list(LOOP2_POSITIVE_REPO_ANCHORS) + list(LOOP2_REJECTED_EXEMPLARS)
    brief = {"description": "Cross-repo developer harness", "frame": FRAME}
    feedback_history = [
        {"verbatim_text": "Reject pharma Latin suffixes and clunky two-word compounds."}
    ]
    prompt = build_judge_prompt(
        brief,
        profile,
        all_candidates,
        feedback_history=feedback_history,
    )
    verdicts = judge.evaluate(
        prompt,
        all_candidates,
        {"profile": profile, "brief": brief, "reviews": [], "taste_rules": []},
    )
    by_name = {v.name: v for v in verdicts}
    pos_scores = [by_name[w].composite_score for w in LOOP2_POSITIVE_REPO_ANCHORS]
    neg_scores = [by_name[w].composite_score for w in LOOP2_REJECTED_EXEMPLARS]
    pairs = [p > n for p in pos_scores for n in neg_scores]
    pairwise = sum(pairs) / len(pairs)
    pos_passed = all(by_name[w].passed for w in LOOP2_POSITIVE_REPO_ANCHORS)
    neg_rejected = all(not by_name[w].passed for w in LOOP2_REJECTED_EXEMPLARS)
    rationales_ok = all(bool(v.rationale.strip()) for v in verdicts)
    return {
        "passed": pairwise >= 0.95 and pos_passed and neg_rejected and rationales_ok,
        "pairwise_separation": round(pairwise, 4),
        "positive_mean": round(sum(pos_scores) / len(pos_scores), 2),
        "negative_mean": round(sum(neg_scores) / len(neg_scores), 2),
        "all_positives_passed": pos_passed,
        "all_negatives_rejected": neg_rejected,
        "rationales_complete": rationales_ok,
    }


def run_eval_suite(case: str | None = None) -> dict[str, Any]:
    """Return JSON-ready case metrics and an aggregate gate result."""
    if case is not None and case not in CASES:
        raise ValueError(f"Unknown eval case: {case}. Choose from {', '.join(CASES)}.")
    selected = CASES if case is None else (case,)
    results = {}
    generator_cases = {
        "anti_tackiness_zero_slop",
        "cross_domain_diversity",
        "reasoning_completeness",
    }
    if set(selected) & generator_cases:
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
                report = assess_quality(
                    row.name,
                    tone_profile=FRAME["tone_profile"],
                    max_syllables=profile.max_syllables,
                )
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
    if "pharma_suffix_and_slop_rejection" in selected:
        results["pharma_suffix_and_slop_rejection"] = _pharma_suffix_and_slop_rejection()
    if "hard_registry_availability_gate" in selected:
        results["hard_registry_availability_gate"] = _hard_registry_availability_gate()
    if "judge_exemplar_calibration" in selected:
        results["judge_exemplar_calibration"] = _judge_exemplar_calibration()
    return {
        "passed": all(result["passed"] for result in results.values()),
        "cases": [{"id": name, **results[name]} for name in selected],
    }
