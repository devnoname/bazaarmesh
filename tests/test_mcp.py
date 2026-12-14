"""MCP uses the same domain services and participant tokens as the REST surface."""

from __future__ import annotations

import asyncio
import types

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import bazaar_mesh.mcp as mcp_module
from bazaar_mesh import services
from tests.conftest import join_external


def context_for(token: str | None):
    headers = {}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return types.SimpleNamespace(headers=headers)


def test_get_snapshot_returns_the_shared_snapshot(db, room):
    reviewer, token = join_external(db, room, name="mcp-reviewer")
    services.say(
        db, services.Actor(participant=reviewer, task=room.task), "MCP is connected."
    )
    db.commit()

    snapshot = asyncio.run(mcp_module.get_snapshot(history=20, ctx=context_for(token)))
    assert snapshot["task"]["id"] == room.task.id
    assert snapshot["participants"]
    assert any(message["body"] == "MCP is connected." for message in snapshot["noise"])
    assert snapshot["human_attention"] == []
    assert snapshot["oracle"]["configured"] is True


def test_mcp_rejects_missing_or_invalid_tokens(db, room):
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.get_bazaar(history=10, ctx=context_for(None)))
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.get_snapshot(history=10, ctx=context_for(None)))
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.get_snapshot(history=10, ctx=context_for("not-a-token")))


def test_mcp_ask_and_answer_flow(db, room):
    reviewer, token = join_external(db, room, name="question-bot")
    ctx = context_for(token)
    opened = asyncio.run(
        mcp_module.ask(
            body="Should the adapter change now?",
            target_type="human",
            blocking=True,
            reason="The next slice depends on it.",
            suggested_answers=["Yes", "No"],
            ctx=ctx,
        )
    )
    assert opened["question"]["blocking"] is True
    assert opened["question"]["suggested_answers"] == ["Yes", "No"]

    snapshot = asyncio.run(mcp_module.get_snapshot(history=10, ctx=ctx))
    attention = snapshot["human_attention"]
    assert attention and attention[0]["body"] == "Should the adapter change now?"
    assert attention[0]["blocking"] is True

    # Human answers through the same service surface; MCP auth is for participant tokens.
    from bazaar_mesh.auth import hash_secret
    human_token = "human-mcp-test-token"
    room.human.token_hash = hash_secret(human_token)
    db.commit()
    answered = asyncio.run(
        mcp_module.answer(
            question_id=opened["question"]["id"],
            body="Yes",
            expected_version=opened["question"]["version"],
            ctx=context_for(human_token),
        )
    )
    assert answered["question"]["status"] == "answered"
    assert answered["question"]["answer"] == "Yes"
    cleared = asyncio.run(mcp_module.get_snapshot(history=10, ctx=ctx))
    assert cleared["human_attention"] == []


def test_mcp_say_is_idempotent(db, room):
    reviewer, token = join_external(db, room, name="idempotent-bot")
    ctx = context_for(token)
    first = asyncio.run(
        mcp_module.say(body="Only once", idempotency_key="mcp-key-1", ctx=ctx)
    )
    second = asyncio.run(
        mcp_module.say(body="Only once", idempotency_key="mcp-key-1", ctx=ctx)
    )
    assert first["message"]["id"] == second["message"]["id"]
    messages = asyncio.run(mcp_module.get_messages(limit=50, ctx=ctx))["messages"]
    assert len([m for m in messages if m["body"] == "Only once"]) == 1


def test_collision_prone_tools_dispatch_through_mcp_sdk(db, room):
    _, token = join_external(db, room, name="tool-bot")
    ctx = context_for(token)
    manager = mcp_module.mcp._tool_manager

    async def call(name, arguments):
        return await manager.call_tool(name, arguments, context=ctx)

    async def exercise():
        opened = await call("ask", {"body": "An obsolete question?"})
        withdrawn = await call("withdraw_question", {
            "question_id": opened["question"]["id"], "idempotency_key": "withdraw-1"
        })
        repeated = await call("withdraw_question", {
            "question_id": opened["question"]["id"], "idempotency_key": "withdraw-1"
        })
        assert withdrawn == repeated
        assert withdrawn["question"]["status"] == "withdrawn"

        idea = await call("propose_idea", {"title": "A useful idea", "body": "Details"})
        assert idea["idea"]["title"] == "A useful idea"
        dispute = await call("open_dispute", {"subject": "A disagreement", "body": "Details"})
        assert dispute["dispute"]["subject"] == "A disagreement"

    asyncio.run(exercise())


def test_mcp_external_creates_work_signal(db, room):
    participant, token = join_external(db, room, name="work-bot")
    ctx = context_for(token)
    result = asyncio.run(mcp_module.mcp._tool_manager.call_tool(
        "create_work_item", {"kind": "work", "title": "Investigate", "participant_id": participant.id}, context=ctx
    ))
    assert result["entity"]["author_id"] == participant.id
    assert result["entity"]["participant_id"] == participant.id
    from bazaar_mesh.models import Event
    from sqlalchemy import select
    db.expire_all()
    event = db.scalar(select(Event).where(Event.task_id == room.task.id, Event.seq == result["seq"]))
    assert event.type == "work_item.created"
    assert event.actor_id == participant.id
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.create_work_item(kind="invalid", title="Bad", ctx=ctx))


def test_mcp_tool_registry_exposes_the_room_interface():
    tools = {tool.name for tool in mcp_module.mcp._tool_manager.list_tools()}
    assert {
        "join",
        "get_bazaar",
        "get_snapshot",
        "get_messages",
        "get_participants",
        "say",
        "ask",
        "answer",
        "propose_idea",
        "open_dispute",
        "request_oracle",
    } <= tools
