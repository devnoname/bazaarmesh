"""Shared runtime for built-in agents and locally managed external agents.

Built-in agents observe the room through the same snapshot as everyone else. A model call is
only made when a relevant event arrives or when the runtime starts. No database transaction
is held while a model, Git, or network operation runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select

from bazaar_mesh.config import Settings, get_settings
from bazaar_mesh.db import session_scope
from bazaar_mesh.errors import AppError
from bazaar_mesh.models import ManagedAgent, Participant, Task, utcnow
from bazaar_mesh.repository import ensure_workspace
from bazaar_mesh.schemas import iso
from bazaar_mesh.services import config_ready, get_agent_config, get_task
from agents.client import RoomClient
from agents.compaction import MemoryCompactor
from agents.home import AgentHome
from agents.memory_tools import MEMORY_NAMES, MEMORY_TOOLS, execute_memory, home_context
from agents.model import ModelClient, ModelConfigurationError, ModelReply, ToolCall, model_attribution

logger = logging.getLogger("bazaar.agents")

NO_ACTION = "NO_ACTION"

# Fail closed until authoritative connectivity/protection facts and server-side
# inactivity revalidation are integrated with the police endpoints.
POLICE_PATROL_ENABLED = False

META_TRIGGERS = {
    "message.created",
    "question.opened",
    "question.answered",
    "question.withdrawn",
    "question.delegated",
    "idea.proposed",
    "idea.cancelled",
    "idea.restored",
    "idea.boosted",
    "idea.done",
    "dispute.opened",
    "dispute.escalated",
    "dispute.resolved",
    "decision.made",
    "decision.revoked",
    "stop.requested",
    "stop.resolved",
    "oracle.succeeded",
    "oracle.failed",
    "release.published",
    "participant.joined",
    "participant.left",
    "room.reopened",
    "room.resumed",
}

CODER_TRIGGERS = {
    "decision.made",
    "decision.revoked",
    "question.opened",
    "question.answered",
    "question.withdrawn",
    "idea.proposed",
    "idea.cancelled",
    "idea.restored",
    "idea.boosted",
    "idea.done",
    "message.created",
    "stop.resolved",
    "oracle.succeeded",
    "project.working_pr",
    "room.reopened",
    "room.resumed",
}

COMMON_META_TOOLS = [
    "get_snapshot",
    "get_messages",
    "say",
    "ask",
    "answer",
    "propose_idea",
    "withdraw_question",
    "open_dispute",
    "make_decision",
    "request_oracle",
]

META_TOOL_NAMES = [
    *COMMON_META_TOOLS,
    "boost_idea",
    "cancel_idea",
    "restore_idea",
    "complete_idea",
    "escalate_dispute",
    "issue_verdict",
    "revoke_decision",
    "request_stop",
    "resolve_stop",
    "manage_participant",
    "close_room",
]

CODER_TOOL_NAMES = [
    "get_snapshot",
    "get_messages",
    "say",
    "ask",
    "answer",
    "propose_idea",
    "withdraw_question",
    "open_dispute",
    "request_oracle",
    "complete_idea",
    "list_files",
    "read_file",
    "write_file",
    "run_command",
    "set_working_pr",
    "publish_release",
]


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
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


TOOL_DEFINITIONS: dict[str, dict[str, Any]] = {
    "get_snapshot": _fn(
        "get_snapshot",
        "Get the current room snapshot in one call.",
        {"history": {"type": "integer", "minimum": 1, "maximum": 500}},
    ),
    "get_messages": _fn(
        "get_messages",
        "Read recent bazaar noise, optionally before a message id.",
        {
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            "before_id": {"type": "integer"},
        },
    ),
    "say": _fn(
        "say",
        "Post a natural-language chat message.",
        {"body": {"type": "string"}},
        ["body"],
    ),
    "ask": _fn(
        "ask",
        "Ask a question. Addressed to the human by default. Use blocking only when the answer directly blocks current work.",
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
    "answer": _fn(
        "answer",
        "Answer an eligible open question by id.",
        {"question_id": {"type": "integer"}, "body": {"type": "string"}},
        ["question_id", "body"],
    ),
    "withdraw_question": _fn(
        "withdraw_question",
        "Withdraw an obsolete question authored by you.",
        {"question_id": {"type": "integer"}},
        ["question_id"],
    ),
    "propose_idea": _fn(
        "propose_idea",
        "Propose an idea. Agents decide independently whether to act on it.",
        {"title": {"type": "string"}, "body": {"type": "string"}},
        ["title"],
    ),
    "open_dispute": _fn(
        "open_dispute",
        "Open a dispute about a concrete disagreement.",
        {"subject": {"type": "string"}, "body": {"type": "string"}},
        ["subject"],
    ),
    "make_decision": _fn(
        "make_decision",
        "Record an operational decision. The human may override it.",
        {"body": {"type": "string"}},
        ["body"],
    ),
    "request_oracle": _fn(
        "request_oracle",
        "Consult the oracle without suspending the room. It receives the current room noise and selected project context.",
        {"question": {"type": "string"}},
    ),
    "boost_idea": _fn(
        "boost_idea",
        "Increment an open idea's priority by one.",
        {"idea_id": {"type": "integer"}},
        ["idea_id"],
    ),
    "cancel_idea": _fn(
        "cancel_idea",
        "Cancel an open idea.",
        {"idea_id": {"type": "integer"}, "expected_version": {"type": "integer"}},
        ["idea_id"],
    ),
    "restore_idea": _fn(
        "restore_idea",
        "Restore a cancelled idea unless the human cancelled it.",
        {"idea_id": {"type": "integer"}, "expected_version": {"type": "integer"}},
        ["idea_id"],
    ),
    "complete_idea": _fn(
        "complete_idea",
        "Mark an open idea done.",
        {"idea_id": {"type": "integer"}, "expected_version": {"type": "integer"}},
        ["idea_id"],
    ),
    "escalate_dispute": _fn(
        "escalate_dispute",
        "Escalate an open dispute.",
        {"dispute_id": {"type": "integer"}},
        ["dispute_id"],
    ),
    "issue_verdict": _fn(
        "issue_verdict",
        "Issue an operational verdict. Only the human can issue a final verdict.",
        {"dispute_id": {"type": "integer"}, "verdict": {"type": "string"}},
        ["dispute_id", "verdict"],
    ),
    "revoke_decision": _fn(
        "revoke_decision",
        "Revoke an operational decision. Never revoke a human decision.",
        {"decision_id": {"type": "integer"}},
        ["decision_id"],
    ),
    "request_stop": _fn(
        "request_stop",
        "Request that project work stop until the concern is resolved.",
        {"body": {"type": "string"}},
    ),
    "resolve_stop": _fn(
        "resolve_stop",
        "Resolve an active stop request.",
        {"decision_id": {"type": "integer"}},
        ["decision_id"],
    ),
    "manage_participant": _fn(
        "manage_participant",
        "Mark an ordinary external participant active, left, absent, or kicked.",
        {
            "participant_id": {"type": "integer"},
            "presence": {"type": "string", "enum": ["active", "left", "absent", "kicked"]},
        },
        ["participant_id", "presence"],
    ),
    "close_room": _fn(
        "close_room",
        "Close the room. History is preserved and project work stops.",
        {},
    ),
    "list_files": _fn(
        "list_files",
        "List files in the coder workspace, excluding Git and dependency directories.",
        {"path": {"type": "string"}},
    ),
    "read_file": _fn(
        "read_file",
        "Read a text file in the coder workspace.",
        {"path": {"type": "string"}, "max_chars": {"type": "integer"}},
        ["path"],
    ),
    "write_file": _fn(
        "write_file",
        "Write a text file in the coder workspace. Only the coder may use this tool.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    "run_command": _fn(
        "run_command",
        "Run a command without a shell in the coder workspace.",
        {"args": {"type": "array", "items": {"type": "string"}}},
        ["args"],
    ),
    "set_working_pr": _fn(
        "set_working_pr",
        "Set or replace the working pull request URL.",
        {"url": {"type": "string"}, "number": {"type": "integer"}},
        ["url"],
    ),
    "publish_release": _fn(
        "publish_release",
        "Commit the workspace on main, create the next sequential release tag, and announce the release.",
        {"summary": {"type": "string"}, "pr_url": {"type": "string"}},
        ["summary"],
    ),
}


def patrol_candidates(snapshot: dict[str, Any], participant_id: int, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Conservative triage; not an authorization to warn or evict."""
    if snapshot.get("task", {}).get("state") != "open":
        return []
    now = now or datetime.now(UTC)
    candidates = []
    for person in snapshot.get("participants", []):
        if (person.get("id") == participant_id or person.get("type") != "external"
                or person.get("role") in {"human", "meta", "coder", "upstart", "police"}
                or person.get("presence") != "active"
                or person.get("connected") is not False
                or person.get("immune") is not False
                or person.get("paused") is not False):
            continue
        try:
            seen = datetime.fromisoformat(person["last_seen"].replace("Z", "+00:00"))
            if seen.tzinfo is None:
                continue
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if now - seen > timedelta(hours=24):
            candidates.append(person)
    return candidates


