"""Central application settings loaded from environment / .env (pydantic-settings)."""

from __future__ import annotations

import logging
import os
import secrets
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from dotenv import dotenv_values
from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# Security-sensitive settings come only from the real process environment: a cloned repo's
# `.env` in the cwd must not be able to open the API (bind, auth, hosts, roots, JWT keys).
_ENV_ONLY = frozenset(
    {
        "host",
        "allow_insecure",
        "allowed_hosts",
        "allowed_roots",
        "typescript",  # "project" runs the analysed repo's code
        "axiom_typescript",
        "auth_required",
        "jwt_private_key",
        "jwt_public_key",
        "jwt_private_key_path",
        "jwt_public_key_path",
        "axiom_host",
        "axiom_allow_insecure",
        "axiom_allowed_hosts",
        "axiom_allowed_roots",
        "axiom_auth_required",
        "axiom_jwt_private_key",
        "axiom_jwt_public_key",
        "axiom_jwt_private_key_path",
        "axiom_jwt_public_key_path",
        # Locates the tracer token file, so a repo `.env` must not redirect it.
        "xdg_data_home",
        # Who the API talks to as its tracer, and the secret: a `.env` must pick neither.
        "ebpf_tracer_host",
        "ebpf_tracer_port",
        "ebpf_token",
        "axiom_ebpf_tracer_host",
        "axiom_ebpf_tracer_port",
        "axiom_ebpf_token",
    }
)


