from bazaar_mesh.config import get_settings, reset_settings
from bazaar_mesh.agent_cli import _env


def test_canonical_defaults(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("BAZAAR_DATABASE_URL", "BAZAAR_CONFIG", "BAZAAR_SECRET_PEPPER"):
        monkeypatch.delenv(name, raising=False)
    reset_settings()
    try:
        settings = get_settings()
        assert settings.database_url == "sqlite:///./bazaar.db"
        assert settings.secret_pepper == "local-bazaar-mesh"
        assert settings.session_cookie == "bazaar_session"
    finally:
        reset_settings()


def test_canonical_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("BAZAAR_HOST", "canonical")
    monkeypatch.setenv("BAZAAR_SECRET_PEPPER", "secret")
    monkeypatch.setenv("BAZAAR_TASK_KEY", "key")
    reset_settings()
    try:
        assert get_settings().host == "canonical"
        assert get_settings().secret_pepper == "secret"
        assert _env("TASK_KEY") == "key"
    finally:
        reset_settings()
