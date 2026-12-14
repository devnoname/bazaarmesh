from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text


def test_police_migration_backfills_existing_room(tmp_path):
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    config = Config('alembic.ini')
    config.attributes['database_url'] = url
    command.upgrade(config, '8c4d2f1a6b90')
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tasks (id,title,description,communication_language,state,priority_cap,owner_key_hash,task_key_hash,latest_seq,oracle_budget_usd,oracle_spent_usd,version,created_at,updated_at) VALUES ('room','Room','','en','open',100,'a','b',0,5,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    command.upgrade(config, '9d5e3a2b7c01')
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM participants WHERE task_id='room' AND type='builtin' AND role='police'")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM agent_configs WHERE task_id='room' AND role='police'")).scalar_one() == 1
