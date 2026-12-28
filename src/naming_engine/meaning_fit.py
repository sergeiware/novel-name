"""Meaning-fit scoring: fast local TF-IDF/semantic embedding first, then batched model judge."""

from __future__ import annotations

import json
import math
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from functools import cache
from typing import Any

import numpy as np

from naming_engine.lexicon import english

_WORD_RE = re.compile(r"[a-z]{3,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "onto",
        "over",
        "under",
        "have",
        "has",
        "are",
        "was",
        "were",
        "not",
        "but",
        "one",
        "two",
        "can",
        "will",
        "use",
        "used",
        "using",
        "more",
        "most",
        "some",
        "such",
        "any",
        "all",
        "its",
        "their",
        "them",
        "they",
        "who",
        "which",
        "when",
        "where",
        "what",
        "how",
        "about",
        "like",
        "just",
        "also",
        "very",
        "make",
        "made",
        "being",
        "been",
        "having",
        "something",
        "someone",
        "anything",
        "thing",
        "things",
        "person",
        "people",
        "state",
        "form",
        "kind",
        "type",
        "part",
        "act",
        "action",
    }
)

# Domain-concept expansion terms for physics/alignment/coordination/substrate briefs.
_CONCEPT_LEXICON: dict[str, tuple[str, ...]] = {
    "substrate": (
        "lattice",
        "stratum",
        "matrix",
        "bed",
        "base",
        "foundation",
        "layer",
        "mantle",
        "scaffold",
        "frame",
    ),
    "chassis": (
        "frame",
        "structure",
        "shell",
        "housing",
        "harness",
        "rig",
        "skeleton",
        "truss",
        "keel",
        "spine",
    ),
    "condensed": (
        "phonon",
        "plasmon",
        "magnon",
        "spinon",
        "roton",
        "phason",
        "quanta",
        "crystal",
        "lattice",
        "solid",
        "phase",
    ),
    "align": (
        "cohere",
        "sync",
        "phase",
        "tune",
        "plumb",
        "level",
        "axis",
        "vector",
        "orient",
        "converge",
        "quorum",
    ),
    "coordinate": (
        "quorum",
        "consensus",
        "nexus",
        "conduit",
        "relay",
        "hub",
        "mesh",
        "node",
        "synapse",
        "bridge",
        "bond",
    ),
    "modular": (
        "module",
        "unit",
        "block",
        "cell",
        "slot",
        "socket",
        "coupler",
        "joint",
        "hinge",
        "key",
        "tenon",
    ),
    "craft": (
        "anvil",
        "foundry",
        "forge",
        "lathe",
        "loom",
        "heddle",
        "caliper",
        "vernier",
        "fulcrum",
        "capstan",
        "trestle",
    ),
}


def _tokenize(text: str) -> list[str]:
    return [tok for tok in _WORD_RE.findall(text.lower()) if tok not in _STOPWORDS]


def _char_ngrams(word: str) -> list[str]:
    padded = f"^{word.lower()}$"
    grams: list[str] = []
    for n in (2, 3):
        for i in range(len(padded) - n + 1):
            grams.append(f"#{padded[i : i + n]}")
    return grams


@cache
def wordnet_meaning_text(word: str) -> str:
    """Return a concise semantic text (definitions + hypernyms + lexnames) for a dictionary word."""
    wn_en = english()
    synsets = list(wn_en.synsets(word))
    if not synsets:
        return ""
    parts: list[str] = []
    for syn in synsets[:3]:
        raw_lex = getattr(syn, "lexfile", None)
        lex = raw_lex() if callable(raw_lex) else (raw_lex or "")
        if lex:
            parts.append(lex.replace(".", " "))
        defn = (syn.definition() or "").strip()
        if defn:
            parts.append(defn)
        for hyp in syn.hypernyms()[:2]:
            for lem in hyp.lemmas()[:2]:
                parts.append(lem.replace("_", " "))
    return " ".join(parts)


