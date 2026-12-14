from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError


def test_backfill_repairs_only_untouched_prompts_and_enforces_uniqueness(tmp_path):
    url = f"sqlite:///{tmp_path / 'rooms.db'}"
    config = Config('alembic.ini')
    config.attributes['database_url'] = url
    command.upgrade(config, 'a6e4f8b2c931')
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO tasks (id,title,description,communication_language,state,priority_cap,owner_key_hash,task_key_hash,latest_seq,oracle_budget_usd,oracle_spent_usd,version,created_at,updated_at) VALUES ('room','Room','','en','open',100,'a','b',0,5,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
    command.upgrade(config, 'b7e1f4a2c903')
    with engine.begin() as conn:
        conn.execute(text("UPDATE agent_configs SET prompt='custom', model='my-model', version=2 WHERE role='renegade'"))
    command.upgrade(config, 'head')
    with engine.connect() as conn:
        rows = {r.role: r for r in conn.execute(text("SELECT role, prompt, model, version FROM agent_configs WHERE role IN ('renegade','grey_cardinal')"))}
        assert (rows['renegade'].prompt, rows['renegade'].model, rows['renegade'].version) == ('custom', 'my-model', 2)
        assert '# Grey Cardinal' in rows['grey_cardinal'].prompt
        assert rows['grey_cardinal'].model == ''
        assert conn.execute(text("SELECT count(*) FROM participants WHERE role IN ('renegade','grey_cardinal') AND type='builtin'")).scalar_one() == 2
    for role in ('renegade', 'grey_cardinal'):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(text("INSERT INTO participants (task_id,name,role,type,presence,capabilities,joined_at,updated_at,version) VALUES ('room',:role,:role,'builtin','left','[]',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP,1)"), {'role': role})
    engine.dispose()
