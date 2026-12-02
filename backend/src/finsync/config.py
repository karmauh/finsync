from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "finsync"


def default_data_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / APP_NAME


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    demo_mode: bool = True
    database_path: Path = Field(default_factory=lambda: default_data_dir() / f"{APP_NAME}.db")
    eb_app_id: str | None = None
    eb_private_key_path: Path | None = None
    eb_redirect_url: str = "http://localhost:8765/callback"
    llm_model: str = "claude-haiku-5-5"

    @field_validator("database_path", "eb_private_key_path", mode="after")
    @classmethod
    def _expand_user(cls, value: Path | None) -> Path | None:
        return value.expanduser() if value is not None else None

    @property
    def backup_dir(self) -> Path:
        return self.database_path.parent / "backups"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
