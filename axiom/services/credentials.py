"""Hard-coded credential heuristics shared by risk scoring and patch detection."""

from __future__ import annotations

import math
import re
from collections import Counter

# `<name> = "<literal>"` where the name looks credential-ish (any language: =, :, :=).
SECRET_ASSIGN = re.compile(
    r"""(?i)\b(?P<name>\w{0,40}(?:password|passwd|pwd|secret|api_?key|token|private_?key|credential)\w{0,40})["']?"""
    r"""\s*(?::=|=|:)\s*[rbu]?(?P<q>["'`])(?P<val>[^"'`\n]{5,})(?P=q)"""
)
# Well-known secret formats: Stripe, OpenAI, GitHub, Slack, AWS, Google, JWT, PEM.
_KNOWN_PREFIX = re.compile(
    r"^(?:sk_|rk_|pk_live_|sk-|ghp_|gho_|ghs_|ghu_|github_pat_|xox[abposr]-|AKIA|ASIA|AIza|eyJ|glpat-|npm_|hf_|dop_v1_|shpat_"
    r"|-----BEGIN)"
)
_PLACEHOLDER = re.compile(
    r"^(?:<.*>|\$\{.*\}|%\(.*\)s|\{\{.*\}\}|x+|\*+|example|dummy|test|"
    r"password|secret|none|null|todo)$",
    re.IGNORECASE,
)
_IDENTIFIER = re.compile(r"^[a-z]+(?:[_.:\-][a-z0-9]+)*$")
_UPPER = re.compile(r"^[A-Z][A-Z0-9_]*$")
_SKIP_LAST = frozenset(
    {
        "header",
        "template",
        "hasher",
        "algorithm",
        "policy",
        "field",
        "format",
        "type",
        "kind",
        "name",
        "error",
        "message",
        "msg",
        "hint",
        "label",
        "placeholder",
        "prompt",
    }
)
_NAME_PARTS = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")
_PATH_LIKE = re.compile(r"^[a-z0-9_.\-]+(?:/[a-z0-9_.\-]+)+/?$")
_FILE_EXT = re.compile(
    r"\.(?:html?|txt|json|ya?ml|xml|j2|jinja2?|tpl|tmpl|md|css|js|png|svg)$", re.I
)
_HTTP_HEADER = re.compile(r"^[Xx]-[\w-]+$")
_PASSWORD_NAME = re.compile(r"password|passwd|pwd", re.IGNORECASE)


def _entropy(value: str) -> float:
    """Shannon entropy in bits per character."""
    counts = Counter(value)
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


# Real-world weak defaults (express-session's "keyboard cat", Flask tutorials, ...): flagged,
# never treated as placeholders, because they ship to production surprisingly often.
_WEAK_DEFAULTS = frozenset(
    {"keyboard cat", "changeme", "change-me", "change me", "secret", "password", "development",
     "supersecret", "super secret", "mysecret", "admin", "123456", "s3cr3t"}
)  # fmt: skip
_PROSE = re.compile(r"[A-Za-z][A-Za-z ,.'!?:-]*")
_SQL = re.compile(
    r"\s*(SELECT\s.+\sFROM|INSERT\s+INTO|UPDATE\s+\S+\s+SET|DELETE\s+FROM)\s", re.I | re.S
)


def looks_like_secret(name: str, value: str) -> bool:
    """True when ``name = value`` plausibly hard-codes a real credential.

    Passwords are often low-entropy, so any non-placeholder literal counts for password names.
    Token/key/secret names need a known secret format or a random-looking value, which skips
    storage keys and identifiers such as ``TOKEN_KEY = "axiom_token"``.
    """
    if _SQL.match(value):  # token_query = "SELECT ... WHERE token = ?"
        return False
    low, nl = value.lower(), name.lower()
    stem = low.rstrip("0123456789")
    if low == nl or (stem != low and stem in nl):  # password_field_name = "password1"
        return False
    parts = _NAME_PARTS.findall(name)
    if parts and parts[-1].lower() in _SKIP_LAST:  # token_kind = "secret"
        return False
    if low in _WEAK_DEFAULTS:
        return True
    if len(value) < 6 or _PLACEHOLDER.match(value):
        return False
    if " " in value and _PROSE.fullmatch(value) and len(value.split()) >= 2:
        return False  # a sentence ("Enter your password"), not a secret
    if value.startswith(("http://", "https://", "/", "./")):
        return False
    if _HTTP_HEADER.match(value) or _FILE_EXT.search(value) or _PATH_LIKE.match(value):
        return False
    if _KNOWN_PREFIX.match(value):
        return True
    if _PASSWORD_NAME.search(name):
        return True
    if _IDENTIFIER.match(value) or (
        _UPPER.match(value) and ("_" in value or (len(value) <= 16 and not re.search(r"\d", value)))
    ):
        return False
    classes = sum(
        bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
    )
    return len(value) >= 12 and classes >= 2 and _entropy(value) >= 3.0


# Every SECRET_ASSIGN match contains one of these (case-insensitively): a free pre-check.
_NAME_HINTS = (
    "password", "passwd", "pwd", "secret", "apikey", "api_key", "token", "private_key",
    "privatekey", "credential",
)  # fmt: skip


def _may_match(text: str) -> bool:
    """False when ``text`` has no credential-like name, so SECRET_ASSIGN cannot match."""
    low = text.lower()
    return any(h in low for h in _NAME_HINTS)


class SecretMatcher:
    """``re.Pattern``-like ``search`` that only matches secret-looking assignments."""

    def search(self, text: str) -> re.Match[str] | None:
        """Return the first credential assignment whose value looks like a real secret."""
        if not _may_match(text):
            return None
        for m in SECRET_ASSIGN.finditer(text):
            if looks_like_secret(m.group("name"), m.group("val")):
                return m
        return None

    def finditer(self, text: str) -> list[re.Match[str]]:
        """All credential assignments whose values look like real secrets."""
        if not _may_match(text):
            return []
        return [
            m
            for m in SECRET_ASSIGN.finditer(text)
            if looks_like_secret(m.group("name"), m.group("val"))
        ]


SECRET_MATCHER = SecretMatcher()
