"""Unit tests for JWT, API-key hashing, and password helpers (PRD §7.13, §12.1)."""

from datetime import UTC

import jwt
import pytest

from axiom.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_api_key,
    hash_api_key,
    hash_password,
    verify_password,
)


def test_access_token_roundtrip():
    token, expires_in = create_access_token("user:1", {"username": "u", "roles": ["admin"]})
    payload = decode_token(token)
    assert payload["sub"] == "user:1"
    assert payload["type"] == "access"
    assert payload["roles"] == ["admin"]
    assert expires_in > 0


def test_refresh_token_typed():
    payload = decode_token(create_refresh_token("user:2"))
    assert payload["type"] == "refresh"


def test_expired_token_rejected():
    from datetime import datetime, timedelta

    from axiom.core.config import get_settings

    s = get_settings()
    past = datetime.now(UTC) - timedelta(hours=1)
    token = jwt.encode(
        {"sub": "x", "type": "access", "exp": past}, s.jwt_dev_secret, algorithm=s.jwt_algorithm
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token)


def test_tampered_token_rejected():
    token, _ = create_access_token("user:1")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token + "tamper")


def test_api_key_hash_stable_and_prefixed():
    raw, h = generate_api_key()
    assert raw.startswith("axk_")
    assert h == hash_api_key(raw)
    assert len(h) == 64  # sha256 hex


def test_password_hash_verify():
    h = hash_password("s3cret")
    assert h != "s3cret"
    assert verify_password("s3cret", h)
    assert not verify_password("wrong", h)


# ── startup validation / PEM handling ────────────────────
def _rsa_pair() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    pub = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return priv, pub


def _settings(**kw):
    from axiom.core.config import Settings

    # conftest sets these for TestClient
    kw.setdefault("AXIOM_ALLOW_INSECURE", False)
    kw.setdefault("AXIOM_AUTH_REQUIRED", False)
    kw.setdefault("AXIOM_ALLOWED_HOSTS", "localhost")
    return Settings(_env_file=None, **kw)


def test_validate_startup_matrix():
    from axiom.core.security import validate_startup

    priv, pub = _rsa_pair()
    validate_startup(_settings(), "127.0.0.1")  # auth off on loopback is fine
    validate_startup(_settings(), "::1")
    validate_startup(_settings(), "localhost")
    with pytest.raises(RuntimeError, match="non-loopback"):
        validate_startup(_settings(), "0.0.0.0")
    with pytest.raises(RuntimeError, match="RS256"):
        validate_startup(_settings(AXIOM_AUTH_REQUIRED=True), "0.0.0.0")  # no keys
    validate_startup(
        _settings(
            AXIOM_AUTH_REQUIRED=True,
            AXIOM_ALLOWED_ROOTS="/srv",
            AXIOM_JWT_PRIVATE_KEY=priv,
            AXIOM_JWT_PUBLIC_KEY=pub,
        ),
        "0.0.0.0",
    )
    validate_startup(_settings(AXIOM_ALLOW_INSECURE=True), "0.0.0.0")


def test_validate_startup_single_or_bad_key():
    from axiom.core.security import validate_startup

    priv, pub = _rsa_pair()
    with pytest.raises(RuntimeError, match="Only one"):
        validate_startup(_settings(AXIOM_JWT_PRIVATE_KEY=priv), "127.0.0.1")
    with pytest.raises(RuntimeError, match="Invalid RS256"):
        validate_startup(
            _settings(AXIOM_JWT_PRIVATE_KEY="junk", AXIOM_JWT_PUBLIC_KEY=pub), "127.0.0.1"
        )
    with pytest.raises(RuntimeError, match="Cannot read"):
        validate_startup(
            _settings(AXIOM_JWT_PRIVATE_KEY_PATH="/nope/x.pem", AXIOM_JWT_PUBLIC_KEY=pub),
            "127.0.0.1",
        )


def test_pem_with_literal_newlines_and_files(tmp_path):
    from axiom.core.security import validate_startup

    priv, pub = _rsa_pair()
    escaped = _settings(
        AXIOM_JWT_PRIVATE_KEY=priv.strip().replace("\n", "\\n"),
        AXIOM_JWT_PUBLIC_KEY=pub.strip().replace("\n", "\\n"),
    )
    assert "\n" not in escaped.jwt_private_key  # env value is a single escaped line
    validate_startup(escaped, "127.0.0.1")
    token, _ = create_access_token("user:1", settings=escaped)
    assert decode_token(token, escaped)["sub"] == "user:1"
    assert jwt.get_unverified_header(token)["alg"] == "RS256"

    (tmp_path / "k.pem").write_text(priv)
    (tmp_path / "k.pub").write_text(pub)
    from_files = _settings(
        AXIOM_JWT_PRIVATE_KEY_PATH=str(tmp_path / "k.pem"),
        AXIOM_JWT_PUBLIC_KEY_PATH=str(tmp_path / "k.pub"),
    )
    validate_startup(from_files, "127.0.0.1")
    assert decode_token(create_access_token("user:2", settings=from_files)[0], from_files)


