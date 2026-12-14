"""Add cosmetic specializations and the permanent upstart role.

Revision ID: 8c4d2f1a6b90
Revises: 6b3c2f9a1d05
"""
from alembic import op
import sqlalchemy as sa

revision = "8c4d2f1a6b90"
down_revision = "6b3c2f9a1d05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("participants") as batch:
        batch.add_column(sa.Column("display_role", sa.String(120), nullable=True))
        batch.drop_constraint("ck_participants_role", type_="check")
        batch.create_check_constraint(
            "ck_participants_role",
            "role IN ('human','meta','coder','architect','reviewer','tester','critic','upstart','external')",
        )
    op.create_index(
        "uq_upstart_per_room", "participants", ["task_id"], unique=True,
        sqlite_where=sa.text("role = 'upstart'"),
        postgresql_where=sa.text("role = 'upstart'"),
    )


def downgrade() -> None:
    # Downgrading cannot preserve upstart or custom roles; refuse rather than discard data.
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM participants WHERE role IN ('upstart', 'external') LIMIT 1")).first():
        raise RuntimeError("Cannot downgrade while upstart or custom-role participants exist")
    op.drop_index("uq_upstart_per_room", table_name="participants")
    with op.batch_alter_table("participants") as batch:
        batch.drop_constraint("ck_participants_role", type_="check")
        batch.create_check_constraint(
            "ck_participants_role",
            "role IN ('human','meta','coder','architect','reviewer','tester','critic')",
        )
        batch.drop_column("display_role")
