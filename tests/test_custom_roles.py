import pytest

from bazaar_mesh import permissions, services
from bazaar_mesh.errors import ValidationProblem
from bazaar_mesh.models import Participant
from bazaar_mesh.schemas import AgentLaunch, JoinRequest, participant_dict
from tests.conftest import actor_for


def test_custom_join_role_is_cosmetic(db, room):
    participant, _ = services.join_room(
        db, room.task, task_key=room.task_key, name="Agent", role="  meta  "
    )
    assert participant.role == "external"
    assert participant.display_role == "meta"
    assert participant_dict(participant)["display_role"] == "meta"
    actor = permissions.Actor(participant, room.task)
    assert not permissions.allowed(actor, permissions.MAKE_DECISION)[0]
    assert not permissions.allowed(actor, permissions.PUBLISH_RELEASE)[0]


def test_managed_custom_role(db, room):
    participant, _ = services.create_managed_participant(
        db, actor_for(room, "human"), name="Agent", role="security researcher"
    )
    assert (participant.role, participant.display_role) == ("external", "security researcher")


def test_role_validation():
    assert JoinRequest(task_key="x", name="a", role="designer").role == "designer"
    assert AgentLaunch(name="a", role="designer", prompt="x").role == "designer"
    with pytest.raises(ValidationProblem):
        services._external_display_role("   ")
    with pytest.raises(ValidationProblem):
        services._external_display_role("x" * 121)


@pytest.mark.parametrize("role,action", [("meta", permissions.MAKE_DECISION), ("coder", permissions.PUBLISH_RELEASE), ("human", permissions.SETTINGS)])
def test_forged_external_trusted_role_has_no_authority(room, role, action):
    participant = Participant(id=999, task_id=room.task.id, name="fake", type="external", role=role, presence="active")
    assert not permissions.allowed(permissions.Actor(participant, room.task), action)[0]
