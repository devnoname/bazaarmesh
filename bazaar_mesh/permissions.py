"""Centralized, explicit permissions for bazaar mesh.

Capabilities are informational and never grant permissions. Every mutating operation calls
:func:`require` with the acting participant and the current database entity.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import Conflict, Forbidden
from .models import Dispute, Idea, Participant, Question, Task

# Action names are deliberately plain strings: easy to grep and easy to review.
CHAT = "chat"
ASK = "ask"
ANSWER = "answer"
PROPOSE_IDEA = "propose_idea"
CANCEL_IDEA = "cancel_idea"
RESTORE_IDEA = "restore_idea"
BOOST_IDEA = "boost_idea"
COMPLETE_IDEA = "complete_idea"
OPEN_DISPUTE = "open_dispute"
WITHDRAW_QUESTION = "withdraw_question"
DELEGATE_QUESTION = "delegate_question"
ESCALATE_DISPUTE = "escalate_dispute"
ISSUE_VERDICT = "issue_verdict"
MANAGE_PARTICIPANT = "manage_participant"
MANAGE_META = "manage_meta"
LEAVE = "leave"
CLOSE_ROOM = "close_room"
REOPEN_ROOM = "reopen_room"
PAUSE_ROOM = "pause_room"
RESUME_ROOM = "resume_room"
CONFIGURE_AGENTS = "configure_agents"
STOP_AND_ASK_ORACLE = "stop_and_ask_oracle"
CONSULT_ORACLE = "consult_oracle"
RESOLVE_ORACLE = "resolve_oracle"
REQUEST_STOP = "request_stop"
RESOLVE_STOP = "resolve_stop"
SET_WORKING_PR = "set_working_pr"
PUBLISH_RELEASE = "publish_release"
MAKE_DECISION = "make_decision"
REVOKE_DECISION = "revoke_decision"
MANAGE_AGENTS = "manage_agents"
SETTINGS = "settings"

BUILTIN_ROLES = {"human", "meta", "coder", "police", "renegade", "grey_cardinal"}
EXTERNAL_ROLES = {"architect", "reviewer", "tester", "critic"}
# Role presets offered by the UI and CLI. Custom free-text specializations are
# always allowed for external/managed agents; presets exist purely for convenience.
ROLE_PRESETS = ["reviewer", "architect", "tester", "critic"]
# Trusted authorization roles that must never be granted through join requests.
TRUSTED_ROLES = {"human", "meta", "coder", "upstart", "police", "renegade", "grey_cardinal"}

_ALL = {
    CHAT,
    ASK,
    ANSWER,
    PROPOSE_IDEA,
    CANCEL_IDEA,
    RESTORE_IDEA,
    BOOST_IDEA,
    COMPLETE_IDEA,
    OPEN_DISPUTE,
    WITHDRAW_QUESTION,
    DELEGATE_QUESTION,
    ESCALATE_DISPUTE,
    ISSUE_VERDICT,
    MANAGE_PARTICIPANT,
    MANAGE_META,
    LEAVE,
    CLOSE_ROOM,
    REOPEN_ROOM,
    PAUSE_ROOM,
    RESUME_ROOM,
    CONFIGURE_AGENTS,
    STOP_AND_ASK_ORACLE,
    CONSULT_ORACLE,
    RESOLVE_ORACLE,
    REQUEST_STOP,
    RESOLVE_STOP,
    SET_WORKING_PR,
    PUBLISH_RELEASE,
    MAKE_DECISION,
    REVOKE_DECISION,
    MANAGE_AGENTS,
    SETTINGS,
}


@dataclass(frozen=True)
class Actor:
    participant: Participant
    task: Task

    @property
    def id(self) -> int:
        return self.participant.id

    @property
    def role(self) -> str:
        return self.participant.role

    @property
    def type(self) -> str:
        return self.participant.type

    @property
    def is_human(self) -> bool:
        return self.participant.type == "human" and self.participant.role == "human"

    @property
    def is_meta(self) -> bool:
        return self.participant.type == "builtin" and self.participant.role == "meta"

    @property
    def is_coder(self) -> bool:
        return self.participant.type == "builtin" and self.participant.role == "coder"

    @property
    def is_upstart(self) -> bool:
        return self.participant.type == "builtin" and self.participant.role == "upstart"


def _active(actor: Actor) -> bool:
    return actor.participant.presence == "active"


def allowed(
    actor: Actor,
    action: str,
    *,
    target: Participant | Idea | Question | Dispute | None = None,
    question: Question | None = None,
    meta_present: bool | None = None,
) -> tuple[bool, str]:
    if action not in _ALL:
        return False, "unknown action"
    if not _active(actor):
        return False, "participant is not active"
    if actor.task.state == "closed" and action not in {REOPEN_ROOM}:
        return False, "room is closed"
    if not actor.is_human and actor.task.state in {"paused", "waiting_for_oracle"} and action in {
        CHAT, ASK, ANSWER, PROPOSE_IDEA, CANCEL_IDEA, RESTORE_IDEA, BOOST_IDEA,
        COMPLETE_IDEA, OPEN_DISPUTE, WITHDRAW_QUESTION, DELEGATE_QUESTION,
        ESCALATE_DISPUTE, ISSUE_VERDICT, MAKE_DECISION, REVOKE_DECISION, SET_WORKING_PR,
    }:
        return False, "work is suspended while the room is " + actor.task.state

    human = actor.is_human
    meta = actor.is_meta
    coder = actor.is_coder

    if action in {CHAT, ASK, ANSWER, PROPOSE_IDEA, OPEN_DISPUTE}:
        if action == ANSWER and question is not None:
            if human:
                return True, ""
            if question.target_type == "human":
                return False, "question is addressed to the human"
            if question.target_type == "meta":
                return (meta, "" if meta else "question is addressed to the meta")
            if question.target_type == "participant":
                return (
                    question.target_participant_id == actor.id,
                    "question is addressed to another participant",
                )
            if meta:
                return True, ""
            return True, ""
        return True, ""

    if action in {CANCEL_IDEA, BOOST_IDEA, COMPLETE_IDEA}:
        if human or meta:
            return True, ""
        if action == COMPLETE_IDEA and coder:
            return True, ""
        return False, "only the human and meta may manage ideas"

    if action == RESTORE_IDEA:
        if human:
            return True, ""
        if meta:
            return True, ""
        return False, "only the human and meta may restore ideas"

    if action == WITHDRAW_QUESTION:
        if not isinstance(question, Question):
            return False, "question is required"
        if question.status != "open":
            return False, "question is not open"
        return (
            human or question.author_id == actor.id,
            "" if (human or question.author_id == actor.id) else "only the author may withdraw this question",
        )

    if action == DELEGATE_QUESTION:
        if not human:
            return False, "only the human may delegate a question to the meta"
        if not isinstance(question, Question):
            return False, "question is required"
        if question.status != "open" or question.target_type != "human":
            return False, "only open questions addressed to the human can be delegated"
        return True, ""

    if action in {ESCALATE_DISPUTE, ISSUE_VERDICT, RESOLVE_STOP}:
        if human or meta:
            return True, ""
        return False, "only the human and meta may issue operational decisions"

    if action == MANAGE_PARTICIPANT:
        if human:
            return True, ""
        if meta and isinstance(target, Participant):
            if target.type == "external" and target.role not in BUILTIN_ROLES:
                return True, ""
            return False, "the meta may manage ordinary external participants only"
        return False, "participant management is not permitted"

    if action == MANAGE_META:
        return (human, "" if human else "only the human may manage the meta")

    if action == LEAVE:
        if human:
            return False, "the human cannot leave; close the room instead"
        if meta:
            return False, "the meta's presence is managed by the human"
        return True, ""

    if action in {CLOSE_ROOM, PAUSE_ROOM, RESUME_ROOM}:
        if action == RESUME_ROOM and not human:
            return False, "only the human may reopen work"
        return (human or meta, "" if (human or meta) else "room control belongs to the human and meta")

    if action == REOPEN_ROOM:
        return (human, "" if human else "only the human may reopen a room")

    if action in {CONFIGURE_AGENTS, STOP_AND_ASK_ORACLE, MANAGE_AGENTS, SETTINGS}:
        return (human, "" if human else "only the human may configure the room")

    if action == CONSULT_ORACLE:
        if human or meta:
            return True, ""
        if meta_present is False:
            return True, ""
        return False, "other agents may consult the oracle only while the meta is absent"

    if action == RESOLVE_ORACLE:
        return (human, "" if human else "only the human may resolve a failed oracle consultation")

    if action == REQUEST_STOP:
        return (human or meta, "" if (human or meta) else "only the human and meta may request a stop")

    if action == SET_WORKING_PR:
        return (human or coder, "" if (human or coder) else "only the human and coder may set the working PR")

    if action == PUBLISH_RELEASE:
        return (coder, "" if coder else "only the built-in coder may publish releases")

    if action == MAKE_DECISION:
        if human:
            return True, ""
        if meta:
            return True, ""
        return False, "only the human and meta may record decisions"

    if action == REVOKE_DECISION:
        if human:
            return True, ""
        if meta:
            return True, ""
        return False, "only the human and meta may revoke decisions"

    return False, "action not permitted"


def require(
    actor: Actor,
    action: str,
    *,
    target: Participant | Idea | Question | Dispute | None = None,
    question: Question | None = None,
    meta_present: bool | None = None,
) -> None:
    ok, reason = allowed(
        actor, action, target=target, question=question, meta_present=meta_present
    )
    if not ok:
        if reason.startswith("work is suspended while the room is "):
            raise Conflict(reason, code=actor.task.state)
        raise Forbidden(reason or f"action {action} is not permitted")


def require_human(actor: Actor, action: str) -> None:
    if not actor.is_human:
        raise Forbidden(f"only the human may {action}")