def _expand_brief_tokens(brief_text: str) -> list[str]:
    toks = _tokenize(brief_text)
    expanded = list(toks)
    tok_set = set(toks)
    for key, extras in _CONCEPT_LEXICON.items():
        if key in tok_set or any(key in t for t in tok_set):
            expanded.extend(extras)
    return expanded


def _vectorize(doc_tokens: list[list[str]]) -> np.ndarray:
    vocab: dict[str, int] = {}
    df: dict[int, int] = {}
    for toks in doc_tokens:
        seen_ids: set[int] = set()
        for t in toks:
            idx = vocab.get(t)
            if idx is None:
                idx = len(vocab)
                vocab[t] = idx
            if idx not in seen_ids:
                df[idx] = df.get(idx, 0) + 1
                seen_ids.add(idx)
    if not vocab:
        return np.zeros((len(doc_tokens), 1), dtype=np.float32)
    n_docs = len(doc_tokens)
    mat = np.zeros((n_docs, len(vocab)), dtype=np.float32)
    for row, toks in enumerate(doc_tokens):
        if not toks:
            continue
        counts: dict[int, int] = {}
        for t in toks:
            idx = vocab[t]
            counts[idx] = counts.get(idx, 0) + 1
        for idx, cnt in counts.items():
            idf = math.log((1.0 + n_docs) / (1.0 + df[idx])) + 1.0
            mat[row, idx] = (1.0 + math.log(cnt)) * idf
        norm = float(np.linalg.norm(mat[row]))
        if norm > 0.0:
            mat[row] /= norm
    return mat


@dataclass(frozen=True)
class MeaningFitScore:
    name: str
    embedding_score: float  # 0-100
    judge_score: float | None  # 0-100 when model judge ran
    combined_score: float  # 0-100
    passed: bool
    meaning: str
    rationale: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def score_meaning_embeddings(
    candidates: Sequence[tuple[str, str]],
    *,
    brief_text: str,
    positive_exemplars: Sequence[str] = (),
    negative_exemplars: Sequence[str] = (),
    min_embedding_score: float = 25.0,
) -> list[MeaningFitScore]:
    """Fast local numpy TF-IDF + char-ngram semantic fit score against brief and exemplars."""
    if not candidates:
        return []
    brief_toks = _expand_brief_tokens(brief_text)
    pos_list = [p.strip().lower() for p in positive_exemplars if p.strip()]
    neg_list = [n.strip().lower() for n in negative_exemplars if n.strip()]

    cand_docs: list[list[str]] = []
    meanings: list[str] = []
    for name, raw_meaning in candidates:
        norm = name.strip().lower()
        meaning = raw_meaning.strip() or wordnet_meaning_text(norm)
        meanings.append(meaning)
        toks = _tokenize(f"{norm} {meaning}") + _char_ngrams(norm)
        cand_docs.append(toks)

    pos_docs = [_tokenize(f"{p} {wordnet_meaning_text(p)}") + _char_ngrams(p) for p in pos_list]
    neg_docs = [_tokenize(f"{n} {wordnet_meaning_text(n)}") + _char_ngrams(n) for n in neg_list]

    all_docs = [brief_toks, *cand_docs, *pos_docs, *neg_docs]
    mat = _vectorize(all_docs)
    brief_vec = mat[0]
    cand_mat = mat[1 : 1 + len(candidates)]

    pos_centroid: np.ndarray | None = None
    if pos_docs:
        p_mat = mat[1 + len(candidates) : 1 + len(candidates) + len(pos_docs)]
        pos_centroid = p_mat.mean(axis=0)
        p_norm = float(np.linalg.norm(pos_centroid))
        if p_norm > 0:
            pos_centroid /= p_norm

    neg_centroid: np.ndarray | None = None
    if neg_docs:
        n_mat = mat[1 + len(candidates) + len(pos_docs) :]
        neg_centroid = n_mat.mean(axis=0)
        n_norm = float(np.linalg.norm(neg_centroid))
        if n_norm > 0:
            neg_centroid /= n_norm

    out: list[MeaningFitScore] = []
    for idx, (name, _) in enumerate(candidates):
        vec = cand_mat[idx]
        brief_sim = float(np.dot(vec, brief_vec))
        # Scale brief cosine similarity (typically 0.0 - 0.35 in TF-IDF) into 0-100.
        brief_pts = min(100.0, max(0.0, brief_sim * 260.0))

        exemplar_pts = 50.0
        if pos_centroid is not None:
            pos_sim = float(np.dot(vec, pos_centroid))
            neg_sim = float(np.dot(vec, neg_centroid)) if neg_centroid is not None else 0.0
            margin = pos_sim - neg_sim
            exemplar_pts = min(100.0, max(0.0, 50.0 + margin * 180.0))

        # Blend brief semantic alignment (65%) with exemplar style/meaning alignment (35%).
        emb_score = round(0.65 * brief_pts + 0.35 * exemplar_pts, 2)
        out.append(
            MeaningFitScore(
                name=name.strip().lower(),
                embedding_score=emb_score,
                judge_score=None,
                combined_score=emb_score,
                passed=emb_score >= min_embedding_score,
                meaning=meanings[idx][:160],
                rationale=f"brief_sim={brief_sim:.3f}, exemplar_pts={exemplar_pts:.1f}",
            )
        )
    return out


