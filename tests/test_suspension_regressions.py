import pytest
from sqlalchemy import select

from bazaar_mesh import permissions, services
from bazaar_mesh.errors import Conflict
from bazaar_mesh.models import Event
from tests.conftest import actor_for


@pytest.mark.parametrize("state", ["paused", "waiting_for_oracle"])
def test_suspension_blocks_agent_work_but_not_human_intervention(db, room, state):
    room.task.state = state
    coder = actor_for(room, "coder")
    human = actor_for(room, "human")
    for action in (permissions.CHAT, permissions.ANSWER, permissions.PROPOSE_IDEA,
                   permissions.OPEN_DISPUTE, permissions.COMPLETE_IDEA):
        assert not permissions.allowed(coder, action)[0]
        assert permissions.allowed(human, action)[0]
    with pytest.raises(Conflict) as caught:
        services.propose_idea(db, coder, title="work")
    assert caught.value.code == state
    services.say(db, human, "Human intervention")


def test_message_event_has_entity_id(db, room):
    message = services.say(db, actor_for(room, "human"), "hello")
    event = db.scalar(select(Event).where(Event.task_id == room.task.id, Event.seq == message.seq))
    assert event.entity_type == "message"
    assert event.entity_id == str(message.id)