def tools_for(role: str) -> list[dict[str, Any]]:
    if role == "police":
        names = ["get_snapshot", "get_messages", "say", "ask", "open_dispute"]
    elif role in {"renegade", "grey_cardinal"}:
        names = ["get_snapshot", "get_messages", "say", "ask", "answer", "propose_idea", "withdraw_question", "open_dispute", "request_oracle"]
    else:
        names = META_TOOL_NAMES if role == "meta" else CODER_TOOL_NAMES
    return [TOOL_DEFINITIONS[name] for name in names] + MEMORY_TOOLS


def _reply_content(result: Any) -> str:
    return json.dumps(result, ensure_ascii=False, default=str)


def _workspace_confine(path: str) -> Path | None:
    return Path(path)


class RuntimeManager:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loops: dict[str, dict[str, "BuiltInLoop"]] = {}
        self.statuses: dict[str, dict[str, dict[str, Any]]] = {}
        self.managed_processes: dict[int, asyncio.subprocess.Process] = {}
        self.managed_watchers: dict[int, asyncio.Task[Any]] = {}
        self._oracle_tasks: set[asyncio.Task[Any]] = set()

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def submit(self, coro: Any) -> None:
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self.loop)
        else:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(coro)
            except RuntimeError:
                coro.close()

    def status(self, task_id: str, key: str, status: str, detail: str = "") -> None:
        self.statuses.setdefault(task_id, {})[key] = {
            "status": status,
            "detail": detail,
            "updated_at": iso(datetime.now(UTC)),
        }

    def get_runtimes(self, task_id: str) -> dict[str, dict[str, Any]]:
        return dict(self.statuses.get(task_id, {}))

    async def start_room(self, task_id: str) -> None:
        if not self.settings.start_builtin_agents:
            return
        for role in ("meta", "coder", "police", "renegade", "grey_cardinal"):
            await self.start_role(task_id, role)

    def builtin_bootstrap(self, task_id: str, role: str) -> tuple[int, str] | None:
        """Rotate the internal credential on start; never expose it in the room snapshot."""
        from bazaar_mesh.auth import hash_secret, new_secret

        with session_scope() as db:
            participant = db.scalar(select(Participant).where(
                Participant.task_id == task_id, Participant.role == role,
                Participant.type == "builtin",
            ))
            if participant is None:
                return None
            token = new_secret(32)
            participant.token_hash = hash_secret(token)
            return participant.id, token

    def builtin_config(self, task_id: str, role: str) -> dict[str, Any] | None:
        # Runtime configuration is private management state, not room coordination.
        with session_scope() as db:
            config = get_agent_config(db, task_id, role)
            if not config:
                return None
            return {"ready": config_ready(config), "enabled": config.enabled,
                    "provider": config.provider, "model": config.model,
                    "base_url": config.base_url, "api_key_env": config.api_key_env,
                    "temperature": config.temperature, "prompt": config.prompt,
                    "runtime_paused": config.runtime_paused,
                    "runtime_interval_seconds": config.runtime_interval_seconds}

    async def start_role(self, task_id: str, role: str) -> None:
        existing = self.loops.setdefault(task_id, {})
        if role in existing and not existing[role].task.done():
            return
        loop = BuiltInLoop(self, task_id, role)
        loop.start()
        existing[role] = loop

    async def stop_role(self, task_id: str, role: str) -> None:
        loop = self.loops.get(task_id, {}).get(role)
        if loop:
            await loop.stop()

    async def restart_role(self, task_id: str, role: str) -> None:
        await self.stop_role(task_id, role)
        await self.start_role(task_id, role)

    async def start_all_open_rooms(self) -> None:
        with session_scope() as db:
            task_ids = [
                row for row in db.scalars(select(Task.id).where(Task.state != "closed")).all()
            ]
        for task_id in task_ids:
            await self.start_room(task_id)

    async def shutdown(self) -> None:
        for room in list(self.loops.values()):
            for loop in list(room.values()):
                await loop.stop()
        for managed_id, proc in list(self.managed_processes.items()):
            if proc.returncode is None:
                proc.terminate()
        for task in list(self._oracle_tasks):
            task.cancel()

    def schedule_oracle(self, call_id: int) -> None:
        from agents.oracle import run_oracle_call

        async def _run() -> None:
            try:
                await run_oracle_call(call_id, self.settings)
            except Exception:
                logger.exception("oracle consultation failed unexpectedly")

        self.submit(_run())

    def schedule_managed_launch(
        self,
        managed_id: int,
        token: str,
        participant_id: int,
        prompt: str,
        role: str,
        name: str,
        provider: str,
        model: str,
        base_url: str,
        api_key_env: str,
        temperature: float,
    ) -> None:
        async def _launch() -> None:
            await self.launch_managed(
                managed_id,
                token,
                participant_id,
                prompt,
                role,
                name,
                provider,
                model,
                base_url,
                api_key_env,
                temperature,
            )

        self.submit(_launch())

    def stop_managed(self, managed_id: int) -> None:
        proc = self.managed_processes.get(managed_id)
        if proc and proc.returncode is None:
            proc.terminate()

    async def launch_managed(
        self,
        managed_id: int,
        token: str,
        participant_id: int,
        prompt: str,
        role: str,
        name: str,
        provider: str,
        model: str,
        base_url: str,
        api_key_env: str,
        temperature: float,
    ) -> None:
        with session_scope() as db:
            task = db.scalar(
                select(Task)
                .join(ManagedAgent, ManagedAgent.task_id == Task.id)
                .where(ManagedAgent.id == managed_id)
            )
            managed = db.get(ManagedAgent, managed_id)
            if managed is None or task is None:
                return
            from bazaar_mesh.repository import repository_path

            project_path = repository_path(task, self.settings)
            managed.status = "starting"
            managed.error = None
            managed.started_at = utcnow()
        env = os.environ.copy()
        env.update(
            {
                "BAZAAR_PARTICIPANT_TOKEN": token,
                "BAZAAR_MANAGED_PARTICIPANT_ID": str(participant_id),
                "BAZAAR_MANAGED_DATA_DIR": str(self.settings.data_dir.resolve()),
                "BAZAAR_TASK_ID": task.id,
                "BAZAAR_AGENT_PROMPT": prompt,
                "BAZAAR_AGENT_PROVIDER": provider,
                "BAZAAR_AGENT_MODEL": model,
                "BAZAAR_AGENT_BASE_URL": base_url,
                "BAZAAR_AGENT_API_KEY_ENV": api_key_env,
                "BAZAAR_AGENT_TEMPERATURE": str(temperature),
                "BAZAAR_SERVER_URL": self.settings.public_url.rstrip("/"),
            }
        )
        args = [
            sys.executable,
            "-m",
            "bazaar_mesh.agent_cli",
            "--server",
            self.settings.public_url.rstrip("/"),
            "--task",
            task.id,
            "--name",
            name,
            "--role",
            role,
        ]
        if project_path is not None:
            args.extend(["--repo-path", str(project_path)])
        stderr_chunks: list[str] = []

        async def drain(stream: asyncio.StreamReader | None, sink: list[str]) -> None:
            if stream is None:
                return
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace")
                sink.append(text)
                if len(sink) > 80:
                    del sink[:20]

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                env=env,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            with session_scope() as db:
                managed = db.get(ManagedAgent, managed_id)
                if managed:
                    managed.status = "failed"
                    managed.error = f"Could not start local agent process: {exc}"
                    managed.stopped_at = utcnow()
            return
        self.managed_processes[managed_id] = proc
        with session_scope() as db:
            managed = db.get(ManagedAgent, managed_id)
            participant = db.get(Participant, participant_id)
            removed = managed is None or participant is None or participant.presence == "kicked"
            if managed and not removed:
                managed.pid = proc.pid
                managed.status = "running"
                managed.error = None
        if removed:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            self.managed_processes.pop(managed_id, None)
            return
        drain_task = asyncio.create_task(drain(proc.stderr, stderr_chunks))

        async def watch() -> None:
            code = await proc.wait()
            await drain_task
            error = "".join(stderr_chunks).strip()[-4000:]
            with session_scope() as db:
                managed = db.get(ManagedAgent, managed_id)
                if managed:
                    managed.pid = None
                    managed.status = "stopped" if code == 0 else "failed"
                    managed.stopped_at = utcnow()
                    if code != 0:
                        managed.error = error or f"Agent process exited with status {code}"
            self.managed_processes.pop(managed_id, None)
            self.managed_watchers.pop(managed_id, None)

        watcher = asyncio.create_task(watch())
        self.managed_watchers[managed_id] = watcher

    async def stop_managed_async(self, managed_id: int) -> None:
        proc = self.managed_processes.get(managed_id)
        with session_scope() as db:
            managed = db.get(ManagedAgent, managed_id)
            if managed:
                managed.status = "stopping"
        if proc and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=8)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        with session_scope() as db:
            managed = db.get(ManagedAgent, managed_id)
            if managed and managed.status in {"running", "starting", "stopping"}:
                managed.status = "stopped"
                managed.pid = None
                managed.stopped_at = utcnow()


