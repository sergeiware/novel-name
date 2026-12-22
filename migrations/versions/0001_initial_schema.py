"""Initial naming-engine schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("slug", sa.Text(), nullable=False, unique=True),
        sa.Column("domain_profile", sa.Text(), nullable=False),
        sa.Column("brief_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "generation_runs",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("generators_json", sa.JSON(), nullable=False),
        sa.Column("config_json", sa.JSON(), nullable=False),
        sa.Column("raw_count", sa.Float(), nullable=False, server_default="0"),
        sa.Column("filtered_count", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "candidates",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            sa.Text(),
            sa.ForeignKey("generation_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False),
        sa.Column("generator_name", sa.Text(), nullable=False),
        sa.Column("generation_meta", sa.JSON(), nullable=False),
        sa.Column("stage_status", sa.Text(), nullable=False, server_default="generated"),
        sa.Column("phonetic_score", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "normalized_name", name="uq_candidates_project_norm"),
    )
    op.create_table(
        "collision_cache",
        sa.Column("normalized_name", sa.Text(), primary_key=True),
        sa.Column("surface", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "agent_evaluations",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "candidate_id",
            sa.Text(),
            sa.ForeignKey("candidates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("composite_score", sa.Float(), nullable=False),
        sa.Column("rubric_scores", sa.JSON(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "human_reviews",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "candidate_id",
            sa.Text(),
            sa.ForeignKey("candidates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("reason_tags", sa.JSON(), nullable=False),
        sa.Column("feedback_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("batch_id", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "taste_rules",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("scope", sa.Text(), nullable=False, server_default="global"),
        sa.Column("polarity", sa.Text(), nullable=False),
        sa.Column("rule_type", sa.Text(), nullable=False),
        sa.Column("pattern_or_text", sa.Text(), nullable=False),
    )
    op.create_index("ix_candidates_project_status", "candidates", ["project_id", "stage_status"])
    op.create_index("ix_collision_cache_expires", "collision_cache", ["expires_at"])
    op.create_index("ix_human_reviews_candidate", "human_reviews", ["candidate_id"])
    op.create_index("ix_taste_rules_scope", "taste_rules", ["scope", "project_id"])


def downgrade() -> None:
    op.drop_index("ix_taste_rules_scope", table_name="taste_rules")
    op.drop_index("ix_human_reviews_candidate", table_name="human_reviews")
    op.drop_index("ix_collision_cache_expires", table_name="collision_cache")
    op.drop_index("ix_candidates_project_status", table_name="candidates")
    op.drop_table("taste_rules")
    op.drop_table("human_reviews")
    op.drop_table("agent_evaluations")
    op.drop_table("collision_cache")
    op.drop_table("candidates")
    op.drop_table("generation_runs")
    op.drop_table("projects")
