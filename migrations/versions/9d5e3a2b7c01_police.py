"""Police participant and disciplinary records.

Revision ID: 9d5e3a2b7c01
Revises: 8c4d2f1a6b90
"""
from alembic import op
import sqlalchemy as sa

revision = "9d5e3a2b7c01"
down_revision = "8c4d2f1a6b90"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("participants") as batch:
        batch.drop_constraint("ck_participants_role", type_="check")
        batch.create_check_constraint("ck_participants_role", "role IN ('human','meta','coder','architect','reviewer','tester','critic','upstart','police','external')")
    with op.batch_alter_table("agent_configs") as batch:
        batch.drop_constraint("ck_agent_configs_role", type_="check")
        batch.create_check_constraint("ck_agent_configs_role", "role IN ('meta','coder','oracle','police')")
    with op.batch_alter_table("work_items") as batch:
        batch.drop_constraint("ck_work_items_status", type_="check")
        batch.create_check_constraint("ck_work_items_status", "status IN ('open','completed','withdrawn','abandoned')")
    op.execute(sa.text("INSERT INTO agent_configs (task_id, role, enabled, runtime_paused, provider, model, base_url, api_key_env, temperature, prompt, version, updated_at) SELECT id, 'police', true, false, 'openai-compatible', '', '', 'OPENAI_API_KEY', 0.2, '', 1, CURRENT_TIMESTAMP FROM tasks WHERE NOT EXISTS (SELECT 1 FROM agent_configs c WHERE c.task_id = tasks.id AND c.role = 'police')"))
    op.create_index("uq_police_per_room", "participants", ["task_id"], unique=True, sqlite_where=sa.text("role = 'police' AND type = 'builtin'"), postgresql_where=sa.text("role = 'police' AND type = 'builtin'"))
    op.execute(sa.text("INSERT INTO participants (task_id, name, role, type, presence, capabilities, joined_at, updated_at, version) SELECT id, 'police', 'police', 'builtin', 'active', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1 FROM tasks WHERE NOT EXISTS (SELECT 1 FROM participants p WHERE p.task_id = tasks.id AND p.role = 'police' AND p.type = 'builtin')"))
    op.create_table("police_warnings", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("task_id", sa.String(32), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False), sa.Column("participant_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False), sa.Column("issued_by", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False), sa.Column("reason", sa.Text(), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("evicted_at", sa.DateTime(timezone=True)), sa.Column("restored_at", sa.DateTime(timezone=True)), sa.Column("resolved_at", sa.DateTime(timezone=True)), sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("participants.id")))
    op.create_index("ix_police_warnings_task_id", "police_warnings", ["task_id"])
    op.create_table("police_immunities", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("task_id", sa.String(32), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False), sa.Column("participant_id", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False), sa.Column("granted_by", sa.Integer(), sa.ForeignKey("participants.id"), nullable=False), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False), sa.Column("revoked_at", sa.DateTime(timezone=True)))
    op.create_index("ix_police_immunities_task_id", "police_immunities", ["task_id"])


def downgrade():
    raise RuntimeError("Cannot downgrade police records without losing data")
