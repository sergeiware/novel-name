"""Add candidate rankings and dictation checks.

Revision ID: 0002_ranking_and_dictation
Revises: 0001_initial_schema
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_ranking_and_dictation"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def _candidate_id() -> sa.Column:
    return sa.Column(
        "candidate_id",
        sa.Text(),
        sa.ForeignKey("candidates.id", ondelete="CASCADE"),
        primary_key=True,
    )


def upgrade() -> None:
    # The CLI creates missing tables on start, so they may already exist.
    op.create_table(
        "candidate_rankings",
        _candidate_id(),
        sa.Column("rank_score", sa.Float(), nullable=False),
        sa.Column("relevance", sa.Float(), nullable=True),
        sa.Column("length_fit", sa.Float(), nullable=False),
        if_not_exists=True,
    )
    op.create_table(
        "dictation_checks",
        _candidate_id(),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("heard", sa.Integer(), nullable=False),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("pass_share", sa.Float(), nullable=False),
        sa.Column("engine", sa.Text(), nullable=False),
        sa.Column("misheard_json", sa.JSON(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("dictation_checks")
    op.drop_table("candidate_rankings")
