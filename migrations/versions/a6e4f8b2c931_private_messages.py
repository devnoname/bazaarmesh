"""Persist owner-to-participant private messages.

Revision ID: a6e4f8b2c931
Revises: 9d5e3a2b7c01
"""
from alembic import op
import sqlalchemy as sa

revision = "a6e4f8b2c931"
down_revision = "9d5e3a2b7c01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "private_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.String(32), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("participant_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False),
        sa.Column("sender_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_private_messages_task_id", "private_messages", ["task_id"])
    op.create_index("ix_private_messages_conversation", "private_messages", ["task_id", "participant_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_private_messages_conversation", table_name="private_messages")
    op.drop_index("ix_private_messages_task_id", table_name="private_messages")
    op.drop_table("private_messages")
