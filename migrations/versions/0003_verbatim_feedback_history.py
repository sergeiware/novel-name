"""Add verbatim feedback history table.

Revision ID: 0003_verbatim_feedback_history
Revises: 0002_ranking_and_dictation
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_verbatim_feedback_history"
down_revision = "0002_ranking_and_dictation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feedback_history",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("client", sa.Text(), nullable=True),
        sa.Column("source_ref", sa.Text(), nullable=True),
        sa.Column("target_scope", sa.Text(), nullable=False, server_default="global"),
        sa.Column("verbatim_text", sa.Text(), nullable=False),
        sa.Column("extracted_rules_json", sa.JSON(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        if_not_exists=True,
    )
    op.create_index(
        "ix_feedback_history_project",
        "feedback_history",
        ["project_id", "recorded_at"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index("ix_feedback_history_project", table_name="feedback_history")
    op.drop_table("feedback_history")
