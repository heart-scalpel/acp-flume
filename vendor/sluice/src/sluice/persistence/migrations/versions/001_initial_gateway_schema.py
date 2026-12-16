"""Create the complete initial Gateway persistence schema.

Revision ID: 001
Revises:
Create Date: 2026-09-29

This project starts from an empty database. The single migration contains the
current Gateway schema so no historical migrations or application data are
required.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sessions",
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("session_id", name=op.f("pk_sessions")),
    )
    op.create_table(
        "runs",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("agent_route", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("on_disconnect", sa.String(length=20), nullable=False),
        sa.Column("platform_input_json", sa.JSON(), nullable=False),
        sa.Column("business_input_json", sa.JSON(), nullable=False),
        sa.Column("output_json", sa.JSON(), nullable=True),
        sa.Column("trace_id", sa.String(length=128), nullable=True),
        sa.Column("message_id", sa.String(length=200), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("owner_worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_epoch", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stream_state", sa.String(length=24), nullable=False, server_default="uninitialized"),
        sa.Column("stream_gap_detected_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.session_id"],
            name=op.f("fk_runs_session_id_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_runs")),
        sa.CheckConstraint(
            "(finalized_at IS NULL AND stream_state IN ('uninitialized', 'open')) OR "
            "(finalized_at IS NOT NULL AND stream_state IN ('ended', 'closed_with_gap') "
            "AND status IN ('success', 'error', 'timeout', 'interrupted'))",
            name=op.f("ck_runs_stream_finalization"),
        ),
        sa.CheckConstraint("lease_epoch >= 0", name=op.f("ck_runs_lease_epoch_nonnegative")),
    )
    op.create_check_constraint(
        op.f("ck_runs_unfinalized_ownership"),
        "runs",
        "finalized_at IS NOT NULL OR (owner_worker_id IS NOT NULL AND lease_epoch >= 1 "
        "AND lease_expires_at IS NOT NULL)",
    )
    op.create_index("ix_runs_message_id", "runs", ["message_id"], unique=False)
    op.create_index("ix_runs_lease_expires_at", "runs", ["lease_expires_at"], unique=False)
    op.create_index("ix_runs_session_status", "runs", ["session_id", "status"], unique=False)
    op.create_index(
        "uq_runs_session_unfinalized",
        "runs",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("finalized_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_runs_unfinalized_ownership"), "runs", type_="check")
    op.drop_index("uq_runs_session_unfinalized", table_name="runs")
    op.drop_index("ix_runs_session_status", table_name="runs")
    op.drop_index("ix_runs_lease_expires_at", table_name="runs")
    op.drop_index("ix_runs_message_id", table_name="runs")
    op.drop_table("runs")
    op.drop_table("sessions")
