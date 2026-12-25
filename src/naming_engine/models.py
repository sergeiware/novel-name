"""Core domain models for the programmatic naming engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

REVIEW_VERDICTS = ("liked", "shortlisted", "locked", "rejected", "batch_skipped")
COLLISION_STATUSES = (
    "available",
    "taken",
    "squatted_or_inactive",
    "soft_collision",
    "error",
)


@dataclass(frozen=True)
class CandidateSeed:
    name: str
    generator_name: str
    generation_meta: dict[str, Any] = field(default_factory=dict)

    @property
    def normalized_name(self) -> str:
        return self.name.strip().lower()


@dataclass(frozen=True)
class Ranking:
    score: float
    relevance: float | None
    length_fit: float


@dataclass(frozen=True)
class CollisionResult:
    normalized_name: str
    surface: str
    status: str
    evidence: dict[str, Any] = field(default_factory=dict)
    from_cache: bool = False
    checked_at: datetime | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class TasteRule:
    id: str
    project_id: str | None
    scope: str
    polarity: str
    rule_type: str
    pattern_or_text: str


@dataclass(frozen=True)
class ReviewRecord:
    candidate_id: str
    name: str
    verdict: str
    reason_tags: list[str] = field(default_factory=list)
    feedback_note: str = ""
    batch_id: str | None = None
    reviewed_at: datetime | None = None
