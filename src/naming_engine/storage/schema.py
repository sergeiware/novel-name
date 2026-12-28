"""SQLAlchemy 2.0 Core schema shared across SQLite and Postgres."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()

projects = Table(
    "projects",
    metadata,
    Column("id", Text, primary_key=True),
    Column("slug", Text, nullable=False, unique=True),
    Column("domain_profile", Text, nullable=False),
    Column("brief_json", JSON, nullable=False),
    Column("status", Text, nullable=False, default="active"),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

generation_runs = Table(
    "generation_runs",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
    Column("generators_json", JSON, nullable=False),
    Column("config_json", JSON, nullable=False),
    Column("raw_count", Float, nullable=False, default=0),
    Column("filtered_count", Float, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

candidates = Table(
    "candidates",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
    Column("run_id", Text, ForeignKey("generation_runs.id", ondelete="SET NULL"), nullable=True),
    Column("name", Text, nullable=False),
    Column("normalized_name", Text, nullable=False),
    Column("generator_name", Text, nullable=False),
    Column("generation_meta", JSON, nullable=False),
    Column("stage_status", Text, nullable=False, default="generated"),
    Column("phonetic_score", Float, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("project_id", "normalized_name", name="uq_candidates_project_norm"),
)

candidate_rankings = Table(
    "candidate_rankings",
    metadata,
    Column("candidate_id", Text, ForeignKey("candidates.id", ondelete="CASCADE"), primary_key=True),
    Column("rank_score", Float, nullable=False),
    Column("relevance", Float, nullable=True),
    Column("length_fit", Float, nullable=False),
)

dictation_checks = Table(
    "dictation_checks",
    metadata,
    Column("candidate_id", Text, ForeignKey("candidates.id", ondelete="CASCADE"), primary_key=True),
    Column("status", Text, nullable=False),
    Column("heard", Integer, nullable=False),
    Column("total", Integer, nullable=False),
    Column("pass_share", Float, nullable=False),
    Column("engine", Text, nullable=False),
    Column("misheard_json", JSON, nullable=False),
    Column("checked_at", DateTime(timezone=True), nullable=False),
)

collision_cache = Table(
    "collision_cache",
    metadata,
    Column("normalized_name", Text, primary_key=True),
    Column("surface", Text, primary_key=True),
    Column("status", Text, nullable=False),
    Column("evidence_json", JSON, nullable=False),
    Column("checked_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

agent_evaluations = Table(
    "agent_evaluations",
    metadata,
    Column("id", Text, primary_key=True),
    Column("candidate_id", Text, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
    Column("model_id", Text, nullable=False),
    Column("composite_score", Float, nullable=False),
    Column("rubric_scores", JSON, nullable=False),
    Column("rationale", Text, nullable=False),
    Column("evaluated_at", DateTime(timezone=True), nullable=False),
)

human_reviews = Table(
    "human_reviews",
    metadata,
    Column("id", Text, primary_key=True),
    Column("candidate_id", Text, ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False),
    Column("verdict", Text, nullable=False),
    Column("reason_tags", JSON, nullable=False),
    Column("feedback_note", Text, nullable=False, default=""),
    Column("batch_id", Text, nullable=True),
    Column("reviewed_at", DateTime(timezone=True), nullable=False),
)

taste_rules = Table(
    "taste_rules",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
    Column("scope", Text, nullable=False, default="global"),
    Column("polarity", Text, nullable=False),
    Column("rule_type", Text, nullable=False),
    Column("pattern_or_text", Text, nullable=False),
)


feedback_history = Table(
    "feedback_history",
    metadata,
    Column("id", Text, primary_key=True),
    Column("project_id", Text, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
    Column("session_id", Text, nullable=True),
    Column("client", Text, nullable=True),
    Column("source_ref", Text, nullable=True),
    Column("target_scope", Text, nullable=False, default="global"),
    Column("verbatim_text", Text, nullable=False),
    Column("extracted_rules_json", JSON, nullable=False),
    Column("recorded_at", DateTime(timezone=True), nullable=False),
)

lexical_corpus = Table(
    "lexical_corpus",
    metadata,
    Column("word", Text, primary_key=True),
    Column("source", Text, primary_key=True),
    Column("language", Text, primary_key=True),
    Column("meaning", Text, nullable=False, default=""),
    Column("sound_spelling", Text, nullable=False, default=""),
    Column("license", Text, nullable=False, default=""),
    Column("field", Text, nullable=False, default="general"),
    Column("pos", Text, nullable=False, default=""),
    Column("roots_json", JSON, nullable=False, default=dict),
    Column("synced_at", DateTime(timezone=True), nullable=False),
)

corpus_sources = Table(
    "corpus_sources",
    metadata,
    Column("source", Text, primary_key=True),
    Column("language", Text, nullable=False, default=""),
    Column("url", Text, nullable=False, default=""),
    Column("license", Text, nullable=False, default=""),
    Column("dump_path", Text, nullable=False, default=""),
    Column("dump_bytes", Integer, nullable=False, default=0),
    Column("raw_count", Integer, nullable=False, default=0),
    Column("kept_count", Integer, nullable=False, default=0),
    Column("synced_at", DateTime(timezone=True), nullable=False),
)

stage_checkpoints = Table(
    "stage_checkpoints",
    metadata,
    Column("candidate_name", Text, primary_key=True),
    Column("project_id", Text, primary_key=True, default=""),
    Column("stage_name", Text, primary_key=True),
    Column("stage_version", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("payload_json", JSON, nullable=False),
    Column("computed_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("invalidated_at", DateTime(timezone=True), nullable=True),
    Column("invalidation_reason", Text, nullable=False, default=""),
)

Index("ix_candidates_project_status", candidates.c.project_id, candidates.c.stage_status)
Index("ix_collision_cache_expires", collision_cache.c.expires_at)
Index("ix_human_reviews_candidate", human_reviews.c.candidate_id)
Index("ix_taste_rules_scope", taste_rules.c.scope, taste_rules.c.project_id)

Index("ix_feedback_history_project", feedback_history.c.project_id, feedback_history.c.recorded_at)
Index("ix_lexical_corpus_word", lexical_corpus.c.word)
Index("ix_lexical_corpus_lang_field", lexical_corpus.c.language, lexical_corpus.c.field)
Index("ix_lexical_corpus_source", lexical_corpus.c.source)
Index(
    "ix_stage_checkpoints_project_stage_status",
    stage_checkpoints.c.project_id,
    stage_checkpoints.c.stage_name,
    stage_checkpoints.c.status,
)
Index(
    "ix_stage_checkpoints_stage_version",
    stage_checkpoints.c.stage_name,
    stage_checkpoints.c.stage_version,
)
Index(
    "ix_stage_checkpoints_candidate_stage",
    stage_checkpoints.c.candidate_name,
    stage_checkpoints.c.stage_name,
)
