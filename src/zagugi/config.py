"""Validated configuration. Loading settings performs no filesystem mutation."""

import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

from platformdirs import user_data_path
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigurationError(ValueError):
    """A configuration cannot support the requested operation."""


class Settings(BaseSettings):
    # Never implicitly load a project .env: workspace contents are untrusted.
    model_config = SettingsConfigDict(
        env_prefix="ZAGUGI_",
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        str_strip_whitespace=True,
    )

    data_dir: Path = Field(default_factory=lambda: user_data_path("zagugi", appauthor=False))
    llm_base_url: str | None = None
    llm_model: str | None = None
    llm_proxy_url: str | None = Field(default=None, exclude=True, repr=False)
    llm_api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    api_token: SecretStr | None = Field(default=None, exclude=True, repr=False)
    docker_executable: str = "docker"
    execution_image: str | None = None

    max_model_rounds: int = Field(default=20, ge=1, le=100)
    max_tool_calls: int = Field(default=50, ge=1, le=500)
    max_repair_stalls: int = Field(default=3, ge=1, le=10)
    task_timeout_seconds: int = Field(default=600, ge=1, le=3600)
    command_timeout_seconds: int = Field(default=60, ge=1, le=600)
    install_timeout_seconds: int = Field(default=180, ge=1, le=600)
    approval_ttl_seconds: int = Field(default=86400, ge=60, le=604800)
    context_token_budget: int = Field(default=24000, ge=1024, le=200000)
    output_token_budget: int = Field(default=4096, ge=256, le=32768)
    task_token_budget: int = Field(default=100000, ge=1024, le=1000000)
    provider_retries: int = Field(default=2, ge=0, le=5)
    connect_timeout_seconds: int = Field(default=10, ge=1, le=60)
    read_timeout_seconds: int = Field(default=60, ge=1, le=300)
    write_timeout_seconds: int = Field(default=30, ge=1, le=120)
    pool_timeout_seconds: int = Field(default=10, ge=1, le=60)

    container_cpus: float = Field(default=1.0, gt=0, le=4, allow_inf_nan=False)
    container_memory_mib: int = Field(default=512, ge=64, le=4096)
    container_pids: int = Field(default=64, ge=8, le=256)
    container_tmp_mib: int = Field(default=64, ge=8, le=512)
    max_workspace_bytes: int = Field(default=100 * 1024 * 1024, ge=1024)
    max_workspace_files: int = Field(default=5000, ge=1, le=50000)
    max_file_bytes: int = Field(default=1024 * 1024, ge=1024)
    max_read_lines: int = Field(default=200, ge=1, le=2000)
    max_observation_bytes: int = Field(default=16 * 1024, ge=1024, le=1024 * 1024)
    max_search_results: int = Field(default=100, ge=1, le=1000)
    max_command_output_bytes: int = Field(default=1024 * 1024, ge=1024)
    max_artifact_bytes: int = Field(default=200 * 1024 * 1024, ge=1024)
    approval_file_threshold: int = Field(default=10, ge=1)
    approval_line_threshold: int = Field(default=500, ge=1)

    @field_validator("llm_base_url", "llm_model", "execution_image", mode="before")
    @classmethod
    def blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("llm_api_key", mode="before")
    @classmethod
    def blank_secret_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("llm_proxy_url")
    @classmethod
    def local_http_proxy(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            parsed = urlsplit(value)
            local = (
                parsed.hostname == "localhost"
                or ipaddress.ip_address(parsed.hostname or "").is_loopback
            )
            valid = (
                parsed.scheme == "http"
                and local
                and parsed.port
                and not parsed.username
                and not parsed.password
                and parsed.path in ("", "/")
                and not parsed.query
                and not parsed.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("proxy must be an explicit loopback HTTP proxy with a port")
        return value.rstrip("/")

    @field_validator("data_dir")
    @classmethod
    def absolute_data_dir(cls, value: Path) -> Path:
        value = value.expanduser()
        if not value.is_absolute():
            raise ValueError("data_dir must be an absolute path")
        return value.resolve()

    @field_validator("docker_executable")
    @classmethod
    def nonempty_executable(cls, value: str) -> str:
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("docker_executable must be a nonempty executable name or path")
        return value

    @field_validator("llm_base_url")
    @classmethod
    def secure_provider_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
            raise ValueError("provider URL contains invalid characters")
        try:
            parsed = urlsplit(value)
            host = parsed.hostname
            port = parsed.port
        except ValueError:
            raise ValueError("provider URL is invalid") from None
        if (
            not host
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or port == 0
        ):
            raise ValueError("provider URL must have a host and no credentials, query or fragment")
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host.lower() == "localhost"
        if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
            raise ValueError("remote providers require HTTPS; HTTP is allowed only on loopback")
        return value.rstrip("/")

    @model_validator(mode="after")
    def consistent_limits(self) -> "Settings":
        if self.command_timeout_seconds > self.task_timeout_seconds:
            raise ValueError("command timeout cannot exceed task timeout")
        if self.output_token_budget >= self.context_token_budget:
            raise ValueError("output budget must be smaller than context budget")
        if self.context_token_budget > self.task_token_budget:
            raise ValueError("context budget cannot exceed task token budget")
        if self.max_file_bytes > self.max_workspace_bytes:
            raise ValueError("file size limit cannot exceed workspace size limit")
        if self.max_command_output_bytes > self.max_artifact_bytes:
            raise ValueError("command output limit cannot exceed artifact limit")
        return self

    def require_provider(self) -> None:
        """Defer remote configuration requirements until a real model is requested.

        Keys are optional for local services. A remote service may require one;
        its adapter reports authentication errors without leaking credentials.
        """
        if not self.llm_base_url or not self.llm_model:
            raise ConfigurationError("Set ZAGUGI_LLM_BASE_URL and ZAGUGI_LLM_MODEL")

    def safe_summary(self) -> dict[str, object]:
        """Return only operational metadata, never credentials or endpoint paths."""
        return {
            "data_dir": str(self.data_dir),
            "provider_configured": bool(self.llm_base_url and self.llm_model),
            "api_key_configured": bool(self.llm_api_key),
            "max_model_rounds": self.max_model_rounds,
            "max_tool_calls": self.max_tool_calls,
            "task_timeout_seconds": self.task_timeout_seconds,
        }
