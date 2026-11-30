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
        ("password", "changeme"),
        ("api_key", "${API_KEY}"),
        ("token_url", "https://example.com/token"),
        ("secret", "secret"),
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
