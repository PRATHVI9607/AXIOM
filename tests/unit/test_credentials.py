"""Hard-coded credential heuristic: real secrets flagged, storage keys and placeholders not."""

import pytest

from axiom.services.credentials import SECRET_MATCHER, looks_like_secret
from axiom.services.patch_service import get_patch_generator


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("API_KEY", "sk_live_51HxQe9fakekey000"),
        ("GITHUB_TOKEN", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("aws_secret", "AKIAIOSFODNN7EXAMPLE"),
        ("db_password", "hunter22"),
        ("client_secret", "q8Zt3vR1xLp0Wm7N"),
        ("DB_PASSWORD", "Summer 2024 Rocks"),  # spaces and digits are still a password
        ("ADMIN_PASSWORD", "admin 123 pass"),
    ],
)
def test_real_secrets_flagged(name: str, value: str) -> None:
    assert looks_like_secret(name, value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TOKEN_KEY", "axiom_token"),
        ("PROJECT_TOKEN", "axiom-project"),
        ("token_type", "bearer_token"),
        ("SECRET_NAME", "MY_APP_SECRET"),
        ("password_hint", "Enter your password"),
        ("api_key", "${API_KEY}"),
        ("token_url", "https://example.com/token"),
        ("secret", "secret"),
        ("passwordError", "Password must be 8 to 18 characters"),
        ("PASSWORD_MESSAGE", "Wrong password"),
    ],
)
def test_non_secrets_ignored(name: str, value: str) -> None:
    assert not looks_like_secret(name, value)


def test_matcher_skips_storage_keys_in_ts() -> None:
    assert SECRET_MATCHER.search('const TOKEN_KEY = "axiom_token";') is None
    assert SECRET_MATCHER.search('const apiKey = "sk_live_51HxQe9fakekey000";') is not None


def test_patch_generator_respects_heuristic() -> None:
    gen = get_patch_generator()
    assert not [
        c
        for c in gen.generate('TOKEN_KEY = "axiom_token"\n', file_path="a.py")
        if c.pattern == "hardcoded_credentials"
    ]
    hits = gen.generate('API_KEY = "sk_live_51HxQe9fakekey000"\n', file_path="a.py")
    assert any(c.pattern == "hardcoded_credentials" for c in hits)


def test_lowercase_hex_keys_are_secrets() -> None:
    assert looks_like_secret("api_key", "abcdef123456")
    assert looks_like_secret("token", "9f86d081884c7d659a2feaa0c55ad015")
    assert not looks_like_secret("token_kind", "access_token")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("api_key", "Q7X2P9K4M3N8Z5W1R6T0"),
        ("token", "glpat-abcdefghij1234567890"),
        ("npm_token", "npm_abcdefghijklmnop"),
        ("x", "hf_abcdefghijklmnop"),
        ("secret", "shpat_0123456789abcdef"),
    ],
)
def test_more_real_secrets(name: str, value: str) -> None:
    assert looks_like_secret(name, value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CSRF_TOKEN_HEADER", "X-CSRF-Token"),
        ("password_reset_template", "emails/reset.html"),
        ("PWD_HASHER", "argon2id"),
        ("password", "X-Auth-Password"),
        ("password", "emails/reset"),
    ],
)
def test_more_non_secrets(name: str, value: str) -> None:
    assert not looks_like_secret(name, value)


def test_quoted_keys_in_json_and_js_objects() -> None:
    assert SECRET_MATCHER.search('{"api_key": "sk_live_51HxQe9fakekey000"}') is not None
    assert SECRET_MATCHER.search("{'token': 'ghp_abcdefghijklmnopqrstuvwxyz0123'}") is not None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("secret", "keyboard cat"),  # express-session's famous default
        ("SECRET_KEY_HMAC", "secret"),
        ("password", "changeme"),
        ("secret_key", r"F12Zr47j\3yX R~X@H!jmM]Lwf/,?KT"),  # random key containing a space
    ],
)
def test_weak_defaults_and_spaced_keys_flagged(name: str, value: str) -> None:
    assert looks_like_secret(name, value)


def test_subscript_and_attribute_targets_and_js_objects() -> None:
    gen = get_patch_generator()
    src = (
        "app.config['SECRET_KEY_HMAC_2'] = 'am0r3C0mpl3xK3y'\n"
        "app.secret_key = 'F12Zr47j3yXR~X@H!jmM]Lwf/,?KT'\n"
    )
    lines = {
        c.line for c in gen.generate(src, file_path="a.py") if c.pattern == "hardcoded_credentials"
    }
    assert lines == {1, 2}
    assert SECRET_MATCHER.search("app.use(session({ secret: 'keyboard cat' }))") is not None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PASSWORD_FIELD", "password"),
        ("TOKEN_TYPE", "default"),
        ("token_kind", "secret"),
        ("password_field_name", "password1"),
    ],
)
def test_name_echo_values_not_flagged(name: str, value: str) -> None:
    assert not looks_like_secret(name, value)


def test_five_char_admin_default_flagged() -> None:
    assert SECRET_MATCHER.search('DB_PASSWORD = "admin"')
