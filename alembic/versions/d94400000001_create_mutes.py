"""Private unilateral mutes (#44)."""

import sqlalchemy as sa

from alembic import op

revision = "d94400000001"
down_revision = "b8e2f4a6c1d3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mutes",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("muter_id", sa.UUID(), nullable=False),
        sa.Column("muted_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("muter_id", "muted_id", name="uq_mute_pair"),
        sa.CheckConstraint("muter_id <> muted_id", name="ck_no_self_mute"),
    )
    op.create_index(
        "ix_mutes_owner_created",
        "mutes",
        ["muter_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )


def downgrade():
    op.drop_table("mutes")
