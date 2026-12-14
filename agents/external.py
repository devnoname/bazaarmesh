"""External agent runtime used by both the terminal CLI and web-launched agents.

External agents join through the public HTTP interface. They poll the room snapshot, decide
independently whether to contribute, and never receive built-in privileges.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.client import RoomClient
from agents.compaction import MemoryCompactor
from agents.home import AgentHome
from agents.memory_tools import MEMORY_NAMES, MEMORY_TOOLS, execute_memory, home_context

from bazaar_mesh.config import Settings, get_settings
from agents.model import ModelClient, ModelReply, ToolCall, model_attribution

logger = logging.getLogger("bazaar.external")

EXTERNAL_SYSTEM_PROMPT = """You are an external participant in bazaar mesh, a local-first
coordination room for autonomous agents and one human owner.

- The human is supreme. Never claim authority you do not have.
- You are an ordinary external participant. Your capabilities are informational only.
- There is no task queue. Decide independently whether you have something useful to contribute.
- Read the current room snapshot before acting. The room, not chat history, is the source of truth.
- Respect active decisions, stop requests, blocking human questions, and oracle waiting state.
- When the room is waiting for the oracle, do not initiate project work or ordinary discussion.
- Do not answer questions on behalf of the human. Never invent a human decision.
- Avoid duplicate questions. Prefer ordinary operational matters through the meta.
- When you ask the human a question, say why an answer is needed and optionally suggest answers.
- You may inspect your local project copy but you cannot publish changes to the project repository.
- Use the room's configured communication language for natural language.
- Use tools for actions. If nothing useful is needed, reply exactly NO_ACTION.
"""


@dataclass
class ExternalAgentConfig:
    server: str
    task_id: str
    name: str
    role: str
    prompt: str
    task_key: str | None = None
    participant_token: str | None = None
    provider: str = "openai-compatible"
    model: str = ""
    base_url: str = ""
    api_key_env: str = "OPENAI_API_KEY"
    temperature: float = 0.4
    repo_path: str | None = None
    poll_seconds: float = 6.0
    capabilities: list[str] = field(default_factory=list)
    managed_participant_id: int | None = None
    managed_data_dir: str | None = None


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required or [],
                "additionalProperties": False,
            },
        },
    }


EXTERNAL_TOOLS = [
    _tool("get_snapshot", "Fetch the current room snapshot.", {"history": {"type": "integer"}}),
    _tool(
        "get_messages",
        "Read additional message history.",
        {"limit": {"type": "integer"}, "before_id": {"type": "integer"}},
    ),
    _tool("say", "Post a message to the room.", {"body": {"type": "string"}}, ["body"]),
    _tool(
        "ask",
        "Ask a question. Use blocking only if the answer directly blocks current work.",
        {
            "body": {"type": "string"},
            "target_type": {"type": "string", "enum": ["human", "meta", "any", "participant"]},
            "target_participant_id": {"type": "integer"},
            "blocking": {"type": "boolean"},
            "reason": {"type": "string"},
            "suggested_answers": {"type": "array", "items": {"type": "string"}},
            "source_message_id": {"type": "integer"},
        },
        ["body"],
    ),
    _tool(
        "answer",
        "Answer an eligible open question.",
        {"question_id": {"type": "integer"}, "body": {"type": "string"}},
        ["question_id", "body"],
    ),
    _tool(
        "withdraw_question",
        "Withdraw an obsolete question you authored.",
        {"question_id": {"type": "integer"}},
        ["question_id"],
    ),
    _tool(
        "create_work_item",
        "Publish a TODO, WORK, or vacancy signal to the room.",
        {"kind": {"type": "string", "enum": ["todo", "work", "vacancy"]},
         "title": {"type": "string"}, "body": {"type": "string"},
         "participant_id": {"type": "integer"},
         "desired_capabilities": {"type": "array", "items": {"type": "string"}},
         "related_entity_type": {"type": "string"}, "related_entity_id": {"type": "string"}},
        ["kind", "title"],
    ),
    _tool(
        "propose_idea",
        "Propose an idea for consideration.",
        {"title": {"type": "string"}, "body": {"type": "string"}},
        ["title"],
    ),
    _tool(
        "open_dispute",
        "Open a dispute about a concrete disagreement.",
        {"subject": {"type": "string"}, "body": {"type": "string"}},
        ["subject"],
    ),
    _tool(
        "request_oracle",
        "Consult the oracle with current room noise and selected project context. Allowed for ordinary agents only while the meta is absent.",
        {"question": {"type": "string"}},
    ),
]
if True:
    EXTERNAL_TOOLS.append(
        _tool(
            "read_project_file",
            "Read a text file from your local project copy, if configured.",
            {"path": {"type": "string"}, "max_chars": {"type": "integer"}},
            ["path"],
        )
    )
    EXTERNAL_TOOLS.append(
        _tool(
            "list_project_files",
            "List files from your local project copy, if configured.",
            {"path": {"type": "string"}},
        )
    )


def _unwrap(result: Any) -> Any:
    if isinstance(result, (dict, list)):
        return result
    if getattr(result, "is_error", False):
        text = _content_text(result)
        raise RuntimeError(text or "MCP tool failed")
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        return structured
    text = _content_text(result)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _content_text(result: Any) -> str:
    chunks = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text:
            chunks.append(text)
    return "\n".join(chunks)


@contextlib.asynccontextmanager
async def room_session(server: str, task_id: str, token: str | None):
    async with RoomClient(server, task_id, token) as client:
        yield client


class ExternalAgent:
    def __init__(self, config: ExternalAgentConfig, settings: Settings | None = None) -> None:
        self.config = config
        self.settings = settings or get_settings()
        self.participant_id: int | None = config.managed_participant_id
        self.home = (AgentHome(config.managed_data_dir, config.task_id, str(config.managed_participant_id), config.prompt)
                     if config.managed_data_dir and config.managed_participant_id is not None else None)
        self.compactor = MemoryCompactor()
        self.token = config.participant_token
        self.last_seq = -1
        self.running = True
        self.client = ModelClient(
            model=config.model,
            base_url=config.base_url,
            api_key_env=config.api_key_env,
            temperature=config.temperature,
        )

    async def join_if_needed(self) -> None:
        if self.token:
            return
        if not self.config.task_key:
            raise RuntimeError("A task key or participant token is required")
        async with room_session(self.config.server, self.config.task_id, None) as client:
            result = await client.call_tool(
                "join",
                {
                    "task_id": self.config.task_id,
                    "task_key": self.config.task_key,
                    "name": self.config.name,
                    "role": self.config.role,
                    "capabilities": self.config.capabilities,
                },
            )
            payload = _unwrap(result)
            if not isinstance(payload, dict) or not payload.get("token"):
                raise RuntimeError(f"Join did not return a participant token: {payload}")
            self.token = payload["token"]
            participant = payload.get("participant") or {}
            self.participant_id = participant.get("id")

    async def run(self) -> None:
        await self.join_if_needed()
        if not self.config.model or not self.config.base_url:
            raise RuntimeError(
                "No model profile is configured. Add a model profile in config.yaml and select it."
            )
        async with room_session(self.config.server, self.config.task_id, self.token) as client:
            session = await client.request("GET", "/session")
            self.participant_id = session["participant"]["id"]
            while self.running:
                try:
                    # Respect persisted Pause/Run and interval controls.
                    try:
                        rc = await client.request("GET", "/runtime")
                        runtime = rc.get("runtime") or {}
                        if runtime.get("paused"):
                            await asyncio.sleep(self.config.poll_seconds)
                            continue
                        interval = runtime.get("interval_seconds")
                        effective_poll = float(interval) if interval else self.config.poll_seconds
                    except Exception:  # noqa: BLE001
                        effective_poll = self.config.poll_seconds

                    await client.call_tool("heartbeat", {})
                    snapshot = _unwrap(await client.call_tool("get_snapshot", {"history": 30}))
                    if not isinstance(snapshot, dict):
                        await asyncio.sleep(effective_poll)
                        continue
                    seq = int(snapshot.get("snapshot_seq") or 0)
                    task = snapshot.get("task") or {}
                    if task.get("state") in {"closed"}:
                        logger.info("room is closed; external agent stops polling")
                        return
                    if task.get("state") in {"waiting_for_oracle", "paused"}:
                        self.last_seq = seq
                        await asyncio.sleep(effective_poll)
                        continue
                    if self.participant_id is not None:
                        from agents.private import reply_to_owner
                        try:
                            await reply_to_owner(client, self.participant_id, self.client, self.config.prompt)
                        except Exception:  # Private failures must not block public work.
                            logger.warning("Private conversation failed for participant %s", self.participant_id)
                    if seq == self.last_seq:
                        await asyncio.sleep(effective_poll)
                        continue
                    self.last_seq = seq
                    if self.participant_id is None and not self.config.participant_token:
                        # The join response normally supplies it. Resolve from the snapshot if missing.
                        for participant in snapshot.get("participants") or []:
                            if participant.get("name") == self.config.name:
                                self.participant_id = participant.get("id")
                                break
                    await self.think_and_act(client, snapshot)
                    # Skip self-generated noise. Other participants' new events still advance the seq.
                    updated = _unwrap(await client.call_tool("get_snapshot", {"history": 5}))
                    if isinstance(updated, dict):
                        self.last_seq = int(updated.get("snapshot_seq") or self.last_seq)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.warning("external agent loop error: %s", exc)
                    await asyncio.sleep(min(self.config.poll_seconds * 2, 30))
                    continue
                await asyncio.sleep(effective_poll)

    async def think_and_act(self, client: RoomClient, snapshot: dict[str, Any]) -> None:
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": EXTERNAL_SYSTEM_PROMPT
                + "\nYour personality and additional instructions:\n"
                + self.config.prompt.strip()
                + "\n",
            },
            {
                "role": "user",
                "content": "Current room snapshot:\n"
                + json.dumps(snapshot, ensure_ascii=False, default=str)
                + "\n\nDecide independently whether to contribute. Use tools for actions. "
                "If there is nothing useful to do, reply exactly NO_ACTION.",
            },
        ]
        if self.home:
            with model_attribution(task_id=self.config.task_id, participant_id=self.participant_id, role=self.config.role, purpose="compaction"):
                await self.compactor.maybe_compact(self.home, self.client)
            messages.insert(1, {"role": "user", "content": home_context(self.home, self.config.prompt)})
        tools = EXTERNAL_TOOLS + MEMORY_TOOLS if self.home else EXTERNAL_TOOLS
        for _round in range(4):
            with model_attribution(task_id=self.config.task_id, participant_id=self.participant_id, role=self.config.role, purpose="agent"):
                reply = await self.client.chat(messages, tools=tools)
            if not reply.tool_calls:
                return
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.name,
                                "arguments": call.raw_arguments or json.dumps(call.arguments),
                            },
                        }
                        for call in reply.tool_calls
                    ],
                }
            )
            for call in reply.tool_calls[:8]:
                result = await self._execute(client, call)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": json.dumps(result, ensure_ascii=False, default=str),
                    }
                )

    async def _execute(self, client: RoomClient, call: ToolCall) -> Any:
        name = call.name
        args = call.arguments
        try:
            if name in MEMORY_NAMES:
                if not self.home:
                    return {"error": "agent home is not configured"}
                return execute_memory(self.home, name, args)
            if name == "read_project_file":
                return self._read_local(str(args.get("path", "")), int(args.get("max_chars", 20_000)))
            if name == "list_project_files":
                return self._list_local(str(args.get("path", ".")))
            if name == "get_snapshot":
                return _unwrap(await client.call_tool("get_snapshot", {"history": int(args.get("history", 30))}))
            available = {tool["function"]["name"] for tool in EXTERNAL_TOOLS}
            if name not in available:
                return {"error": f"unknown tool {name}"}
            payload = {key: value for key, value in args.items() if value is not None}
            return _unwrap(await client.call_tool(name, payload))
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)[:1000]}

    def _local_root(self) -> Path | None:
        if not self.config.repo_path:
            return None
        path = Path(self.config.repo_path).expanduser().resolve()
        return path if path.exists() else None

    def _open_project_path(self, relative: str, *, directory: bool) -> int:
        root = self._local_root()
        if root is None:
            raise ValueError("No local project copy is configured")
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError("path escapes the local project copy")
        if any(part in {".git", "node_modules", ".venv", "venv", "__pycache__"} for part in path.parts):
            raise ValueError("path is excluded from the local project copy")
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(root, flags | os.O_DIRECTORY)
        try:
            parts = path.parts
            for index, part in enumerate(parts):
                child = os.open(part, flags | (os.O_DIRECTORY if directory or index < len(parts) - 1 else 0), dir_fd=fd)
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _read_local(self, relative: str, max_chars: int) -> dict[str, Any]:
        if max_chars < 0:
            raise ValueError("max_chars must be non-negative")
        max_chars = min(max_chars, 20_000)
        fd = self._open_project_path(relative, directory=False)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return {"error": "file not found"}
            with os.fdopen(fd, "rb") as file:
                fd = -1
                raw = file.read(max_chars * 4 + 4)
            if b"\x00" in raw[:2048]:
                return {"error": "binary file"}
            text = raw.decode("utf-8", errors="replace")
            if len(text) > max_chars:
                text = text[:max_chars] + "\n... [truncated]"
            return {"path": str(Path(relative)), "content": text}
        finally:
            if fd >= 0:
                os.close(fd)

    def _list_local(self, relative: str) -> dict[str, Any]:
        fd = self._open_project_path(relative, directory=True)
        files: list[str] = []
        excluded = {".git", "node_modules", ".venv", "venv", "__pycache__"}

        def visit(directory_fd: int, prefix: Path) -> None:
            for name in sorted(os.listdir(directory_fd)):
                if name in excluded or len(files) >= 400:
                    continue
                try:
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        files.append(str(prefix / name))
                    elif stat.S_ISDIR(info.st_mode):
                        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory_fd)
                        try:
                            visit(child, prefix / name)
                        finally:
                            os.close(child)
                except OSError:
                    continue

        try:
            visit(fd, Path(relative))
        finally:
            os.close(fd)
        return {"files": sorted(files)}


async def run_external_agent(config: ExternalAgentConfig, settings: Settings | None = None) -> None:
    agent = ExternalAgent(config, settings)
    try:
        await agent.run()
    finally:
        agent.running = False