def build_brief_text(brief: dict[str, Any] | None) -> str:
    """Flatten a project's brief_json into a clean semantic query string."""
    if not brief:
        return ""
    parts: list[str] = []
    for key in ("description", "summary", "role", "purpose", "direction", "notes"):
        val = brief.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    frame = brief.get("frame") or {}
    if isinstance(frame, dict):
        for key in ("mechanism", "metaphor", "tone_profile", "domain", "feel"):
            val = frame.get(key)
            if isinstance(val, str) and val.strip():
                parts.append(val.strip())
        roots = frame.get("roots")
        if isinstance(roots, list):
            parts.extend(str(r).strip() for r in roots if str(r).strip())
    for key in ("seeds", "themes", "keywords", "positive_examples"):
        vals = brief.get(key)
        if isinstance(vals, list):
            parts.extend(str(v).strip() for v in vals if str(v).strip())
    return " ".join(parts).strip()


def judge_meaning_batches(
    scored: Sequence[MeaningFitScore],
    *,
    brief_text: str,
    positive_exemplars: Sequence[str] = (),
    batch_size: int = 30,
    min_judge_score: float = 65.0,
    judge_callable: Callable[[str], str] | None = None,
) -> list[MeaningFitScore]:
    """Run a batched model judge over embedding survivors; below bar or no reason fails."""
    if not scored:
        return []
    if judge_callable is None:
        return list(scored)

    updated: list[MeaningFitScore] = []
    for start in range(0, len(scored), max(1, batch_size)):
        batch = scored[start : start + max(1, batch_size)]
        prompt_lines = [
            "You are a strict product naming judge.",
            "Score each candidate 0-100 on how well its meaning, feel, and craft fit this brief.",
            (
                "Strong passes (68-100, pass=true): crisp domain/technical/craft words whose "
                "meaning directly fits the brief, OR punchy, playful, memorable 4-6 letter coined "
                "words with natural pronunciation and crisp consonant-vowel cadence."
            ),
            (
                "Hard rejects (score <= 25, pass=false): random unrelated everyday words, "
                "diseases, death, insults, places, nationalities, religion/clergy, "
                "body parts, retail/commercial jargon, or awkward half-chopped stems."
            ),
            (
                "For every candidate, write ONE short plain-English line (max 120 chars) "
                "in `reason` explaining why it fits this project (or why it fails)."
            ),
            "",
            f"Project brief: {brief_text}",
        ]
        if positive_exemplars:
            prompt_lines.append(
                f"Positive direction examples (liked style/feel): {', '.join(positive_exemplars)}"
            )
        prompt_lines.extend(["", "Candidates:"])
        for item in batch:
            desc = item.meaning or "(coined word)"
            prompt_lines.append(f"- {item.name}: {desc}")
        prompt_lines.extend(
            [
                "",
                (
                    'Return ONLY valid JSON: {"scores": '
                    '[{"name": str, "score": number, "pass": bool, "reason": str}]}'
                ),
            ]
        )
        raw = judge_callable("\n".join(prompt_lines))
        cleaned = raw.strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", cleaned)
        if fence:
            cleaned = fence.group(1).strip()
        else:
            obj_match = re.search(r"\{[\s\S]*\}", cleaned)
            if obj_match:
                cleaned = obj_match.group(0)
        parsed = json.loads(cleaned)
        rows = parsed.get("scores") if isinstance(parsed, dict) else parsed
        by_name = {
            str(r.get("name", "")).strip().lower(): r for r in (rows or []) if isinstance(r, dict)
        }
        for item in batch:
            verdict = by_name.get(item.name)
            if verdict is None:
                updated.append(
                    MeaningFitScore(
                        name=item.name,
                        embedding_score=item.embedding_score,
                        judge_score=0.0,
                        combined_score=0.0,
                        passed=False,
                        meaning=item.meaning,
                        rationale="omitted_by_model_judge",
                    )
                )
                continue
            j_score = round(float(verdict.get("score", 0.0)), 2)
            reason_line = " ".join(str(verdict.get("reason") or "").split())[:160]
            # No plain-English rationale line -> no entry.
            j_pass = (
                bool(verdict.get("pass", j_score >= min_judge_score))
                and (j_score >= min_judge_score)
                and bool(reason_line)
            )
            combined = round(0.25 * item.embedding_score + 0.75 * j_score, 2)
            updated.append(
                MeaningFitScore(
                    name=item.name,
                    embedding_score=item.embedding_score,
                    judge_score=j_score,
                    combined_score=combined,
                    passed=j_pass,
                    meaning=item.meaning,
                    rationale=reason_line,
                )
            )
    return updated


