"""Outcome-driven pluggable LLM-as-Judge for naming candidates."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import httpx

from naming_engine.models import CandidateSeed, TasteRule
from naming_engine.profiles import DomainProfile
from naming_engine.quality import assess_quality, estimate_syllables
from naming_engine.ranking import score_feedback_alignment
from naming_engine.storage.adapter import StorageAdapter

JUDGE_WEIGHTS: dict[str, float] = {
    "evocativeness": 0.25,
    "brand_craft": 0.25,
    "naturalness": 0.30,
    "context_fit": 0.20,
}


@dataclass(frozen=True)
class JudgeDimensionScores:
    evocativeness: float
    brand_craft: float
    naturalness: float
    context_fit: float

    def weighted_composite(self) -> float:
        total = (
            JUDGE_WEIGHTS["evocativeness"] * self.evocativeness
            + JUDGE_WEIGHTS["brand_craft"] * self.brand_craft
            + JUDGE_WEIGHTS["naturalness"] * self.naturalness
            + JUDGE_WEIGHTS["context_fit"] * self.context_fit
        )
        return round(min(100.0, max(0.0, total)), 2)


@dataclass(frozen=True)
class JudgeVerdict:
    name: str
    passed: bool
    composite_score: float
    dimensions: JudgeDimensionScores
    rationale: str
    model_id: str
    flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class JudgeBackend(Protocol):
    model_id: str

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]: ...


def build_judge_prompt(
    brief: dict[str, Any],
    profile: DomainProfile,
    candidates: Sequence[str],
    *,
    feedback_history: Sequence[dict[str, Any]] = (),
    positive_exemplars: Sequence[dict[str, Any]] = (),
    negative_exemplars: Sequence[dict[str, Any]] = (),
    candidate_meta: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Build an outcome-driven evaluation rubric prompt from brief, feedback, and exemplars."""
    frame = brief.get("frame") or {}
    lines = [
        "You are an expert naming judge evaluating candidate names on actual brand outcome.",
        "Do not rely on narrow keyword matching; judge each name holistically against the brief.",
        "",
        "## Project Brief & Profile",
        f"- Profile: {profile.name} ({profile.description})",
        f"- Max syllables: {profile.max_syllables}",
        f"- Required primary registries: {', '.join(profile.required_surfaces) or 'none'}",
    ]
    if brief.get("description"):
        lines.append(f"- Description: {brief['description']}")
    if frame.get("mechanism"):
        lines.append(f"- Abstract mechanism: {frame['mechanism']}")
    if frame.get("tone_profile"):
        lines.append(f"- Tone profile: {frame['tone_profile']}")
    if frame.get("roots"):
        lines.append(f"- Conceptual roots: {', '.join(str(r) for r in frame['roots'])}")

    if feedback_history:
        lines.extend(["", "## Verbatim Feedback History"])
        for entry in feedback_history[:15]:
            text = str(entry.get("verbatim_text") or "").strip()
            if text:
                lines.append(f"- {text}")

    if positive_exemplars:
        lines.extend(["", "## Positive Exemplars (Liked / Shortlisted / Locked)"])
        for ex in positive_exemplars[:15]:
            note = f" — {ex['feedback_note']}" if ex.get("feedback_note") else ""
            lines.append(f"- {ex['name']} ({ex.get('verdict', 'liked')}){note}")

    if negative_exemplars:
        lines.extend(["", "## Negative Exemplars (Rejected)"])
        for ex in negative_exemplars[:20]:
            note = f" — {ex['feedback_note']}" if ex.get("feedback_note") else ""
            lines.append(f"- {ex['name']} (rejected){note}")

    lines.extend(
        [
            "",
            "## Evaluation Rubric (score each dimension 0-100)",
            "1. evocativeness: conceptual connection to the abstract frame (not literal/random).",
            "2. brand_craft: memorability and whether a developer would respect and remember it.",
            "3. naturalness: zero-slop check (catches pharma suffixes, mishmash, awkward/silly "
            "associations, clunky compounds, or hollow truncations).",
            "4. context_fit: appropriate length and phonetics for this profile "
            "(crisp daily repo/CLI vs broader company/brand).",
            "",
            "## Candidates to Evaluate",
        ]
    )
    meta_map = candidate_meta or {}
    for cand in candidates:
        meta = meta_map.get(cand.lower()) or {}
        reasoning = meta.get("reasoning") or meta.get("meaning") or ""
        suffix = f" — {reasoning}" if reasoning else ""
        lines.append(f"- {cand}{suffix}")

    lines.extend(
        [
            "",
            'Return ONLY valid JSON: {"verdicts": [{"name": str, "passed": bool, '
            '"evocativeness": number, "brand_craft": number, "naturalness": number, '
            '"context_fit": number, "flags": [str], "rationale": str}]}',
        ]
    )
    return "\n".join(lines)


