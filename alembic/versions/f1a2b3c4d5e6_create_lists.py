"""Custom lists and their members (#42)."""

import sqlalchemy as sa

from alembic import op

revision = "f1a2b3c4d5e6"
down_revision = "d94400000001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "lists",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(25), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_lists_owner_created", "lists", ["owner_id", sa.text("created_at DESC")])
    op.create_index(
        "uq_lists_owner_name",
        "lists",
        ["owner_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "list_members",
        sa.Column(
            "list_id",
            sa.UUID(),
            sa.ForeignKey("lists.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("member_id", sa.UUID(), primary_key=True),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_list_members_member_id", "list_members", ["member_id"])


def downgrade():
    op.drop_table("list_members")
    op.drop_table("lists")
