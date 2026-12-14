"""Index oracle reservations for rolling per-room quota.

Revision ID: 1c4e2a6b8f90
Revises: c928d6a4821f
"""
from alembic import op

revision = "1c4e2a6b8f90"
down_revision = "c928d6a4821f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_oracle_calls_task_created_at", "oracle_calls", ["task_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_oracle_calls_task_created_at", table_name="oracle_calls")
