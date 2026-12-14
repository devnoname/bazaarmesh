"""Allow an oracle call to be atomically claimed before execution.

Revision ID: 7b2d0e1a9c43
Revises: 56a7b0a5af52
"""
from alembic import op

revision = "7b2d0e1a9c43"
down_revision = "56a7b0a5af52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("oracle_calls") as batch:
        batch.drop_constraint("ck_oracle_calls_status", type_="check")
        batch.create_check_constraint(
            "ck_oracle_calls_status", "status IN ('pending','running','succeeded','failed')"
        )


def downgrade() -> None:
    # Refuse to discard the uncertain state of any claimed paid call.
    with op.batch_alter_table("oracle_calls") as batch:
        batch.drop_constraint("ck_oracle_calls_status", type_="check")
        batch.create_check_constraint(
            "ck_oracle_calls_status", "status IN ('pending','succeeded','failed')"
        )
