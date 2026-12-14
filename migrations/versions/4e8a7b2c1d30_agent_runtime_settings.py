"""Persist built-in agent runtime preferences.

Revision ID: 4e8a7b2c1d30
Revises: 2d5e3b7c9a01
"""
import sqlalchemy as sa
from alembic import op

revision = "4e8a7b2c1d30"
down_revision = "2d5e3b7c9a01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_configs", sa.Column("runtime_paused", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("agent_configs", sa.Column("runtime_interval_seconds", sa.Float(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_configs") as batch:
        batch.drop_column("runtime_interval_seconds")
        batch.drop_column("runtime_paused")
