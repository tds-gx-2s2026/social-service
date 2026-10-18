"""crear tabla reports

Revision ID: e4b1c2d3f5a6
Revises: 21d2979dcd1c
Create Date: 2026-10-16 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e4b1c2d3f5a6"
down_revision: str | None = "21d2979dcd1c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

report_reason = sa.Enum(
    "SPAM",
    "HARASSMENT",
    "INAPPROPRIATE_CONTENT",
    "IMPERSONATION",
    name="reportreason",
)


def upgrade() -> None:
    op.create_table(
        "reports",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("reporter_id", sa.UUID(), nullable=False),
        sa.Column("reported_id", sa.UUID(), nullable=False),
        sa.Column("reason", report_reason, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("reporter_id <> reported_id", name="ck_no_self_report"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reports_pair_created", "reports", ["reporter_id", "reported_id", "created_at"]
    )
    op.create_index(
        "ix_reports_pending_reported",
        "reports",
        ["reported_id", "reporter_id"],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )
    op.create_index(
        "ix_reports_pending_created",
        "reports",
        [sa.text("created_at DESC"), sa.text("id DESC")],
        postgresql_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_reports_pending_created", table_name="reports")
    op.drop_index("ix_reports_pending_reported", table_name="reports")
    op.drop_index("ix_reports_pair_created", table_name="reports")
    op.drop_table("reports")
    report_reason.drop(op.get_bind(), checkfirst=True)