def test_dev_secret_is_random_per_settings_instance(monkeypatch):
    monkeypatch.delenv("AXIOM_JWT_DEV_SECRET")
    assert _settings().jwt_dev_secret != _settings().jwt_dev_secret
    assert len(_settings().jwt_dev_secret) >= 48


def test_decode_token_type_enforced():
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(create_refresh_token("user:1"), token_type="access")


def test_validate_startup_requires_allowed_roots_when_public():
    from axiom.core.security import validate_startup

    priv, pub = _rsa_pair()
    kw = dict(AXIOM_AUTH_REQUIRED=True, AXIOM_JWT_PRIVATE_KEY=priv, AXIOM_JWT_PUBLIC_KEY=pub)
    with pytest.raises(RuntimeError, match="ALLOWED_ROOTS"):
        validate_startup(_settings(**kw), "0.0.0.0")
    validate_startup(_settings(AXIOM_ALLOWED_ROOTS="/srv", **kw), "0.0.0.0")


@pytest.mark.asyncio
async def test_bind_guard_blocks_public_listen_without_auth(monkeypatch):
    from axiom.core.config import environment_settings
    from axiom.core.security import BindGuardMiddleware

    monkeypatch.delenv("AXIOM_ALLOW_INSECURE")
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "false")
    environment_settings.cache_clear()
    sent: list[dict] = []

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(msg):
        sent.append(msg)

    guard = BindGuardMiddleware(inner)
    await guard({"type": "http", "server": ("0.0.0.0", 8000)}, None, send)
    assert sent[0]["status"] == 503
    sent.clear()
    await guard({"type": "http", "server": ("127.0.0.1", 8000)}, None, send)
    assert sent[0]["status"] == 200
    # Auth on but no allowed roots / RS256: still refused, and the reason is explained.
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "true")
    environment_settings.cache_clear()
    sent.clear()
    await guard({"type": "http", "server": ("0.0.0.0", 8000)}, None, send)
    assert sent[0]["status"] == 503
    assert b"AXIOM_ALLOWED_ROOTS" in sent[1]["body"] and b"RS256" in sent[1]["body"]
    monkeypatch.setenv("AXIOM_ALLOWED_ROOTS", "/srv")
    monkeypatch.setenv("AXIOM_JWT_PRIVATE_KEY", "x")
    monkeypatch.setenv("AXIOM_JWT_PUBLIC_KEY", "y")
    environment_settings.cache_clear()
    sent.clear()
    await guard({"type": "http", "server": ("0.0.0.0", 8000)}, None, send)
    assert sent[0]["status"] == 200
    monkeypatch.delenv("AXIOM_ALLOWED_ROOTS")
    monkeypatch.setenv("AXIOM_ALLOW_INSECURE", "true")
    environment_settings.cache_clear()
    sent.clear()
    await guard({"type": "http", "server": ("0.0.0.0", 8000)}, None, send)
    assert sent[0]["status"] == 200
    environment_settings.cache_clear()


def test_dotenv_cannot_set_security_keys(tmp_path, monkeypatch):
    """A cloned repo's .env must not open the API; ordinary keys and the real env still work."""
    from axiom.core.config import Settings

    env = tmp_path / ".env"
    env.write_text(
        "AXIOM_HOST=0.0.0.0\nAXIOM_ALLOW_INSECURE=true\nAXIOM_ALLOWED_HOSTS=*\n"
        "AXIOM_ALLOWED_ROOTS=/\nAXIOM_AUTH_REQUIRED=false\nAXIOM_JWT_PRIVATE_KEY_PATH=/x\n"
        "AXIOM_LOG_LEVEL=DEBUG\n"
    )
    for k in ("AXIOM_HOST", "AXIOM_ALLOW_INSECURE", "AXIOM_ALLOWED_HOSTS", "AXIOM_ALLOWED_ROOTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AXIOM_AUTH_REQUIRED", "true")
    s = Settings(_env_file=str(env))
    assert s.host == "127.0.0.1" and not s.allow_insecure and s.allowed_roots == ""
    assert s.allowed_hosts != "*" and s.jwt_private_key_path == "" and s.auth_required
    assert s.log_level == "DEBUG"  # ordinary keys still load from .env
    monkeypatch.setenv("AXIOM_HOST", "10.0.0.5")
    assert Settings(_env_file=str(env)).host == "10.0.0.5"  # real env wins
