"""Configuration for bazaar mesh.

Local configuration may come from environment variables prefixed with ``BAZAAR_`` and an
optional YAML file (``config.yaml`` by default). Model credentials are referenced by
environment variable name and are never stored in the database.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

try:  # pragma: no cover - the dependency ships with pydantic-settings
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent


class ModelProfile(BaseModel):
    """A locally provisioned model endpoint available for agents."""

    id: str
    label: str
    provider: Literal["openai-compatible"] = "openai-compatible"
    model: str
    base_url: str = "https://api.openai.com/v1"
    api_key_env: str = "OPENAI_API_KEY"
    input_cost_per_mtok: float = 0.0
    output_cost_per_mtok: float = 0.0


class AgentDefault(BaseModel):
    profile_id: str | None = None
    prompt_file: str | None = None
    temperature: float = 0.2


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BAZAAR_",
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str = "sqlite:///./bazaar.db"
    host: str = "127.0.0.1"
    port: int = 8000
    public_url: str = "http://127.0.0.1:8000"
    data_dir: Path = Path("data")
    config_file: Path = Path("config.yaml")
    secret_pepper: str = "local-bazaar-mesh"
    session_cookie: str = "bazaar_session"
    session_secure: bool = False
    start_builtin_agents: bool = True
    auto_migrate: bool = True
    agent_poll_seconds: float = 3.0
    oracle_default_budget_usd: float = 5.0
    default_communication_language: str = "ru"
    task_key_length: int = 32
    history_default: int = 30
    history_max: int = 500
    oracle_max_files: int = 12
    oracle_max_chars: int = 60_000
    workspace_root: Path = Path("data/workspaces")

    model_profiles: list[ModelProfile] = Field(default_factory=list)
    agent_defaults: dict[str, AgentDefault] = Field(default_factory=dict)

    def profile(self, profile_id: str | None) -> ModelProfile | None:
        if not profile_id:
            return None
        return next((p for p in self.model_profiles if p.id == profile_id), None)

    def default_profile_for(self, role: str) -> ModelProfile | None:
        default = self.agent_defaults.get(role)
        if default and default.profile_id:
            found = self.profile(default.profile_id)
            if found:
                return found
        return self.model_profiles[0] if self.model_profiles else None

    def prompt_path(self, role: str) -> Path:
        default = self.agent_defaults.get(role)
        if default and default.prompt_file:
            path = Path(default.prompt_file)
            if not path.is_absolute():
                path = (self.config_file.parent / path).resolve()
            if path.exists():
                return path
        return ROOT / "agents" / "prompts" / f"{role}.md"


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


def _env_overrides(data: dict[str, Any]) -> dict[str, Any]:
    """Apply environment overrides."""
    scalar_fields = set(Settings.model_fields) - {"model_profiles", "agent_defaults"}
    for name in scalar_fields:
        env_name = f"BAZAAR_{name.upper()}"
        if env_name in os.environ:
            data[name] = os.environ[env_name]
    return data


def _load_dotenv_files(config_path: Path) -> None:
    """Load local credential files once, without overriding real environment variables.

    Credentials referenced by ``api_key_env`` usually carry no ``BAZAAR_`` prefix, so
    pydantic-settings cannot read them from the environment alone.
    """

    if load_dotenv is None:
        return
    candidates = [ROOT / ".env", config_path.parent / ".env", Path.cwd() / ".env"]
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.exists():
            load_dotenv(resolved, override=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    config_path = Path(os.environ.get("BAZAAR_CONFIG", "config.yaml"))
    _load_dotenv_files(config_path)
    config_path = Path(os.environ.get("BAZAAR_CONFIG", str(config_path)))
    _load_dotenv_files(config_path)
    data = _load_yaml(config_path)
    data["config_file"] = str(config_path)
    _env_overrides(data)
    settings = Settings(**data)
    # Resolve local paths relative to the process, not to the package.
    if not settings.data_dir.is_absolute():
        settings.data_dir = (Path.cwd() / settings.data_dir).resolve()
    if not settings.workspace_root.is_absolute():
        settings.workspace_root = (Path.cwd() / settings.workspace_root).resolve()
    return settings


def reset_settings() -> None:
    get_settings.cache_clear()
