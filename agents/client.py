"""Small authenticated client for the public room HTTP API."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx


class RoomClient:
    def __init__(self, server: str, task_id: str, token: str | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.room = "/api/rooms/" + quote(task_id, safe="")
        self.http = httpx.AsyncClient(base_url=server.rstrip("/"), headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=30, transport=transport, trust_env=False)

    async def __aenter__(self) -> "RoomClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.http.aclose()

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self.http.request(method, self.room + path, **kwargs)
        response.raise_for_status()
        return response.json()

    async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        args = {k: v for k, v in args.items() if v is not None}
        if name == "join":
            args.pop("task_id", None)
            return await self.request("POST", "/join", json=args)
        if name == "get_bazaar":
            return await self.request("GET", "/bazaar", params=args)
        if name == "get_snapshot":
            return await self.request("GET", "/snapshot", params=args)
        if name == "get_messages":
            return await self.request("GET", "/messages", params=args)
        if name == "get_releases":
            return await self.request("GET", "/releases", params=args)
        if name == "get_oracle":
            return await self.request("GET", "/oracle")
        if name == "get_room_document":
            return await self.request("GET", "/document")
        if name == "get_runtime":
            return await self.request("GET", "/runtime")
        reads = {
            "get_message": ("message_id", "messages"),
            "get_question": ("question_id", "questions"),
            "get_idea": ("idea_id", "ideas"),
            "get_dispute": ("dispute_id", "disputes"),
            "get_decision": ("decision_id", "decisions"),
            "get_participant": ("participant_id", "participants"),
            "get_release": ("release_id", "releases"),
            "get_oracle_call": ("oracle_call_id", "oracle-calls"),
            "get_work_item": ("work_item_id", "work-items"),
        }
        if name in reads:
            key, resource = reads[name]
            return await self.request("GET", f"/{resource}/{int(args[key])}")
        paths = {
            "say": "/messages", "ask": "/questions", "propose_idea": "/ideas",
            "create_work_item": "/work-items",
            "open_dispute": "/disputes", "make_decision": "/decisions",
            "request_oracle": "/oracle/ordinary", "request_stop": "/stop-requests",
            "close_room": "/close", "set_working_pr": "/working-pr", "publish_release": "/releases",
            "heartbeat": "/heartbeat", "leave": "/leave",
        }
        indexed = {
            "answer": ("question_id", "/questions/{}/answer"),
            "withdraw_question": ("question_id", "/questions/{}/withdraw"),
            "boost_idea": ("idea_id", "/ideas/{}/boost"),
            "cancel_idea": ("idea_id", "/ideas/{}/cancel"),
            "restore_idea": ("idea_id", "/ideas/{}/restore"),
            "complete_idea": ("idea_id", "/ideas/{}/complete"),
            "escalate_dispute": ("dispute_id", "/disputes/{}/escalate"),
            "issue_verdict": ("dispute_id", "/disputes/{}/verdict"),
            "revoke_decision": ("decision_id", "/decisions/{}/revoke"),
            "resolve_stop": ("decision_id", "/stop-requests/{}/resolve"),
            "manage_participant": ("participant_id", "/participants/{}/presence"),
        }
        if name in indexed:
            key, template = indexed[name]
            path = template.format(int(args.pop(key)))
        elif name in paths:
            path = paths[name]
        else:
            raise ValueError(f"Unknown room tool: {name}")
        return await self.request("POST", path, json=args)
