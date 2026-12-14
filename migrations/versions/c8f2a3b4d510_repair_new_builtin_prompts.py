"""Repair untouched backfilled personalities and enforce built-in uniqueness.

Revision ID: c8f2a3b4d510
Revises: b7e1f4a2c903
"""
from alembic import op
import sqlalchemy as sa

from bazaar_mesh.config import get_settings
from bazaar_mesh.services import _read_prompt

revision = "c8f2a3b4d510"
down_revision = "b7e1f4a2c903"
branch_labels = None
depends_on = None


def upgrade():
    configs = sa.table("agent_configs", sa.column("role"), sa.column("prompt"), sa.column("version"))
    for role in ("renegade", "grey_cardinal"):
        # Only untouched placeholders are identifiable; preserve edited prompts.
        op.execute(configs.update().where(
            configs.c.role == op.inline_literal(role),
            configs.c.prompt == op.inline_literal(""),
            configs.c.version == 1,
        ).values(prompt=op.inline_literal(_read_prompt(get_settings(), role))))
        predicate = sa.text(f"role = '{role}' AND type = 'builtin'")
        op.create_index(f"uq_{role}_per_room", "participants", ["task_id"], unique=True,
                        sqlite_where=predicate, postgresql_where=predicate)


def downgrade():
    raise RuntimeError("Cannot downgrade built-in participants without losing data")
