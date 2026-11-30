from datetime import UTC, datetime
from functools import cached_property
from typing import Literal

from cryptography.fernet import Fernet, MultiFernet
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def now() -> datetime:
    # Store UTC consistently in PostgreSQL and in the SQLite test database.
    return datetime.now(UTC).replace(tzinfo=None)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://workspace:workspace@localhost:5432/workspace"
    redis_url: str | None = "redis://localhost:6379/0"
    credential_keys: SecretStr
    cookie_secure: bool = True
    bootstrap_username: str = "admin"
    bootstrap_password: SecretStr | None = None
    session_minutes: int = Field(480, ge=5, le=1440)
    approval_minutes: int = Field(20, ge=1, le=120)
    query_timeout_ms: int = Field(8000, ge=100, le=60000)
    row_limit: int = Field(200, ge=1, le=1000)
    result_bytes: int = Field(512_000, ge=1024, le=10_000_000)
    allow_insecure_targets: bool = False
    enable_demo_seed: bool = False
    demo_reviewer_password: SecretStr | None = None
    desktop_storage: Literal["local", "fallback"] | None = None
    llm_model: str = "gpt-4o-mini"
    openai_api_key: SecretStr | None = None

    @cached_property
    def cipher(self) -> MultiFernet:
        keys = self.credential_keys.get_secret_value().split(",")
        return MultiFernet([Fernet(key.strip().encode()) for key in keys])
