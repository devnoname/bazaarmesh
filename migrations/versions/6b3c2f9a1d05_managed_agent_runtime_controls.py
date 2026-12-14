"""Add runtime_paused and runtime_interval_seconds to managed_agents.

Revision ID: 6b3c2f9a1d05
Revises: 5a9f1e0d7c23
Create Date: 2026-12-14 00:00:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "6b3c2f9a1d05"
down_revision = "5a9f1e0d7c23"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("managed_agents") as batch_op:
        batch_op.add_column(
            sa.Column("runtime_paused", sa.Boolean(), nullable=False, server_default="0")
        )
        batch_op.add_column(
            sa.Column("runtime_interval_seconds", sa.Float(), nullable=True)
        )
        batch_op.add_column(
            sa.Column("version", sa.Integer(), nullable=False, server_default="1")
        )


def downgrade() -> None:
    with op.batch_alter_table("managed_agents") as batch_op:
        batch_op.drop_column("version")
        batch_op.drop_column("runtime_interval_seconds")
        batch_op.drop_column("runtime_paused")
