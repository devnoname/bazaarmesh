"""Persist participant work items.

Revision ID: c928d6a4821f
Revises: 7b2d0e1a9c43
"""
from alembic import op
import sqlalchemy as sa

revision = "c928d6a4821f"
down_revision = "7b2d0e1a9c43"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.String(32), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("title", sa.String(240), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False),
        sa.Column("participant_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("desired_capabilities", sa.Text(), nullable=False),
        sa.Column("related_entity_type", sa.String(64), nullable=True),
        sa.Column("related_entity_id", sa.String(64), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('todo','work','vacancy')", name="ck_work_items_kind"),
        sa.CheckConstraint("status IN ('open','completed','withdrawn')", name="ck_work_items_status"),
    )
    op.create_index("ix_work_items_task_id", "work_items", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_work_items_task_id", table_name="work_items")
    op.drop_table("work_items")