def parse_llm_verdicts(
    raw_text: str,
    candidates: Sequence[str],
    model_id: str,
) -> list[JudgeVerdict]:
    """Parse structured JSON verdicts from an LLM response."""
    cleaned = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", cleaned)
    if fence:
        cleaned = fence.group(1).strip()
    data = json.loads(cleaned)
    items = data.get("verdicts") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("Judge response must be a JSON list or an object with a 'verdicts' list.")
    by_name: dict[str, dict[str, Any]] = {
        str(item.get("name", "")).strip().lower(): item for item in items if isinstance(item, dict)
    }
    verdicts: list[JudgeVerdict] = []
    for cand in candidates:
        norm = cand.strip().lower()
        item = by_name.get(norm)
        if item is None:
            raise ValueError(f"Judge response omitted candidate {cand!r}.")
        dims = JudgeDimensionScores(
            evocativeness=round(float(item["evocativeness"]), 2),
            brand_craft=round(float(item["brand_craft"]), 2),
            naturalness=round(float(item["naturalness"]), 2),
            context_fit=round(float(item["context_fit"]), 2),
        )
        composite = dims.weighted_composite()
        passed = bool(item.get("passed", composite >= 65.0 and dims.naturalness >= 60.0))
        rationale = str(item.get("rationale") or "").strip() or "Evaluated by outcome rubric."
        flags = [str(f) for f in (item.get("flags") or [])]
        verdicts.append(
            JudgeVerdict(
                name=norm,
                passed=passed,
                composite_score=composite,
                dimensions=dims,
                rationale=rationale,
                model_id=model_id,
                flags=flags,
            )
        )
    return verdicts


class HeuristicCalibrationJudge:
    """Offline deterministic outcome judge for calibration, CI, and fallback execution."""

    def __init__(self, model_id: str = "heuristic-judge-v1") -> None:
        self.model_id = model_id

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]:
        del prompt
        profile: DomainProfile = context["profile"]
        brief: dict[str, Any] = context.get("brief") or {}
        reviews: Sequence[dict[str, Any]] = context.get("reviews") or ()
        taste_rules: Sequence[TasteRule] = context.get("taste_rules") or ()
        candidate_meta: dict[str, dict[str, Any]] = context.get("candidate_meta") or {}
        tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
        anchors = [
            r.pattern_or_text.lower()
            for r in taste_rules
            if r.rule_type == "anchor" and r.polarity == "prefer"
        ]

        verdicts: list[JudgeVerdict] = []
        for cand in candidates:
            norm = cand.strip().lower()
            report = assess_quality(
                norm,
                suite_anchors=anchors,
                tone_profile=tone,
                max_syllables=profile.max_syllables,
            )
            fb_score, fb_notes = score_feedback_alignment(norm, reviews, taste_rules)
            syls = estimate_syllables(norm)
            meta = candidate_meta.get(norm) or {}
            has_reasoning = bool(str(meta.get("reasoning") or meta.get("meaning") or "").strip())

            # 1. Naturalness: heavily gated by structural quality + zero-slop flags
            naturalness = round(report.overall * 100.0, 2)
            if not report.passed:
                naturalness = min(naturalness, 35.0)

            # 2. Context fit: syllable budget + crisp typing length for profile
            if syls <= profile.max_syllables:
                len_bonus = 100.0 if 4 <= len(norm) <= 8 else (85.0 if len(norm) <= 10 else 65.0)
                context_fit = round(0.6 * len_bonus + 0.4 * (report.phonotactic_flow * 100.0), 2)
            else:
                over = syls - profile.max_syllables
                context_fit = round(max(10.0, 40.0 - 15.0 * over), 2)

            # 3. Brand craft: phonotactic flow + anti-tackiness + feedback alignment
            brand_craft = round(
                0.50 * (report.overall * 100.0)
                + 0.30 * fb_score
                + 0.20 * (report.phonotactic_flow * 100.0),
                2,
            )
            if not report.passed:
                brand_craft = min(brand_craft, 40.0)

            # 4. Evocativeness: phonosemantic fit + grounding rationale + feedback alignment
            evoc_base = 55.0 + 30.0 * report.phonosemantic_fit + (10.0 if has_reasoning else 0.0)
            evocativeness = round(min(100.0, 0.7 * evoc_base + 0.3 * fb_score), 2)
            if not report.passed:
                evocativeness = min(evocativeness, 45.0)

            dims = JudgeDimensionScores(
                evocativeness=evocativeness,
                brand_craft=brand_craft,
                naturalness=naturalness,
                context_fit=context_fit,
            )
            composite = dims.weighted_composite()
            passed = (
                report.passed
                and composite >= 65.0
                and dims.naturalness >= 60.0
                and fb_score >= 40.0
            )
            flags = list(report.flags)
            if fb_score < 40.0:
                flags.append("feedback_misalignment")

            if passed:
                rationale = (
                    f"{norm} passes outcome rubric ({composite:.1f}/100): crisp {syls}-syllable "
                    f"form fits {profile.name} (naturalness {dims.naturalness:.0f}, "
                    f"craft {dims.brand_craft:.0f})."
                )
            else:
                reason_str = ", ".join(flags or fb_notes or ["below_threshold"])
                rationale = (
                    f"{norm} rejected by outcome rubric ({composite:.1f}/100): "
                    f"flagged for {reason_str}."
                )

            verdicts.append(
                JudgeVerdict(
                    name=norm,
                    passed=passed,
                    composite_score=composite,
                    dimensions=dims,
                    rationale=rationale,
                    model_id=self.model_id,
                    flags=flags,
                )
            )
        return verdicts


