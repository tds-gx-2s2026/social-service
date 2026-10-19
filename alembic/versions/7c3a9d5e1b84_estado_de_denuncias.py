"""estado de denuncias

Revision ID: 7c3a9d5e1b84
Revises: e4b1c2d3f5a6
Create Date: 2026-10-18 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7c3a9d5e1b84"
down_revision: str | None = "e4b1c2d3f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

report_status = sa.Enum("PENDING", "DISMISSED", "RESOLVED", name="reportstatus")


def upgrade() -> None:
    report_status.create(op.get_bind(), checkfirst=True)
    # Las filas existentes quedan PENDING por el server_default: hoy ninguna esta cerrada.
    op.add_column(
        "reports",
        sa.Column("status", report_status, nullable=False, server_default="PENDING"),
    )
    op.add_column("reports", sa.Column("resolved_by", sa.UUID(), nullable=True))
    op.create_check_constraint(
        "ck_report_status_resolved",
        "reports",
        "(status = 'PENDING') = (resolved_at IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_report_status_resolved", "reports", type_="check")
    op.drop_column("reports", "resolved_by")
    op.drop_column("reports", "status")
    report_status.drop(op.get_bind(), checkfirst=True)
