"""Deployment configuration, read from environment variables and .env."""
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore", frozen=True)

    dry_run: bool = True
    dashboard_password_hash: str = Field(default="", repr=False)
    timezone: str = "Europe/Paris"
    calendar_id: str = "primary"

    bind_host: str = "127.0.0.1"
    bind_port: int = 8000
    allowed_hosts: str = "localhost,127.0.0.1"
    cookie_secure: bool = False
    session_hours: int = 72

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:3b"
    ollama_threads: int = Field(default=3, ge=1, le=16)
    ollama_num_ctx: int = 2048
    ollama_timeout: float = 600.0

    max_emails_per_sync: int = Field(default=10, ge=1, le=100)
    max_body_chars: int = Field(default=1500, ge=200, le=4000)
    lookback_days: int = Field(default=2, ge=1, le=30)

    data_dir: Path = BASE_DIR / "data"
    secrets_dir: Path = BASE_DIR / "secrets"

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]


@lru_cache
def get_config() -> Config:
    return Config()