class CallableJudge:
    """Wrap any custom Python callable as a JudgeBackend."""

    def __init__(
        self,
        fn: Callable[[str, Sequence[str], dict[str, Any]], list[JudgeVerdict]],
        *,
        model_id: str = "custom-callable-judge",
    ) -> None:
        self._fn = fn
        self.model_id = model_id

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]:
        return self._fn(prompt, candidates, context)


class OpenAICompatibleJudge:
    """Judge backend calling an OpenAI-compatible Chat Completions endpoint."""

    def __init__(
        self,
        model_id: str = "gpt-4o-mini",
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.model_id = model_id
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.base_url = (
            base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        ).rstrip("/")
        self.timeout = timeout

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]:
        del context
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required for the openai judge backend.")
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model_id,
                "temperature": 0.1,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return parse_llm_verdicts(content, candidates, self.model_id)


class AnthropicJudge:
    """Judge backend calling the Anthropic Messages API."""

    def __init__(
        self,
        model_id: str = "claude-sonnet-4-20250514",
        *,
        api_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.model_id = model_id
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self.timeout = timeout

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]:
        del context
        if not self.api_key:
            raise ValueError("ANTHROPIC_API_KEY is required for the anthropic judge backend.")
        resp = httpx.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            json={
                "model": self.model_id,
                "max_tokens": 2048,
                "temperature": 0.1,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        blocks = resp.json().get("content") or []
        content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        return parse_llm_verdicts(content, candidates, self.model_id)


class GeminiJudge:
    """Judge backend calling the Google Gemini generateContent API."""

    def __init__(
        self,
        model_id: str = "gemini-2.5-flash",
        *,
        api_key: str | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.model_id = model_id
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.timeout = timeout

    def evaluate(
        self,
        prompt: str,
        candidates: Sequence[str],
        context: dict[str, Any],
    ) -> list[JudgeVerdict]:
        del context
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is required for the gemini judge backend.")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_id}:generateContent"
        )
        resp = httpx.post(
            url,
            params={"key": self.api_key},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.1,
                    "responseMimeType": "application/json",
                },
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        parts = resp.json()["candidates"][0]["content"]["parts"]
        content = "".join(p.get("text", "") for p in parts)
        return parse_llm_verdicts(content, candidates, self.model_id)


_CUSTOM_JUDGES: dict[str, JudgeBackend] = {}


def register_judge_backend(name: str, backend: JudgeBackend) -> None:
    _CUSTOM_JUDGES[name] = backend


def get_judge_backend(name: str, *, model_id: str | None = None) -> JudgeBackend:
    if name in _CUSTOM_JUDGES:
        return _CUSTOM_JUDGES[name]
    if name == "heuristic":
        return HeuristicCalibrationJudge(model_id=model_id or "heuristic-judge-v1")
    if name == "openai":
        return OpenAICompatibleJudge(model_id=model_id or "gpt-4o-mini")
    if name == "anthropic":
        return AnthropicJudge(model_id=model_id or "claude-sonnet-4-20250514")
    if name == "gemini":
        return GeminiJudge(model_id=model_id or "gemini-2.5-flash")
    known = ", ".join(sorted({"heuristic", "openai", "anthropic", "gemini", *_CUSTOM_JUDGES}))
    raise ValueError(f"Unknown judge backend {name!r}. Available: {known}")


def judge_project_candidates(
    store: StorageAdapter,
    slug: str,
    *,
    profile: DomainProfile,
    names: Sequence[str] | None = None,
    limit: int = 25,
    backend: str | JudgeBackend = "heuristic",
    model_id: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Evaluate a project's candidates with the outcome judge and persist to agent_evaluations."""
    proj = store.get_project(slug)
    if not proj:
        raise ValueError(f"Unknown project: {slug}")
    brief = proj["brief_json"] or {}
    reviews = store.list_reviews(proj["id"])
    taste_rules = store.get_taste_rules(proj["id"])
    feedback_history = store.list_feedback(project_id=proj["id"], limit=20)

    positive_exemplars = [
        r for r in reviews if r["verdict"] in ("liked", "shortlisted", "locked")
    ]
    negative_exemplars = [r for r in reviews if r["verdict"] == "rejected"]

    candidate_meta: dict[str, dict[str, Any]] = {}
    if names:
        target_names = list(dict.fromkeys(n.strip().lower() for n in names if n.strip()))
        for norm in target_names:
            existing = store.get_candidate_by_name(proj["id"], norm)
            if existing:
                candidate_meta[norm] = dict(existing.get("generation_meta") or {})
    else:
        rows = store.list_candidates(
            proj["id"],
            stage_statuses=["verified_clean", "verified_soft", "filtered"],
            limit=limit,
        )
        target_names = [r["normalized_name"] for r in rows]
        candidate_meta = {
            r["normalized_name"]: dict(r.get("generation_meta") or {}) for r in rows
        }

    judge = (
        get_judge_backend(backend, model_id=model_id) if isinstance(backend, str) else backend
    )
    if not target_names:
        return {
            "project": slug,
            "model_id": judge.model_id,
            "evaluated": 0,
            "passed": 0,
            "rejected": 0,
            "verdicts": [],
        }

    prompt = build_judge_prompt(
        brief,
        profile,
        target_names,
        feedback_history=feedback_history,
        positive_exemplars=positive_exemplars,
        negative_exemplars=negative_exemplars,
        candidate_meta=candidate_meta,
    )
    verdicts = judge.evaluate(
        prompt,
        target_names,
        {
            "project": proj,
            "profile": profile,
            "brief": brief,
            "reviews": reviews,
            "taste_rules": taste_rules,
            "feedback_history": feedback_history,
            "candidate_meta": candidate_meta,
        },
    )

    if persist:
        for verdict in verdicts:
            cand = store.get_candidate_by_name(proj["id"], verdict.name)
            if cand is None:
                store.upsert_candidates(
                    proj["id"],
                    [(CandidateSeed(verdict.name, "manual"), None)],
                    stage_status="filtered",
                )
                cand = store.get_candidate_by_name(proj["id"], verdict.name)
            assert cand is not None
            store.record_evaluation(
                cand["id"],
                verdict.model_id,
                verdict.composite_score,
                asdict(verdict.dimensions),
                verdict.rationale,
            )

    verdicts_sorted = sorted(verdicts, key=lambda v: (-v.composite_score, v.name))
    return {
        "project": slug,
        "model_id": judge.model_id,
        "evaluated": len(verdicts_sorted),
        "passed": sum(1 for v in verdicts_sorted if v.passed),
        "rejected": sum(1 for v in verdicts_sorted if not v.passed),
        "verdicts": [v.as_dict() for v in verdicts_sorted],
    }