_BOILERPLATE_PHRASES: tuple[str, ...] = (
    "pairs cleanly with",
    "crisp two-beat",
    "crisp two beats",
    "two bouncy syllables",
    "punchy two-syllable",
    "easy to say and remember",
)


def _is_boilerplate_reason(reason: str) -> bool:
    low = reason.strip().lower()
    if len(low) < 12:
        return True
    return any(phrase in low for phrase in _BOILERPLATE_PHRASES)


def compare_meaning_pairs(
    pairs: Sequence[tuple[tuple[str, str], tuple[str, str]]],
    *,
    brief_text: str,
    liked_anchors: Sequence[str] = (),
    rejected_anchors: Sequence[str] = (),
    batch_size: int = 20,
    judge_callable: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Run batched pairwise A-vs-B preference comparisons using liked and rejected anchors."""
    if not pairs or judge_callable is None:
        return []
    out: list[dict[str, Any]] = []
    for start in range(0, len(pairs), max(1, batch_size)):
        batch = pairs[start : start + max(1, batch_size)]
        lines = [
            "You are a comparative product-naming evaluator. Do NOT praise candidates.",
            "For each numbered pair (A vs B), pick the ONE name (A or B) that better fits "
            "this project's taste and meaning.",
            "Taste rules: strongly prefer short 4-7 letter, 1-2 syllable names with clean "
            "sound and memorable story/vibe (like the liked examples). Penalize 3+ syllable "
            "or stiff/archaic/obscure jargon (e.g. technical adjectives, historical titles, "
            "obscure foreign words), random unrelated nouns, and lazy 1-letter riffs.",
            "Write ONE concrete plain-English line (max 110 chars) explaining the actual "
            "meaning/story difference. NEVER use generic filler ('crisp', 'two beats', "
            "'pairs cleanly with', 'easy to say').",
            "",
            f"Project brief: {brief_text}",
        ]
        if liked_anchors:
            lines.append(f"Liked examples (prefer this caliber/story): {', '.join(liked_anchors)}")
        if rejected_anchors:
            lines.append(
                f"Rejected examples (avoid this vibe/laziness): {', '.join(rejected_anchors)}"
            )
        lines.extend(["", "Pairs:"])
        for idx, ((a_name, a_desc), (b_name, b_desc)) in enumerate(batch, 1):
            lines.append(
                f"{idx}. A={a_name} ({a_desc or 'coined'})  VS  B={b_name} ({b_desc or 'coined'})"
            )
        lines.extend(
            [
                "",
                (
                    'Return ONLY valid JSON: {"picks": '
                    '[{"id": int, "winner": "A"|"B", "confidence": number, "reason": str}]}'
                ),
            ]
        )
        raw = judge_callable("\n".join(lines))
        cleaned = raw.strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", cleaned)
        if fence:
            cleaned = fence.group(1).strip()
        else:
            obj_match = re.search(r"\{[\s\S]*\}", cleaned)
            if obj_match:
                cleaned = obj_match.group(0)
        parsed = json.loads(cleaned)
        picks = parsed.get("picks") if isinstance(parsed, dict) else parsed
        by_id = {int(p.get("id", 0)): p for p in (picks or []) if isinstance(p, dict)}
        for idx, ((a_name, _), (b_name, _)) in enumerate(batch, 1):
            row = by_id.get(idx) or {}
            winner = str(row.get("winner") or "").strip().upper()
            if winner not in ("A", "B"):
                winner = ""
            out.append(
                {
                    "a": a_name,
                    "b": b_name,
                    "winner": winner,
                    "winner_name": a_name if winner == "A" else (b_name if winner == "B" else ""),
                    "confidence": float(row.get("confidence", 0.5)),
                    "reason": " ".join(str(row.get("reason") or "").split())[:140],
                }
            )
    return out


def validate_comparative_evaluator(
    unseen_liked: Sequence[tuple[str, str]],
    unseen_rejected: Sequence[tuple[str, str]],
    *,
    brief_text: str,
    train_liked_anchors: Sequence[str] = (),
    train_rejected_anchors: Sequence[str] = (),
    min_agreement: float = 0.80,
    judge_callable: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Measure pairwise agreement on UNSEEN liked-vs-rejected pairs; < min_agreement fails."""
    if not unseen_liked or not unseen_rejected or judge_callable is None:
        return {
            "passed": False,
            "agreement": 0.0,
            "correct": 0,
            "total": 0,
            "min_agreement": min_agreement,
        }
    import hashlib

    pairs: list[tuple[tuple[str, str], tuple[str, str]]] = []
    expected: list[str] = []
    # Pair every unseen rejected item against an unseen liked item with deterministic A/B order.
    for idx, rej in enumerate(unseen_rejected):
        pos = unseen_liked[idx % len(unseen_liked)]
        flip = int(hashlib.sha256(f"{pos[0]}:{rej[0]}".encode()).hexdigest()[:2], 16) % 2 == 1
        if flip:
            pairs.append((rej, pos))
            expected.append("B")
        else:
            pairs.append((pos, rej))
            expected.append("A")

    results = compare_meaning_pairs(
        pairs,
        brief_text=brief_text,
        liked_anchors=train_liked_anchors,
        rejected_anchors=train_rejected_anchors,
        judge_callable=judge_callable,
    )
    correct = sum(1 for res, exp in zip(results, expected, strict=False) if res["winner"] == exp)
    total = len(expected)
    agreement = round(correct / total, 4) if total else 0.0
    return {
        "passed": agreement >= min_agreement,
        "agreement": agreement,
        "agreement_pct": round(agreement * 100.0, 1),
        "correct": correct,
        "total": total,
        "min_agreement": min_agreement,
        "details": results,
    }


def judge_meaning_comparative(
    scored: Sequence[MeaningFitScore],
    *,
    brief_text: str,
    liked_anchors: Sequence[str] = (),
    rejected_anchors: Sequence[str] = (),
    min_judge_score: float = 65.0,
    batch_size: int = 25,
    judge_callable: Callable[[str], str] | None = None,
) -> list[MeaningFitScore]:
    """Compare candidates against rejected anchors, then rank survivors in comparative batches."""
    if not scored:
        return []
    if judge_callable is None:
        return list(scored)
    rej_bar = list(rejected_anchors[:6]) or ["pharma", "gantro", "resale", "suburb"]

    # Round 1: every candidate must decisively beat a rejected anchor.
    rej_pairs = [
        (
            (item.name, item.meaning or "coined"),
            (rej_bar[i % len(rej_bar)], wordnet_meaning_text(rej_bar[i % len(rej_bar)])[:120]),
        )
        for i, item in enumerate(scored)
    ]
    rej_res = compare_meaning_pairs(
        rej_pairs,
        brief_text=brief_text,
        liked_anchors=liked_anchors,
        rejected_anchors=rejected_anchors,
        batch_size=batch_size,
        judge_callable=judge_callable,
    )

    survivors_idx = [
        i for i, r in enumerate(rej_res) if r["winner"] == "A" and r["confidence"] >= 0.70
    ]

    # Round 2: compare Round-1 survivors against each other in batches and write ONE standalone
    # plain-English line explaining each passing word's real meaning/story for this project.
    round2_by_name: dict[str, dict[str, Any]] = {}
    for start in range(0, len(survivors_idx), max(1, batch_size)):
        sub_idxs = survivors_idx[start : start + max(1, batch_size)]
        lines = [
            "You are a strict comparative product-naming evaluator.",
            "Compare these candidates AGAINST EACH OTHER against the liked and rejected anchors.",
            "Keep ONLY names a founder who liked those examples could plausibly shortlist.",
            "Reject obscure foreign words without an accessible story, awkward or uncertain "
            "pronunciation, past-tense -ed forms, spare-part hardware compounds, equipment "
            "acronyms, glitch/error/death connotations, unrelated everyday nouns, or stretched "
            "single-feature analogies that do not fit the whole platform.",
            "For each candidate, give a comparative score 0-100, pass (true ONLY if >= 72 and "
            "genuinely shortlist-worthy), and ONE standalone plain-English line (max 110 chars) "
            "explaining THIS word's actual meaning/story for the project. Do NOT mention other "
            "anchor names in `reason`, and NEVER use filler ('crisp', 'two beats', "
            "'pairs cleanly with', 'easy to say').",
            "",
            f"Project brief: {brief_text}",
        ]
        if liked_anchors:
            lines.append(f"Liked examples (caliber bar): {', '.join(liked_anchors)}")
        if rejected_anchors:
            lines.append(f"Rejected examples (avoid): {', '.join(rejected_anchors)}")
        lines.extend(["", "Candidates to compare and rank:"])
        for idx in sub_idxs:
            it = scored[idx]
            lines.append(f"- {it.name}: {it.meaning or 'coined'}")
        lines.extend(
            [
                "",
                (
                    'Return ONLY valid JSON: {"scores": '
                    '[{"name": str, "score": number, "pass": bool, "reason": str}]}'
                ),
            ]
        )
        raw = judge_callable("\n".join(lines))
        cleaned = raw.strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]+?)\s*```", cleaned)
        if fence:
            cleaned = fence.group(1).strip()
        else:
            obj_match = re.search(r"\{[\s\S]*\}", cleaned)
            if obj_match:
                cleaned = obj_match.group(0)
        parsed = json.loads(cleaned)
        rows = parsed.get("scores") if isinstance(parsed, dict) else parsed
        for r in rows or []:
            if isinstance(r, dict) and r.get("name"):
                round2_by_name[str(r["name"]).strip().lower()] = r

    out: list[MeaningFitScore] = []
    for i, item in enumerate(scored):
        r_rej = rej_res[i] if i < len(rej_res) else {}
        beat_rej = r_rej.get("winner") == "A"
        rej_conf = float(r_rej.get("confidence", 0.0))
        if not beat_rej or rej_conf < 0.70:
            j_score = round(max(5.0, min(40.0, (1.0 - rej_conf) * 45.0)), 2)
            out.append(
                MeaningFitScore(
                    name=item.name,
                    embedding_score=item.embedding_score,
                    judge_score=j_score,
                    combined_score=round(0.25 * item.embedding_score + 0.75 * j_score, 2),
                    passed=False,
                    meaning=item.meaning,
                    rationale=str(r_rej.get("reason") or "Lost comparative check vs rejected bar."),
                )
            )
            continue

        verdict = round2_by_name.get(item.name) or {}
        j_score = round(float(verdict.get("score", 0.0)), 2)
        reason = " ".join(str(verdict.get("reason") or "").split())[:140]
        non_boilerplate = bool(reason) and not _is_boilerplate_reason(reason)
        passed = (
            bool(verdict.get("pass", j_score >= min_judge_score))
            and (j_score >= min_judge_score)
            and non_boilerplate
        )
        combined = round(0.25 * item.embedding_score + 0.75 * j_score, 2)
        out.append(
            MeaningFitScore(
                name=item.name,
                embedding_score=item.embedding_score,
                judge_score=j_score,
                combined_score=combined,
                passed=passed,
                meaning=item.meaning,
                rationale=reason or "rejected_boilerplate_or_empty_reason",
            )
        )
    return out


def codex_batch_judge_callable(
    *,
    cx_bin: str | None = None,
    effort: str = "low",
    timeout: int = 180,
) -> Callable[[str], str]:
    """Return a batch judge callable backed by local Codex CLI (subscription, zero API cost)."""
    import os
    import shutil
    import tempfile
    from pathlib import Path

    resolved = cx_bin or shutil.which("cx")
    if not resolved:
        fallback = Path.home() / ".claude" / "bin" / "cx"
        if fallback.is_file():
            resolved = str(fallback)
    if not resolved:
        resolved = shutil.which("codex") or "codex"

    def _call(prompt: str) -> str:
        env = dict(os.environ)
        env["CX_FIDELITY_TIER0_REASON"] = (
            "automated batch meaning-fit scoring for naming candidates"
        )
        if Path(resolved).name == "cx":
            with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False, encoding="utf-8"
            ) as pf:
                pf.write(prompt)
                prompt_path = pf.name
            with tempfile.NamedTemporaryFile(
                "r", suffix=".txt", delete=False, encoding="utf-8"
            ) as of:
                out_path = of.name
            try:
                res = subprocess.run(
                    [
                        resolved,
                        "ask",
                        "--effort",
                        effort,
                        "--prompt-file",
                        prompt_path,
                        "-o",
                        out_path,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    env=env,
                    check=False,
                )
                if res.returncode != 0:
                    raise RuntimeError(
                        f"codex batch judge failed (exit {res.returncode}): {res.stderr[:240]}"
                    )
                text = Path(out_path).read_text(encoding="utf-8").strip()
                return text or res.stdout
            finally:
                Path(prompt_path).unlink(missing_ok=True)
                Path(out_path).unlink(missing_ok=True)
        res = subprocess.run(
            [resolved, "exec", prompt],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"codex batch judge failed (exit {res.returncode}): {res.stderr[:240]}"
            )
        return res.stdout

    return _call
