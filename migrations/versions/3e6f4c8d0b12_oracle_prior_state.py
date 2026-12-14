"""Remember the room state before Stop & Ask.

Revision ID: 3e6f4c8d0b12
Revises: 4e8a7b2c1d30
"""
import sqlalchemy as sa
from alembic import op

revision = "3e6f4c8d0b12"
down_revision = "4e8a7b2c1d30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oracle_calls", sa.Column("prior_room_state", sa.String(24), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("oracle_calls") as batch:
        batch.drop_column("prior_room_state")
