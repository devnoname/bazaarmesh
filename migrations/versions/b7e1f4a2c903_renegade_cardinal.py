"""Add independent Renegade and Grey Cardinal built-ins.

Revision ID: b7e1f4a2c903
Revises: a6e4f8b2c931
"""
from alembic import op
import sqlalchemy as sa

revision = "b7e1f4a2c903"
down_revision = "a6e4f8b2c931"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("participants") as batch:
        batch.drop_constraint("ck_participants_role", type_="check")
        batch.create_check_constraint("ck_participants_role", "role IN ('human','meta','coder','architect','reviewer','tester','critic','upstart','police','renegade','grey_cardinal','external')")
    with op.batch_alter_table("agent_configs") as batch:
        batch.drop_constraint("ck_agent_configs_role", type_="check")
        batch.create_check_constraint("ck_agent_configs_role", "role IN ('meta','coder','oracle','police','renegade','grey_cardinal')")
    for role in ("renegade", "grey_cardinal"):
        op.execute(sa.text("INSERT INTO agent_configs (task_id, role, enabled, runtime_paused, provider, model, base_url, api_key_env, temperature, prompt, version, updated_at) SELECT id, :role, true, false, 'openai-compatible', '', '', 'OPENAI_API_KEY', 0.2, '', 1, CURRENT_TIMESTAMP FROM tasks WHERE NOT EXISTS (SELECT 1 FROM agent_configs c WHERE c.task_id = tasks.id AND c.role = :role)").bindparams(role=role))
        op.execute(sa.text("INSERT INTO participants (task_id, name, role, type, presence, capabilities, joined_at, updated_at, version) SELECT id, :role, :role, 'builtin', 'active', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1 FROM tasks WHERE NOT EXISTS (SELECT 1 FROM participants p WHERE p.task_id = tasks.id AND p.role = :role AND p.type = 'builtin')").bindparams(role=role))


def downgrade():
    raise RuntimeError("Cannot downgrade built-in participants without losing data")