class Settings(BaseSettings):
    """All AXIOM configuration. Access via `get_settings()`, never `os.environ`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[Any, ...]:
        """Default source order, but the dotenv source never supplies security-sensitive keys."""

        def dotenv_safe() -> dict[str, Any]:
            return {k: v for k, v in dotenv_settings().items() if k.lower() not in _ENV_ONLY}

        return (init_settings, env_settings, dotenv_safe, file_secret_settings)

    # Optional analysis extensions, all off by default so scores stay byte-identical.
    cross_file_taint: bool = Field(default=False, alias="AXIOM_CROSS_FILE_TAINT")
    # boosted JS/TS call graph: a `typescript` package directory, or "project" (trusted repos)
    typescript: str = Field(default="", alias="AXIOM_TYPESCRIPT")
    llm_patches: bool = Field(default=False, alias="AXIOM_LLM_PATCHES")
    llm_patch_model: str = Field(default="qwen2.5-coder:7b", alias="AXIOM_LLM_PATCH_MODEL")
    property_checks: bool = Field(default=False, alias="AXIOM_PROPERTY_CHECKS")

    # ── Database ─────────────────────────────────────────
    database_url: str = Field(
        default="sqlite+aiosqlite:///./.axiom/axiom.db",
        alias="DATABASE_URL",
    )
    # Read by uvicorn itself for its worker count; >1 is refused on SQLite.
    web_concurrency: int = Field(default=1, alias="WEB_CONCURRENCY")

    # ── ChromaDB ─────────────────────────────────────────
    chroma_url: str = Field(default="http://localhost:8001", alias="CHROMA_URL")

    # ── Embedding ────────────────────────────────────────
    embed_provider: Literal["ollama", "openai", "local"] = Field(
        default="ollama", alias="AXIOM_EMBED_PROVIDER"
    )
    ollama_url: str = Field(default="http://localhost:11434", alias="AXIOM_OLLAMA_URL")
    ollama_model: str = Field(default="qwen3-embedding:0.6b", alias="AXIOM_OLLAMA_MODEL")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")

    # ── Auth ─────────────────────────────────────────────
    jwt_private_key: str = Field(default="", alias="AXIOM_JWT_PRIVATE_KEY")
    jwt_public_key: str = Field(default="", alias="AXIOM_JWT_PUBLIC_KEY")
    jwt_private_key_path: str = Field(default="", alias="AXIOM_JWT_PRIVATE_KEY_PATH")
    jwt_public_key_path: str = Field(default="", alias="AXIOM_JWT_PUBLIC_KEY_PATH")
    # HS256 dev fallback: random per process unless explicitly set (tokens die on restart).
    jwt_dev_secret: str = Field(
        default_factory=lambda: secrets.token_urlsafe(48), alias="AXIOM_JWT_DEV_SECRET"
    )
    jwt_expiry_hours: int = 24
    jwt_refresh_days: int = 7
    github_client_id: str = Field(default="", alias="GITHUB_CLIENT_ID")
    github_client_secret: str = Field(default="", alias="GITHUB_CLIENT_SECRET")
    auth_provider: Literal["github", "local"] = Field(default="github", alias="AXIOM_AUTH_PROVIDER")
    # Auth may be OFF only while bound to loopback (see security.validate_startup).
    auth_required: bool = Field(default=False, alias="AXIOM_AUTH_REQUIRED")
    # Escape hatch: allow a non-loopback bind without auth/RS256. Never for production.
    allow_insecure: bool = Field(default=False, alias="AXIOM_ALLOW_INSECURE")
    # Comma-separated absolute directories projects must live under (empty = any).
    # `{user}` expands to the user id (users.id), confining each user to their own subtree.
    allowed_roots: str = Field(default="", alias="AXIOM_ALLOWED_ROOTS")

    # GitHub sign-up allowlists (comma-separated logins / orgs). Empty on a non-loopback
    # server means no new sign-ups; existing users can still log in.
    github_allowed_users: str = Field(default="", alias="AXIOM_GITHUB_ALLOWED_USERS")
    github_allowed_orgs: str = Field(default="", alias="AXIOM_GITHUB_ALLOWED_ORGS")
    # Accepted Host headers (DNS-rebinding defence); the base_url host is always added.
    allowed_hosts: str = Field(default="localhost,127.0.0.1,[::1],::1", alias="AXIOM_ALLOWED_HOSTS")

    # ── Server bind ──────────────────────────────────────
    host: str = Field(default="127.0.0.1", alias="AXIOM_HOST")
    port: int = Field(default=8000, alias="AXIOM_PORT")

    # ── eBPF ─────────────────────────────────────────────
    ebpf_enabled: bool = Field(default=True, alias="AXIOM_EBPF_ENABLED")
    # Address of the privileged tracer daemon (runs in WSL/Linux). The API is a
    # client to this over localhost; WSL2 forwards localhost to Windows.
    ebpf_tracer_host: str = Field(default="127.0.0.1", alias="AXIOM_EBPF_TRACER_HOST")
    ebpf_tracer_port: int = Field(default=8770, alias="AXIOM_EBPF_TRACER_PORT")
    # Shared secret the tracer daemon requires before streaming syscall events.
    ebpf_token: str = Field(default="", alias="AXIOM_EBPF_TOKEN")
    xdg_data_home: str = Field(default="", alias="XDG_DATA_HOME")
    xdg_cache_home: str = Field(default="", alias="XDG_CACHE_HOME")
    # Scan cache for `axiom check|insights` (default: <project>/.axiom/cache).
    cache_dir: str = Field(default="", alias="AXIOM_CACHE_DIR")

    # ── Deployment ───────────────────────────────────────
    base_url: str = Field(default="http://localhost:8000", alias="AXIOM_BASE_URL")
    frontend_url: str = Field(default="http://localhost:3000", alias="AXIOM_FRONTEND_URL")
    log_level: str = Field(default="INFO", alias="AXIOM_LOG_LEVEL")
    air_gapped: bool = Field(default=False, alias="AXIOM_AIR_GAPPED")

    # ── Derived / computed properties ────────────────────
    @staticmethod
    def _pem(value: str, path: str) -> str:
        """Resolve a PEM from a file path or an env value with literal "\\n" escapes."""
        if path.strip():
            return Path(path).expanduser().read_text(encoding="utf-8").strip()
        return value.replace("\\n", "\n").strip()

    @property
    def private_pem(self) -> str:
        """RS256 private key PEM ('' if unset). Raises OSError if the file is unreadable."""
        return self._pem(self.jwt_private_key, self.jwt_private_key_path)

    @property
    def public_pem(self) -> str:
        """RS256 public key PEM ('' if unset). Raises OSError if the file is unreadable."""
        return self._pem(self.jwt_public_key, self.jwt_public_key_path)

    @property
    def use_rs256(self) -> bool:
        """True when both RS256 keys are configured; otherwise HS256 dev fallback."""
        return bool(
            (self.jwt_private_key.strip() or self.jwt_private_key_path.strip())
            and (self.jwt_public_key.strip() or self.jwt_public_key_path.strip())
        )

    @property
    def jwt_algorithm(self) -> str:
        return "RS256" if self.use_rs256 else "HS256"

    @staticmethod
    def _csv(value: str) -> list[str]:
        return [v.strip() for v in value.split(",") if v.strip()]

    @property
    def github_users(self) -> list[str]:
        """Lower-cased allowed GitHub logins."""
        return [v.lower() for v in self._csv(self.github_allowed_users)]

    @property
    def github_orgs(self) -> list[str]:
        """Lower-cased allowed GitHub orgs."""
        return [v.lower() for v in self._csv(self.github_allowed_orgs)]

    @property
    def host_list(self) -> list[str]:
        """Allowed Host header values (without port), incl. the base_url host."""
        hosts = self._csv(self.allowed_hosts)
        base = urlparse(self.base_url).hostname
        if base and base not in hosts:
            hosts.append(base)
        return hosts

    @property
    def cors_origins(self) -> list[str]:
        """Origins allowed for CORS and WebSocket handshakes."""
        return sorted(
            {
                self.frontend_url,
                "http://localhost:3000",
                "http://localhost:5173",
                "http://127.0.0.1:3000",
                "http://127.0.0.1:5173",
            }
        )

    @property
    def allowed_root_list(self) -> list[Path]:
        """Resolved allowed project roots (empty = unrestricted)."""
        return [
            Path(p.strip()).expanduser().resolve()
            for p in self.allowed_roots.split(",")
            if p.strip()
        ]

    def allowed_roots_for(self, user_id: str | None) -> list[Path] | None:
        """Allowed project roots of one user (`{user}` = the user's id); None = unrestricted.

        The id is used because it is unique and never changes; usernames are neither. No owner
        (`user_id` None) means no `{user}` root.
        """
        entries = [p.strip() for p in self.allowed_roots.split(",") if p.strip()]
        if not entries:
            return None
        return [
            Path(e.replace("{user}", user_id or "")).expanduser().resolve()
            for e in entries
            if user_id or "{user}" not in e
        ]

    @property
    def ebpf_token_file(self) -> Path:
        """Per-user tracer token file written by `axiom trace`."""
        base = Path(self.xdg_data_home)
        if not base.is_absolute():  # XDG: unset or relative means the default
            base = Path.home() / ".local" / "share"
        return base / "axiom" / "ebpf.tok"

    @property
    def embed_cache_path(self) -> Path:
        """Embedding cache: $AXIOM_CACHE_DIR/embed, else the user's cache directory.

        Never inside a project: the server must not write into a tenant's tree.
        """
        if self.cache_dir:
            return Path(self.cache_dir) / "embed"
        base = Path(self.xdg_cache_home)
        if not base.is_absolute():
            base = Path.home() / ".cache"
        return base / "axiom" / "embed"

    @property
    def tracer_token(self) -> str:
        """`AXIOM_EBPF_TOKEN`, else the token file ('' if neither). Reads disk."""
        if self.ebpf_token:
            return self.ebpf_token
        try:
            return self.ebpf_token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""

    @property
    def ebpf_native(self) -> bool:
        """True when the API process itself runs on Linux and can load probes directly."""
        return self.ebpf_enabled and sys.platform.startswith("linux")

    @property
    def ebpf_available(self) -> bool:
        """eBPF is available either natively (Linux API) or via the WSL tracer daemon.

        On Windows the API reaches a real Linux kernel through the tracer running
        in WSL, so eBPF is considered available whenever tracing is enabled.
        """
        return self.ebpf_enabled


# Settings of removed features: still accepted (unknown keys are ignored), but not silently.
_REMOVED = {"AXIOM_GNN_WEIGHTS": "the GNN was removed (see eval/cve/README.md)"}


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings singleton."""
    configured = {name.upper() for name in [*os.environ, *dotenv_values(".env")]}
    for name, why in _REMOVED.items():
        if name in configured:
            logging.getLogger(__name__).warning("%s is ignored: %s", name, why)
    return Settings()


def configure_logging(level: str, force: bool = False) -> None:
    """Server logging. `force` replaces handlers already set up, e.g. by the CLI entry point."""
    logging.basicConfig(
        level=level.upper(), format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", force=force
    )
