"""Bridge between HTTP/agent modules and the process-local runtime manager.

Keeping this in a tiny module avoids importing agent runtime code in the request layer until it
is actually needed.
"""

from __future__ import annotations

from typing import Any

from .models import utcnow


def _manager() -> Any:
    from agents.runtime import get_runtime_manager

    return get_runtime_manager()


def get_runtime_statuses(task_id: str) -> dict[str, dict[str, Any]]:
    return _manager().get_runtimes(task_id)


def running_agent_count(db: Any, task_id: str) -> int:
    """Count live local runtime loops and managed child processes, not presence."""
    from sqlalchemy import select
    from .models import ManagedAgent

    manager = _manager()
    loops = manager.loops.get(task_id, {})
    builtins = sum(1 for loop in loops.values() if loop.task and not loop.task.done())
    ids = set(db.scalars(select(ManagedAgent.id).where(ManagedAgent.task_id == task_id)).all())
    managed = sum(1 for agent_id, proc in list(manager.managed_processes.items())
                  if agent_id in ids and proc.returncode is None)
    return builtins + managed


def schedule_oracle(call_id: int) -> None:
    _manager().schedule_oracle(call_id)


def launch_managed(
    managed_id: int,
    *,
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
    _manager().schedule_managed_launch(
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


async def stop_managed(managed_id: int) -> None:
    await _manager().stop_managed_async(managed_id)


def control_runtime(task_id: str, role: str, action: str) -> dict[str, Any]:
    manager = _manager()
    if action == "start":
        manager.submit(manager.start_role(task_id, role))
        status = "starting"
    elif action == "stop":
        manager.submit(manager.stop_role(task_id, role))
        manager.status(task_id, role, "stopped", "Stopped by the human.")
        status = "stopped"
    elif action == "restart":
        manager.submit(manager.restart_role(task_id, role))
        status = "starting"
    else:
        from .errors import ValidationProblem

        raise ValidationProblem("Runtime action must be start, stop, or restart")
    return {"role": role, "status": status, "updated_at": utcnow().isoformat()}
