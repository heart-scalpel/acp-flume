from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from sluice.persistence.base import Base


class RunRow(Base):
    __tablename__ = "runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        nullable=False,
    )
    request_id: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_route: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    on_disconnect: Mapped[str] = mapped_column(String(20), nullable=False, default="continue")
    platform_input_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    business_input_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    output_json: Mapped[Any | None] = mapped_column(JSON)
    trace_id: Mapped[str | None] = mapped_column(String(128))
    message_id: Mapped[str | None] = mapped_column(String(200), index=True)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    owner_worker_id: Mapped[str | None] = mapped_column(String(128))
    lease_epoch: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stream_state: Mapped[str] = mapped_column(String(24), default="uninitialized", server_default="uninitialized")
    stream_gap_detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "(finalized_at IS NULL AND stream_state IN ('uninitialized', 'open')) OR "
            "(finalized_at IS NOT NULL AND stream_state IN ('ended', 'closed_with_gap') "
            "AND status IN ('success', 'error', 'timeout', 'interrupted'))",
            name="stream_finalization",
        ),
        CheckConstraint("lease_epoch >= 0", name="lease_epoch_nonnegative"),
        CheckConstraint(
            "finalized_at IS NOT NULL OR (owner_worker_id IS NOT NULL AND lease_epoch >= 1 "
            "AND lease_expires_at IS NOT NULL)", name="unfinalized_ownership",
        ).ddl_if(dialect="postgresql"),
        Index("ix_runs_lease_expires_at", "lease_expires_at"),
        Index("ix_runs_session_status", "session_id", "status"),
        Index(
            "uq_runs_session_unfinalized", "session_id", unique=True,
            postgresql_where=text("finalized_at IS NULL"),
        ).ddl_if(dialect="postgresql"),
    )
