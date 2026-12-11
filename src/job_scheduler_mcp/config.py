"""Server configuration — every env key the server uses, validated."""
from functools import lru_cache
from zoneinfo import available_timezones

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_CONCURRENCY = {"Allow", "Forbid", "Replace"}
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR"}
_TIMEZONES = available_timezones()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    NAMESPACE: str
    K8S_API_URL: str = ""
    K8S_API_TOKEN: str = ""
    MCP_HTTP_HOST: str = "0.0.0.0"
    MCP_HTTP_PORT: int = 8080
    MCP_ALLOWED_HOSTS: str = "localhost, localhost:*, 127.0.0.1, 127.0.0.1:*, [::1], [::1]:*"
    MCP_AUTH_TOKEN: str = ""
    SERVER_TIMEZONE: str = "UTC"
    CRON_TIMEZONE_SUPPORTED: bool = True
    CRON_CONCURRENCY_POLICY: str = "Forbid"
    SCHEDULER_TICK_SECONDS: float = 10.0
    SCHEDULER_ENABLED: bool = True
    RUNNER_IMAGE: str = ""
    MY_SERVICE_ACCOUNT_NAME: str = "default"
    RESULT_SERVICE_URL: str = ""
    DEFAULT_TTL_SECONDS: int = 604800
    DEFAULT_BACKOFF_LIMIT: int = 0
    DEFAULT_BACKOFF_LIMIT_SECONDS: int = 10
    DEFAULT_ACTIVE_DEADLINE_SECONDS: str = ""  # "" or int ≥ 60
    DEFAULT_STEP_TIMEOUT_SECONDS: int = 1800
    MAX_STEP_TIMEOUT_SECONDS: int = 3600
    CAPTURE_MAX_BYTES: int = 65536
    PAYLOAD_MAX_BYTES: int = 262144
    MAX_STEPS: int = 10
    RESULT_ANNOTATION_CAP: int = 65536
    ALLOWED_HOSTS: str = ""
    ALLOW_PRIVATE_NETS: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True
    METRICS_ENABLED: bool = True

    @field_validator("NAMESPACE")
    @classmethod
    def _namespace(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("NAMESPACE is required")
        return v.strip()

    @field_validator("SERVER_TIMEZONE")
    @classmethod
    def _timezone(cls, v: str) -> str:
        if v not in _TIMEZONES:
            raise ValueError(f"SERVER_TIMEZONE {v!r} is not a valid IANA timezone")
        return v

    @field_validator("CRON_CONCURRENCY_POLICY")
    @classmethod
    def _concurrency(cls, v: str) -> str:
        if v not in _CONCURRENCY:
            raise ValueError(f"CRON_CONCURRENCY_POLICY must be one of {sorted(_CONCURRENCY)}")
        return v

    @field_validator("SCHEDULER_TICK_SECONDS")
    @classmethod
    def _tick(cls, v: float) -> float:
        if v < 1:
            raise ValueError("SCHEDULER_TICK_SECONDS must be >= 1")
        return v

    @field_validator("RESULT_SERVICE_URL")
    @classmethod
    def _result_url(cls, v: str) -> str:
        if v and not (v.startswith("http://") or v.startswith("https://")):
            raise ValueError("RESULT_SERVICE_URL must be an absolute http(s) URL")
        return v

    @field_validator("DEFAULT_TTL_SECONDS")
    @classmethod
    def _ttl(cls, v: int) -> int:
        if v < 0:
            raise ValueError("DEFAULT_TTL_SECONDS must be >= 0")
        return v

    @field_validator("DEFAULT_BACKOFF_LIMIT")
    @classmethod
    def _backoff(cls, v: int) -> int:
        if not 0 <= v <= 16:
            raise ValueError("DEFAULT_BACKOFF_LIMIT must be 0..16")
        return v

    @field_validator("DEFAULT_BACKOFF_LIMIT_SECONDS")
    @classmethod
    def _backoff_sec(cls, v: int) -> int:
        if v < 1:
            raise ValueError("DEFAULT_BACKOFF_LIMIT_SECONDS must be >= 1")
        return v

    @field_validator("DEFAULT_ACTIVE_DEADLINE_SECONDS")
    @classmethod
    def _deadline(cls, v: str) -> str:
        if v == "":
            return ""
        try:
            n = int(v)
        except ValueError:
            raise ValueError("DEFAULT_ACTIVE_DEADLINE_SECONDS must be '' or an integer >= 60")
        if n < 60:
            raise ValueError("DEFAULT_ACTIVE_DEADLINE_SECONDS must be '' or an integer >= 60")
        return str(n)

    @field_validator("MAX_STEP_TIMEOUT_SECONDS")
    @classmethod
    def _max_step(cls, v: int) -> int:
        if v < 1:
            raise ValueError("MAX_STEP_TIMEOUT_SECONDS must be >= 1")
        return v

    @field_validator("PAYLOAD_MAX_BYTES")
    @classmethod
    def _payload_max(cls, v: int) -> int:
        if v < 1024:
            raise ValueError("PAYLOAD_MAX_BYTES must be >= 1024")
        return v

    @field_validator("MAX_STEPS")
    @classmethod
    def _max_steps(cls, v: int) -> int:
        if not 1 <= v <= 50:
            raise ValueError("MAX_STEPS must be 1..50")
        return v

    @field_validator("LOG_LEVEL")
    @classmethod
    def _log_level(cls, v: str) -> str:
        v = v.upper()
        if v not in _LOG_LEVELS:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(_LOG_LEVELS)}")
        return v

    def deadline_seconds(self) -> int | None:
        return int(self.DEFAULT_ACTIVE_DEADLINE_SECONDS) if self.DEFAULT_ACTIVE_DEADLINE_SECONDS else None

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip().lower() for h in self.ALLOWED_HOSTS.split(",") if h.strip()]

    @property
    def mcp_allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.MCP_ALLOWED_HOSTS.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
