"""Track released reservations and submission time.

Revision ID: 2d5e3b7c9a01
Revises: 1c4e2a6b8f90
"""
import sqlalchemy as sa
from alembic import op

revision = "2d5e3b7c9a01"
down_revision = "1c4e2a6b8f90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oracle_calls", sa.Column("quota_released", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("oracle_calls", sa.Column("quota_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE oracle_calls SET quota_at = created_at WHERE status != 'pending'")


def downgrade() -> None:
    with op.batch_alter_table("oracle_calls") as batch:
        batch.drop_column("quota_at")
        batch.drop_column("quota_released")
