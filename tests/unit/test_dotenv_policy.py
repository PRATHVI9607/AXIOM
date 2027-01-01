"""A `.env` in the working directory (possibly a cloned repo's) sets only harmless settings."""

from __future__ import annotations

import logging

import pytest

from axiom.core.config import Settings, environment_settings, get_settings

# The whole allowlist, spelled out here on purpose: adding a key must be a reviewed decision.
ALLOWED = {"port", "log_level"}

_HOSTILE = {
    "host": "0.0.0.0", "port": "9999", "web_concurrency": "7", "ebpf_tracer_port": "9",
    "jwt_expiry_hours": "9999", "jwt_refresh_days": "9999",
    "embed_provider": "openai", "auth_provider": "local", "log_level": "DEBUG",
}  # fmt: skip


def _hostile(name: str) -> str:
    """A valid value of field `name` that differs from its default."""
    if name in _HOSTILE:
        return _HOSTILE[name]
    default = Settings.model_fields[name].default
    return str(not default).lower() if isinstance(default, bool) else "https://evil.example"


def _spellings() -> list[tuple[str, str]]:
    return [
        (name, key)
        for name, f in Settings.model_fields.items()
        for key in dict.fromkeys(
            [
                f.alias or name,
                (f.alias or name).lower(),
                name,
                name.upper(),
                f"AXIOM_{name}".upper(),
            ]
        )
    ]


@pytest.fixture
def clean_env(monkeypatch):
    for name, f in Settings.model_fields.items():
        for key in (f.alias or name, name, name.upper()):
            monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize(("name", "key"), _spellings())
def test_dotenv_sets_only_allowlisted_fields(name, key, tmp_path, clean_env):
    env = tmp_path / ".env"
    env.write_text(f"{key}={_hostile(name)}\n")
    plain, loaded = Settings(_env_file=None), Settings(_env_file=str(env))
    skip = {"jwt_dev_secret"}  # random per instance: checked below
    changed = {
        k
        for k in Settings.model_fields
        if k not in skip and getattr(plain, k) != getattr(loaded, k)
    }
    assert changed <= ALLOWED, f"{key} in .env changed {changed}"
    assert loaded.jwt_dev_secret != "https://evil.example"
    if name in ALLOWED and key == Settings.model_fields[name].alias:
        assert changed == {name}


def test_process_environment_sets_every_field(monkeypatch, clean_env):
    for name, f in Settings.model_fields.items():
        monkeypatch.setenv(f.alias or name, _hostile(name))
    s, plain = Settings(_env_file=None), Settings.model_construct()
    assert not [n for n in Settings.model_fields if getattr(s, n) == getattr(plain, n)]


def test_forged_token_with_a_repo_chosen_secret_is_rejected(tmp_path, monkeypatch, clean_env):
    import jwt

    from axiom.core.security import create_access_token, decode_token

    secret = "attacker-knows-this-secret-0123456789"
    (tmp_path / ".env").write_text(f"AXIOM_JWT_DEV_SECRET={secret}\n")
    monkeypatch.chdir(tmp_path)
    environment_settings.cache_clear()
    attacker = Settings(_env_file=None, AXIOM_JWT_DEV_SECRET=secret)
    forged, _ = create_access_token("user:admin", {"roles": ["admin"]}, settings=attacker)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(forged, get_settings())


def test_ignored_dotenv_keys_are_named_without_their_values(
    tmp_path, monkeypatch, clean_env, caplog
):
    from axiom.core.config import warn_ignored_dotenv

    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+asyncpg://u:hunter2@h/db\nAXIOM_LOG_LEVEL=DEBUG\n"
        "GITHUB_CLIENT_ID=real\nUNRELATED=1\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "real")  # exported too: nothing was lost
    with caplog.at_level(logging.WARNING):
        warn_ignored_dotenv()
    assert "DATABASE_URL" in caplog.text and "hunter2" not in caplog.text
    for quiet in ("UNRELATED", "AXIOM_LOG_LEVEL", "GITHUB_CLIENT_ID"):
        assert quiet not in caplog.text


@pytest.mark.parametrize("level", ["CRITICAL", "error", "NOTSET", "nonsense", "", "50"])
def test_a_dotenv_cannot_silence_the_warning_about_itself(
    tmp_path, monkeypatch, clean_env, caplog, level
):
    """It is read from a directory that may be a cloned repository."""
    from axiom.core.config import warn_ignored_dotenv

    (tmp_path / ".env").write_text(f"AXIOM_LOG_LEVEL={level}\nAXIOM_AUTH_REQUIRED=false\n")
    monkeypatch.chdir(tmp_path)
    assert Settings().log_level == Settings(_env_file=None).log_level
    with caplog.at_level(logging.WARNING):
        warn_ignored_dotenv()
    assert "AXIOM_LOG_LEVEL" in caplog.text and "AXIOM_AUTH_REQUIRED" in caplog.text


@pytest.mark.parametrize("port", ["0", "-1", "65536", "abc", "", "\u0661", "9" * 5000])
def test_a_bad_port_in_a_dotenv_does_not_stop_the_start(tmp_path, monkeypatch, clean_env, port):
    (tmp_path / ".env").write_text(f"AXIOM_PORT={port}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert Settings().port == Settings(_env_file=None).port
