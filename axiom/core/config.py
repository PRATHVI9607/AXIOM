"""Central application settings loaded from environment / .env (pydantic-settings)."""

from __future__ import annotations

import logging
import os
import secrets
import sys
from collections.abc import Iterator
from contextlib import contextmanager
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

# A `.env` in the working directory may belong to a cloned repository, so it is untrusted: it sets
# only the fields named here. Everything else comes from the real process environment.
_DOTENV_FIELDS = frozenset({"port", "log_level"})


def _dotenv_may_set(field: str, value: str | None) -> bool:
    """Whether `./.env` may give `field` this value: no level that hides the warning about the
    file itself, and nothing that stops the server from starting."""
    if field == "log_level":
        return str(value).upper() in {"DEBUG", "INFO", "WARNING"}
    return (
        field == "port"
        and str(value).isascii()
        and str(value).isdigit()
        and (0 < int(str(value)[:6]) < 65536)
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
        """Default source order, but dotenv supplies only `_DOTENV_FIELDS`."""

        def dotenv_safe() -> dict[str, Any]:
            allowed = {str(settings_cls.model_fields[f].alias).lower(): f for f in _DOTENV_FIELDS}
            return {
                k: v
                for k, v in dotenv_settings().items()
                if k.lower() in allowed and _dotenv_may_set(allowed[k.lower()], v)
            }

        return (init_settings, env_settings, dotenv_safe, file_secret_settings)

    # Optional analysis extensions, all off by default so scores stay byte-identical.
    cross_file_taint: bool = Field(default=False, alias="AXIOM_CROSS_FILE_TAINT")
    llm_patches: bool = Field(default=False, alias="AXIOM_LLM_PATCHES")
    llm_patch_model: str = Field(default="qwen2.5-coder:7b", alias="AXIOM_LLM_PATCH_MODEL")
    property_checks: bool = Field(default=False, alias="AXIOM_PROPERTY_CHECKS")
    # The tests `POST /analyze/break` runs, e.g. ".venv/bin/pytest -q". Empty: refused. Only the
    # owner of the server may choose it: a command from a request would be remote code execution.
    test_command: str = Field(default="", alias="AXIOM_TEST_COMMAND")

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

    # GitHub sign-up allowlists (comma-separated logins / orgs). Both empty means no new
    # sign-ups unless `open_signup`; existing and invited users can still log in.
    github_allowed_users: str = Field(default="", alias="AXIOM_GITHUB_ALLOWED_USERS")
    github_allowed_orgs: str = Field(default="", alias="AXIOM_GITHUB_ALLOWED_ORGS")
    # Let anyone with a GitHub account sign up.
    open_signup: bool = Field(default=False, alias="AXIOM_OPEN_SIGNUP")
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


def warn_ignored_dotenv() -> None:
    """Name the settings that `./.env` tries to set but may not; their values are never logged."""
    known = {(f.alias or name).upper(): name for name, f in Settings.model_fields.items()}
    exported = {name.upper() for name in os.environ}
    written = {k.upper(): v for k, v in dotenv_values(".env").items()}
    ignored = sorted(
        key
        for key, value in written.items()
        if key in known and key not in exported and not _dotenv_may_set(known[key], value)
    )
    if ignored:
        logging.getLogger(__name__).warning(
            "./.env may not set %s (to that value): ignored. If the file is yours, export it "
            "first: "
            "set -a; . ./.env; set +a",
            ", ".join(ignored),
        )


_running: list[Settings | None] = []  # of the apps being served; None: the environment's


@contextmanager
def process_settings(own: Settings | None) -> Iterator[None]:
    """Make `get_settings()` answer `own` while an app built with it runs. The analysis worker,
    the embedder and the database belong to the process, so a second running app with other
    settings is an error."""
    if any(other is not own for other in _running):
        raise RuntimeError(
            "An AXIOM app with other settings is already running in this process. "
            "Run each configuration in its own process."
        )
    _running.append(own)
    try:
        yield
    finally:
        _running.remove(own)


def get_settings() -> Settings:
    """The settings of the running app, else those of the environment. In a route, depend on
    `security.app_settings` instead."""
    return (_running[-1] if _running else None) or environment_settings()


@lru_cache
def environment_settings() -> Settings:
    """Settings read once from the environment."""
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