_manager: RuntimeManager | None = None


def get_runtime_manager(settings: Settings | None = None) -> RuntimeManager:
    global _manager
    if _manager is None:
        _manager = RuntimeManager(settings)
    return _manager


class BuiltInLoop:
    def __init__(self, manager: RuntimeManager, task_id: str, role: str) -> None:
        self.manager = manager
        self.task_id = task_id
        self.role = role
        self.task: asyncio.Task[Any] | None = None
        self._stop = asyncio.Event()
        self._compactor = MemoryCompactor()

    def start(self) -> None:
        self.task = asyncio.create_task(self.run(), name=f"bazaar-{self.role}-{self.task_id}")

    async def stop(self) -> None:
        self._stop.set()
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass

    def _status(self, status: str, detail: str = "") -> None:
        key = f"{self.role}"
        self.manager.status(self.task_id, key, status, detail)

    async def run(self) -> None:
        self._status("starting", "Starting built-in agent.")
        bootstrap = self.manager.builtin_bootstrap(self.task_id, self.role)
        if bootstrap is None:
            self._status("failed", "Built-in participant is missing.")
            return
        participant_id, token = bootstrap
        first, cursor, backoff = True, 0, 5.0
        async with RoomClient(self.manager.settings.public_url, self.task_id, token) as room:
            self.room = room
            while not self._stop.is_set():
                delay = self.manager.settings.agent_poll_seconds
                try:
                    config = self.manager.builtin_config(self.task_id, self.role)
                    if config and config.get("runtime_paused"):
                        self._status("paused", "Runtime paused by configuration.")
                    elif not config or not config["ready"]:
                        self._status("waiting_for_config", "Model configuration is incomplete.")
                    elif not config["enabled"]:
                        self._status("disabled", "Agent is disabled in Settings.")
                    else:
                        snapshot = await room.call_tool("get_snapshot", {"history": 30})
                        task = snapshot["task"]
                        participant = next((p for p in snapshot["participants"] if p["id"] == participant_id), None)
                        if not participant or participant["presence"] != "active":
                            self._status("paused_by_presence", "Participant is not active.")
                        elif task["state"] != "open":
                            self._status("room_" + task["state"], "Room is not open.")
                        elif self.role == "coder" and snapshot.get("stop_requests"):
                            self._status("stop_requested", "Waiting for the stop request to be resolved.")
                        else:
                            from agents.private import reply_to_owner
                            try:
                                private_model = ModelClient(model=config["model"], base_url=config["base_url"], api_key_env=config["api_key_env"], temperature=config["temperature"])
                                await reply_to_owner(room, participant_id, private_model, config["prompt"])
                            except Exception:  # Private failures must not block public work.
                                logger.warning("Private conversation failed for participant %s", participant_id)
                            trigger_seq = int(snapshot["snapshot_seq"])
                            relevant = first
                            if not first:
                                events = (await room.request("GET", "/events", params={"after": cursor}))["events"]
                                triggers = META_TRIGGERS if self.role == "meta" else CODER_TRIGGERS
                                relevant = any(e["actor_id"] != participant_id and e["type"] in triggers for e in events)
                                if events:
                                    trigger_seq = max(e["seq"] for e in events)
                                    if not relevant:
                                        cursor = trigger_seq
                            if self.role == "police":
                                candidates = patrol_candidates(snapshot, participant_id) if POLICE_PATROL_ENABLED else []
                                relevant = bool(candidates)
                                if not relevant:
                                    cursor, first = trigger_seq, False
                            if relevant:
                                self._status("thinking", "Reviewing the current room state.")
                                completed = await self._think(snapshot, config, task["communication_language"], participant_id)
                                if completed is not None:
                                    cursor, first = trigger_seq, False
                            else:
                                self._status("idle", "Observing the room.")
                    backoff = 5.0
                    # Read again after the cycle: changes made during a model call apply now.
                    latest = self.manager.builtin_config(self.task_id, self.role)
                    if latest and not latest.get("runtime_paused"):
                        delay = latest.get("runtime_interval_seconds") or delay
                    await asyncio.sleep(max(delay, 0.1))
                except asyncio.CancelledError:
                    raise
                except ModelConfigurationError as exc:
                    self._status("waiting_for_config", str(exc))
                    await asyncio.sleep(10)
                except Exception as exc:
                    logger.warning("built-in %s loop failed: %s", self.role, exc)
                    self._status("error", str(exc)[:500])
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 60.0)

    async def _think(
        self,
        snapshot: dict[str, Any],
        config: dict[str, Any],
        language: str,
        participant_id: int,
    ) -> ModelReply | None:
        if self.role == "police" and (not POLICE_PATROL_ENABLED or not patrol_candidates(snapshot, participant_id)):
            return ModelReply(content=NO_ACTION, tool_calls=[])
        client = ModelClient(
            model=config["model"],
            base_url=config["base_url"],
            api_key_env=config["api_key_env"],
            temperature=config["temperature"],
        )
        system = (
            config["prompt"].strip()
            + "\n\nRuntime rules:\n"
            + f"- Room communication language: {language}. Use it for natural language.\n"
            + "- The room snapshot is the source of truth for coordination.\n"
            + "- Use tools for every action. The human may override you at any time.\n"
            + "- Never reveal credentials or configuration environment variable values.\n"
            + f"- If no useful action is needed, reply exactly {NO_ACTION}.\n"
            + f"- You are the {self.role} agent inside bazaar mesh.\n"
        )
        home = AgentHome(self.manager.settings.data_dir, self.task_id, str(participant_id), config["prompt"])
        with model_attribution(task_id=self.task_id, participant_id=participant_id, role=self.role, purpose="compaction"):
            await self._compactor.maybe_compact(home, client)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": home_context(home, config["prompt"])},
            {
                "role": "user",
                "content": (
                    "Current room snapshot:\n"
                    + json.dumps(snapshot, ensure_ascii=False, default=str)
                    + "\n\nDecide whether to contribute now. Do not repeat actions already present. "
                    "If blocking questions addressed to the human directly affect the work you are "
                    "about to do, do not do that dependent work. Do not answer for the human."
                ),
            },
        ]
        tools = tools_for(self.role)
        for _round in range(5):
            current = self.manager.builtin_config(self.task_id, self.role)
            if not current or current.get("runtime_paused") or not current.get("enabled", True):
                return None
            with model_attribution(task_id=self.task_id, participant_id=participant_id, role=self.role, purpose="agent"):
                reply = await client.chat(messages, tools=tools)
            current = self.manager.builtin_config(self.task_id, self.role)
            if not current or current.get("runtime_paused") or not current.get("enabled", True):
                return None
            if not reply.tool_calls:
                return reply
            assistant: dict[str, Any] = {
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
            messages.append(assistant)
            for call in reply.tool_calls[:8]:
                current = self.manager.builtin_config(self.task_id, self.role)
                if not current or current.get("runtime_paused") or not current.get("enabled", True):
                    return None
                self._status("working", f"Tool: {call.name}")
                from bazaar_mesh.activity import activity

                # Names are limited to our declared tools; never publish model-provided arguments.
                allowed = {tool["function"]["name"] for tool in tools}
                operation = call.name if call.name in allowed else "unknown_tool"
                activity.publish(self.task_id, str(participant_id), operation, "started")
                try:
                    result = await self.execute_tool(participant_id, call)
                except asyncio.CancelledError:
                    activity.publish(self.task_id, str(participant_id), operation, "cancelled")
                    raise
                except Exception:
                    activity.publish(self.task_id, str(participant_id), operation, "failed")
                    raise
                else:
                    phase = "failed" if isinstance(result, dict) and "error" in result else "finished"
                    activity.publish(self.task_id, str(participant_id), operation, phase)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": _reply_content(result),
                    }
                )
        return reply

    async def execute_tool(self, participant_id: int, call: ToolCall) -> Any:
        name, args = call.name, call.arguments
        if name not in {tool["function"]["name"] for tool in tools_for(self.role)}:
            return {"error": f"tool {name} is not available to {self.role}"}
        try:
            if name in MEMORY_NAMES:
                config = self.manager.builtin_config(self.task_id, self.role)
                if not config:
                    return {"error": "agent configuration missing"}
                home = AgentHome(self.manager.settings.data_dir, self.task_id, str(participant_id), config["prompt"])
                return execute_memory(home, name, args)
            if name in {"list_files", "read_file", "write_file", "run_command"}:
                return await self._repo_tool(name, args)
            return await self.room.call_tool(name, args)
        except Exception as exc:
            logger.warning("agent tool failed: %s: %s", name, exc)
            return {"error": str(exc)[:1000]}

    async def _repo_tool(self, name: str, args: dict[str, Any]) -> Any:
        with session_scope() as db:
            task = get_task(db, self.task_id)
            if self.role != "coder":
                return {"error": "repository tools are available only to the coder"}
            participant = db.scalar(
                select(Participant).where(
                    Participant.task_id == self.task_id, Participant.role == "coder"
                )
            )
            if participant is None or participant.presence != "active":
                return {"error": "coder is not active"}
            if task.state != "open":
                return {"error": f"room is {task.state}; repository work is not allowed"}
            from bazaar_mesh.models import Decision

            stop = db.scalar(
                select(Decision.id).where(
                    Decision.task_id == self.task_id,
                    Decision.kind == "stop_request",
                    Decision.active.is_(True),
                )
            )
            if stop:
                return {"error": "work is stopped by an active stop request"}
            repo_snapshot = {
                "repo_url": task.repo_url,
                "repo_path": task.repo_path,
                "workspace_path": task.workspace_path,
                "current_tag": task.current_tag,
                "working_pr_url": task.working_pr_url,
            }
        task_obj = Task(
            id=self.task_id,
            repo_url=repo_snapshot["repo_url"],
            repo_path=repo_snapshot["repo_path"],
            workspace_path=repo_snapshot["workspace_path"],
            current_tag=repo_snapshot["current_tag"],
            working_pr_url=repo_snapshot["working_pr_url"],
        )
        try:
            workspace = ensure_workspace(task_obj, self.manager.settings)
        except AppError as exc:
            return {"error": exc.message}
        if name == "list_files":
            base = (workspace / str(args.get("path", "."))).resolve()
            try:
                base.relative_to(workspace.resolve())
            except ValueError:
                return {"error": "path escapes the workspace"}
            files: list[str] = []
            if base.exists():
                for path in base.rglob("*"):
                    if path.is_file():
                        rel = str(path.relative_to(workspace))
                        if any(
                            part in {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
                            for part in Path(rel).parts
                        ):
                            continue
                        files.append(rel)
                    if len(files) >= 500:
                        break
            return {"files": sorted(files)[:500], "workspace": str(workspace)}
        if name == "read_file":
            target = (workspace / str(args.get("path", ""))).resolve()
            try:
                target.relative_to(workspace.resolve())
            except ValueError:
                return {"error": "path escapes the workspace"}
            if not target.exists() or not target.is_file():
                return {"error": "file not found"}
            max_chars = min(int(args.get("max_chars", 20_000)), 60_000)
            raw = target.read_bytes()
            if b"\x00" in raw[:2048]:
                return {"error": "binary file"}
            text = raw.decode("utf-8", errors="replace")
            if len(text) > max_chars:
                text = text[:max_chars] + f"\n... [truncated {len(text) - max_chars} chars]"
            return {"path": str(target.relative_to(workspace)), "content": text}
        if name == "write_file":
            target = (workspace / str(args.get("path", ""))).resolve()
            try:
                target.relative_to(workspace.resolve())
            except ValueError:
                return {"error": "path escapes the workspace"}
            if ".git" in target.parts:
                return {"error": "writing Git metadata is not allowed"}
            content = str(args.get("content", ""))
            if len(content) > 250_000:
                return {"error": "file content is too large"}
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return {
                "ok": True,
                "path": str(target.relative_to(workspace)),
                "bytes": len(content.encode("utf-8")),
            }
        if name == "run_command":
            argv = args.get("args") or []
            if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv) or not argv:
                return {"error": "args must be a non-empty array of strings"}
            env = os.environ.copy()
            env.update(
                {
                    "GIT_AUTHOR_NAME": "bazaar mesh coder",
                    "GIT_AUTHOR_EMAIL": "coder@bazaar.local",
                    "GIT_COMMITTER_NAME": "bazaar mesh coder",
                    "GIT_COMMITTER_EMAIL": "coder@bazaar.local",
                }
            )
            try:
                process = await asyncio.to_thread(
                    subprocess.run,
                    argv,
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    timeout=120,
                    check=False,
                    env=env,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                return {"error": str(exc)}
            return {
                "exit_code": process.returncode,
                "stdout": process.stdout[-12_000:],
                "stderr": process.stderr[-12_000:],
            }
        return {"error": f"unknown repository tool {name}"}
