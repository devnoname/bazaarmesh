"""Terminal entry point for an external bazaar mesh agent."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import sys
from pathlib import Path

import yaml

from bazaar_mesh.config import get_settings
from agents.external import ExternalAgentConfig, run_external_agent


def _env(name: str) -> str | None:
    return os.environ.get(f"BAZAAR_{name}")


def _read_prompt(path: str | None, base: Path) -> str:
    if not path:
        return ""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (base / candidate).resolve()
    if not candidate.exists():
        raise SystemExit(f"Prompt file not found: {candidate}")
    return candidate.read_text(encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bazaar-agent",
        description="Join a bazaar mesh room as an ordinary external agent.",
    )
    parser.add_argument("personality", nargs="?", help="Inline personality prompt (highest precedence)")
    parser.add_argument("--config", help="External agent YAML configuration")
    parser.add_argument("--server", help="bazaar mesh server URL")
    parser.add_argument("--task", help="Room task id")
    parser.add_argument("--key", help="Room task key")
    parser.add_argument("--participant-token", help="Previously issued participant token")
    parser.add_argument("--name", help="Agent display name")
    parser.add_argument(
        "--role", help="External specialization (up to 120 characters)"
    )
    parser.add_argument("--prompt", help="Inline personality prompt")
    parser.add_argument("--prompt-file", help="Personality prompt file")
    parser.add_argument("--profile", help="Configured model profile id")
    parser.add_argument("--repo-path", help="Local read-only project copy")
    parser.add_argument("--capabilities", help="Comma-separated informational capabilities")
    parser.add_argument("--poll-seconds", type=float, help="Snapshot polling interval")
    parser.add_argument("--verbose", action="store_true")
    return parser


def load_config(path: str | None) -> tuple[dict, Path]:
    if not path:
        return {}, Path.cwd()
    config_path = Path(path).expanduser().resolve()
    if not config_path.exists():
        raise SystemExit(f"Configuration file not found: {config_path}")
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SystemExit("Configuration must be a YAML mapping")
    section = data.get("external_agent") or data
    if not isinstance(section, dict):
        raise SystemExit("external_agent configuration must be a mapping")
    return section, config_path.parent


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    config, base = load_config(args.config)

    server = (
        args.server
        or _env("SERVER_URL")
        or config.get("server")
        or settings.public_url
    )
    task_id = args.task or _env("TASK_ID") or config.get("task_id")
    if not task_id:
        raise SystemExit("A room task id is required: --task or BAZAAR_TASK_ID")
    task_key = args.key or _env("TASK_KEY") or config.get("task_key")
    participant_token = (
        args.participant_token
        or _env("PARTICIPANT_TOKEN")
        or config.get("participant_token")
    )
    if not task_key and not participant_token:
        raise SystemExit("A task key (--key) or participant token is required")

    name = (
        args.name
        or _env("AGENT_NAME")
        or config.get("name")
        or f"external-{secrets.token_hex(2)}"
    )
    role = (
        args.role
        or _env("AGENT_ROLE")
        or config.get("role")
        or "reviewer"
    )
    if not isinstance(role, str) or not role.strip() or len(role.strip()) > 120:
        raise SystemExit("Role must be between 1 and 120 characters")

    inline = args.personality or args.prompt or _env("AGENT_PROMPT")
    prompt_file = args.prompt_file or config.get("prompt_file")
    if inline:
        prompt = inline
    elif prompt_file:
        prompt = _read_prompt(str(prompt_file), base)
    else:
        default_prompt = settings.prompt_path("external")
        prompt = default_prompt.read_text(encoding="utf-8") if default_prompt.exists() else ""

    profile_id = (
        args.profile
        or _env("MODEL_PROFILE")
        or config.get("model_profile")
        or config.get("profile_id")
    )
    profile = settings.profile(profile_id) if profile_id else settings.default_profile_for("external")
    if profile is None and settings.model_profiles:
        profile = settings.model_profiles[0]

    provider = _env("AGENT_PROVIDER") or (profile.provider if profile else "openai-compatible")
    model = _env("AGENT_MODEL") or (profile.model if profile else "")
    base_url = _env("AGENT_BASE_URL") or (profile.base_url if profile else "")
    api_key_env = (
        _env("AGENT_API_KEY_ENV")
        or (profile.api_key_env if profile else "OPENAI_API_KEY")
    )
    temperature = float(
        _env("AGENT_TEMPERATURE")
        or config.get("temperature")
        or 0.4
    )

    capabilities = args.capabilities.split(",") if args.capabilities else config.get("capabilities") or []
    capabilities = [item.strip() for item in capabilities if str(item).strip()]

    agent_config = ExternalAgentConfig(
        server=server.rstrip("/"),
        task_id=str(task_id),
        task_key=task_key,
        participant_token=participant_token,
        name=str(name),
        role=str(role),
        prompt=str(prompt),
        provider=str(provider),
        model=str(model),
        base_url=str(base_url),
        api_key_env=str(api_key_env),
        temperature=temperature,
        repo_path=args.repo_path or config.get("repo_path"),
        poll_seconds=float(args.poll_seconds or config.get("poll_seconds") or 6),
        capabilities=[str(c) for c in capabilities],
        managed_participant_id=int(_env("MANAGED_PARTICIPANT_ID")) if _env("MANAGED_PARTICIPANT_ID") else None,
        managed_data_dir=_env("MANAGED_DATA_DIR"),
    )
    print(
        f"bazaar-agent: joining {server} room {task_id} as {name} ({role}); "
        f"model={model or 'unconfigured'}",
        file=sys.stderr,
    )
    try:
        asyncio.run(run_external_agent(agent_config, settings))
    except KeyboardInterrupt:
        pass
    except Exception as exc:  # noqa: BLE001
        print(f"bazaar-agent: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
