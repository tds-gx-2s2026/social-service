"""derive follow counts from accepted relationships

Revision ID: c7d4e2a91f30
Revises: a271f69f620f
Create Date: 2026-09-17 10:15:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c7d4e2a91f30"
down_revision: str | None = "a271f69f620f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Follow ACCEPTED pasa a ser la única fuente de verdad. La proyección podía
    # divergir y ya no contiene información que no pueda derivarse.
    op.drop_table("user_stats")
    op.create_index(
        "ix_follows_accepted_follower_id",
        "follows",
        ["follower_id"],
        unique=False,
        postgresql_where=sa.text("status = 'ACCEPTED'"),
    )
    op.create_index(
        "ix_follows_accepted_followee_id",
        "follows",
        ["followee_id"],
        unique=False,
        postgresql_where=sa.text("status = 'ACCEPTED'"),
    )


def downgrade() -> None:
    op.drop_index("ix_follows_accepted_followee_id", table_name="follows")
    op.drop_index("ix_follows_accepted_follower_id", table_name="follows")
    op.create_table(
        "user_stats",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("followers_count", sa.Integer(), nullable=False),
        sa.Column("following_count", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.execute(
        """
        INSERT INTO user_stats (user_id, followers_count, following_count, updated_at)
        SELECT users.user_id,
               COUNT(DISTINCT followers.id) FILTER (WHERE followers.status = 'ACCEPTED'),
               COUNT(DISTINCT following.id) FILTER (WHERE following.status = 'ACCEPTED'),
               CURRENT_TIMESTAMP
        FROM (
            SELECT follower_id AS user_id FROM follows
            UNION
            SELECT followee_id AS user_id FROM follows
        ) users
        LEFT JOIN follows followers ON followers.followee_id = users.user_id
        LEFT JOIN follows following ON following.follower_id = users.user_id
        GROUP BY users.user_id
        """
    )
