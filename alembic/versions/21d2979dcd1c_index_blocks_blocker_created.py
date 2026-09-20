"""index blocks blocker created

Revision ID: 21d2979dcd1c
Revises: c7d4e2a91f30
Create Date: 2026-09-20 17:22:52.158654

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "21d2979dcd1c"
down_revision: str | None = "c7d4e2a91f30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_blocks_blocker_created",
        "blocks",
        ["blocker_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_blocks_blocker_created", table_name="blocks")
