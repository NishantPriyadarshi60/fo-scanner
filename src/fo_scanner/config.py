"""Load settings from environment. Never log secret values."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    dhan_client_id: str = Field(alias="DHAN_CLIENT_ID")
    dhan_access_token: SecretStr = Field(alias="DHAN_ACCESS_TOKEN")
    dhan_application_name: str = Field(
        default="fo-scanner", alias="DHAN_APPLICATION_NAME"
    )

    db_host: str = Field(alias="DB_HOST")
    db_port: int = Field(alias="DB_PORT")
    db_name: str = Field(alias="DB_NAME")
    db_user: str = Field(alias="DB_USER")
    db_password: SecretStr = Field(alias="DB_PASSWORD")
    db_schema: str = Field(default="scanner", alias="DB_SCHEMA")

    # Recorder defaults — conservative until Dhan confirms hourly/daily caps in writing.
    # Unofficial sources mention ~600/hour; 6s spacing ≈ 600/hour ceiling.
    chain_min_interval_sec: float = 6.0
    # With Nifty × 2 expiries @ 6s ≈ ~12s full refresh; keep cycle near that.
    chain_cycle_target_sec: float = 15.0
    # If false, recorder only runs during Mon–Fri 09:15–15:45 IST.
    recorder_respect_market_hours: bool = True

    def sqlalchemy_url(self) -> URL:
        """Build a URL object so passwords with @/:/@ do not break parsing."""
        return URL.create(
            "postgresql+psycopg2",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )

    def safe_summary(self) -> dict[str, str | int | bool]:
        """Non-secret fields only — safe to print/log. Never includes passwords/tokens."""
        return {
            "dhan_client_id_set": bool(self.dhan_client_id),
            "dhan_token_set": bool(self.dhan_access_token.get_secret_value()),
            "dhan_application_name": self.dhan_application_name,
            "db_host_is_loopback": self.db_host in {"127.0.0.1", "localhost"},
            "db_port": self.db_port,
            "db_name_set": bool(self.db_name),
            "db_user_set": bool(self.db_user),
            "db_schema": self.db_schema,
            "db_password_set": bool(self.db_password.get_secret_value()),
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
