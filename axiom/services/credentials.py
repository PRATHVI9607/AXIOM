"""Hard-coded credential heuristics shared by risk scoring and patch detection."""

from __future__ import annotations

import math
import re
from collections import Counter

# `<name> = "<literal>"` where the name looks credential-ish (any language: =, :, :=).
SECRET_ASSIGN = re.compile(
    r"""(?i)\b(?P<name>\w*(?:password|passwd|pwd|secret|api_?key|token|private_?key|credential)\w*)"""
    r"""\s*(?::=|=|:)\s*[rbu]?(?P<q>["'`])(?P<val>[^"'`\s]{6,})(?P=q)"""
)
# Well-known secret formats: Stripe, OpenAI, GitHub, Slack, AWS, Google, JWT, PEM.
_KNOWN_PREFIX = re.compile(
    r"^(?:sk_|rk_|pk_live_|sk-|ghp_|gho_|ghs_|ghu_|github_pat_|xox[abposr]-|AKIA|ASIA|AIza|eyJ"
    r"|-----BEGIN)"
)
_PLACEHOLDER = re.compile(
    r"^(?:<.*>|\$\{.*\}|%\(.*\)s|\{\{.*\}\}|x+|\*+|changeme|change-me|example|dummy|test|"
    r"password|secret|none|null|todo)$",
    re.IGNORECASE,
)
_IDENTIFIER = re.compile(r"^[a-z]+(?:[_.:\-][a-z0-9]+)*$|^[A-Z][A-Z0-9_]*$")
_PASSWORD_NAME = re.compile(r"password|passwd|pwd", re.IGNORECASE)


def _entropy(value: str) -> float:
    """Shannon entropy in bits per character."""
    counts = Counter(value)
    n = len(value)
    return -sum(c / n * math.log2(c / n) for c in counts.values())


def looks_like_secret(name: str, value: str) -> bool:
    """True when ``name = value`` plausibly hard-codes a real credential.

    Passwords are often low-entropy, so any non-placeholder literal counts for password names.
    Token/key/secret names need a known secret format or a random-looking value, which skips
    storage keys and identifiers such as ``TOKEN_KEY = "axiom_token"``.
    """
    if len(value) < 6 or value.lower() == name.lower() or _PLACEHOLDER.match(value):
        return False
    if value.startswith(("http://", "https://", "/", "./")):
        return False
    if _KNOWN_PREFIX.match(value):
        return True
    if _PASSWORD_NAME.search(name):
        return True
    if _IDENTIFIER.match(value):
        return False
    classes = sum(
        bool(re.search(p, value)) for p in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[^A-Za-z0-9]")
    )
    return len(value) >= 12 and classes >= 2 and _entropy(value) >= 3.0


class SecretMatcher:
    """``re.Pattern``-like ``search`` that only matches secret-looking assignments."""

    def search(self, text: str) -> re.Match[str] | None:
        """Return the first credential assignment whose value looks like a real secret."""
        for m in SECRET_ASSIGN.finditer(text):
            if looks_like_secret(m.group("name"), m.group("val")):
                return m
        return None

    def finditer(self, text: str) -> list[re.Match[str]]:
        """All credential assignments whose values look like real secrets."""
        return [
            m
            for m in SECRET_ASSIGN.finditer(text)
            if looks_like_secret(m.group("name"), m.group("val"))
        ]


SECRET_MATCHER = SecretMatcher()
