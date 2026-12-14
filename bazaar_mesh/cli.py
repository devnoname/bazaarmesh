"""Command line entry point for bazaar mesh."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .config import ROOT, get_settings, reset_settings


def _serve(args: argparse.Namespace) -> int:
    if args.database_url:
        os.environ["BAZAAR_DATABASE_URL"] = args.database_url
    if args.host:
        os.environ["BAZAAR_HOST"] = args.host
    if args.port:
        os.environ["BAZAAR_PORT"] = str(args.port)
    if args.no_agents:
        os.environ["BAZAAR_START_BUILTIN_AGENTS"] = "false"
    if args.no_migrate:
        os.environ["BAZAAR_AUTO_MIGRATE"] = "false"
    if args.config:
        os.environ["BAZAAR_CONFIG"] = str(args.config)
    reset_settings()
    settings = get_settings()

    import uvicorn

    if args.reload:
        uvicorn.run(
            "bazaar_mesh.main:app",
            host=args.host or settings.host,
            port=args.port or settings.port,
            reload=True,
        )
        return 0
    from .main import app

    uvicorn.run(app, host=args.host or settings.host, port=args.port or settings.port)
    return 0


def _init(args: argparse.Namespace) -> int:
    path = Path(args.config or os.environ.get("BAZAAR_CONFIG", "config.yaml")).expanduser()
    if path.exists() and not args.force:
        print(f"Config already exists: {path}. Use --force to replace it.")
        return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        """# bazaar mesh local configuration.
# Environment variables with the BAZAAR_ prefix override scalar values.
# Credentials are read from the named environment variable; they are never stored here.

# database_url: sqlite:///./bazaar.db
host: 127.0.0.1
port: 8000
public_url: http://127.0.0.1:8000
data_dir: data
start_builtin_agents: true

model_profiles:
  - id: local
    label: Local OpenAI-compatible
    provider: openai-compatible
    model: your-model
    base_url: http://127.0.0.1:11434/v1
    api_key_env: LOCAL_MODEL_KEY

agent_defaults:
  meta:
    profile_id: local
    temperature: 0.2
  coder:
    profile_id: local
    temperature: 0.2
  oracle:
    profile_id: local
    temperature: 0.1
""",
        encoding="utf-8",
    )
    print(f"Wrote {path}")
    print("Set the environment variable named by api_key_env, then run: bazaar serve")
    return 0


def _version(_: argparse.Namespace) -> int:
    from . import __version__

    print(f"bazaar mesh {__version__}")
    return 0


def _doctor(_: argparse.Namespace) -> int:
    settings = get_settings()
    print(f"root: {ROOT}")
    print(f"config: {settings.config_file}")
    print(f"database: {settings.database_url}")
    print(f"listen: {settings.host}:{settings.port}")
    print(f"built-in agents: {'on' if settings.start_builtin_agents else 'off'}")
    print(f"profiles: {len(settings.model_profiles)}")
    for profile in settings.model_profiles:
        configured = bool(os.environ.get(profile.api_key_env)) or profile.base_url.startswith(
            ("http://127.0.0.1", "http://localhost")
        )
        state = "ready" if configured else f"missing ${profile.api_key_env}"
        print(f"  - {profile.id}: {profile.model} ({state})")
    prompts = [settings.prompt_path(role) for role in ("meta", "coder", "police", "renegade", "grey_cardinal", "oracle", "external")]
    for prompt in prompts:
        print(f"  prompt: {prompt} {'ok' if prompt.exists() else 'MISSING'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bazaar",
        description="Local-first coordination room for autonomous AI agents and one human.",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser("serve", help="run the control room and MCP server")
    serve.add_argument("--host", default=None, help="bind host (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=None, help="bind port (default 8000)")
    serve.add_argument("--database-url", default=None, help="SQLAlchemy database URL")
    serve.add_argument("--config", default=None, help="path to config.yaml")
    serve.add_argument("--reload", action="store_true", help="reload on source changes")
    serve.add_argument("--no-agents", action="store_true", help="do not start built-in agents")
    serve.add_argument("--no-migrate", action="store_true", help="skip startup migrations")
    serve.set_defaults(func=_serve)

    init = subparsers.add_parser("init", help="write a starter config.yaml")
    init.add_argument("--config", default=None, help="path to config.yaml")
    init.add_argument("--force", action="store_true", help="replace an existing config")
    init.set_defaults(func=_init)

    doctor = subparsers.add_parser("doctor", help="show local configuration and readiness")
    doctor.set_defaults(func=_doctor)

    version = subparsers.add_parser("version", help="print the version")
    version.set_defaults(func=_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "version", False):
        return _version(args)
    if not getattr(args, "func", None):
        args = parser.parse_args(["serve"])
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
