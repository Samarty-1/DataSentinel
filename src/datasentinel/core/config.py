"""Typed, profile-aware settings.

Settings come from environment variables prefixed ``DS_`` (or a ``.env`` file). The development
profile needs no secrets. The ground-truth location is deliberately *not* part of these settings: it
belongs to the simulation, and operational code never learns where it is (threat T-07).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Profile(StrEnum):
    DEVELOPMENT = "development"
    STANDARD = "standard"
    DISTRIBUTED = "distributed"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DS_", env_file=".env", extra="ignore")

    profile: Profile = Profile.DEVELOPMENT
    data_dir: Path = Field(default=Path("var"), description="Root for all runtime state")
    log_level: str = "INFO"
    event_log_partitions: int = Field(default=4, ge=1, le=256)
    ingestion_batch_size: int = Field(default=5_000, ge=1, le=1_000_000)
    max_task_retries: int = Field(default=3, ge=0, le=20)

    @field_validator("data_dir")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @property
    def event_log_path(self) -> Path:
        return self.data_dir / "eventlog" / "log.db"

    @property
    def warehouse_path(self) -> Path:
        return self.data_dir / "warehouse"

    @property
    def catalog_uri(self) -> str:
        return f"sqlite:///{(self.data_dir / 'catalog' / 'catalog.db').as_posix()}"

    @property
    def mlops_db_path(self) -> Path:
        return self.data_dir / "mlops" / "mlops.db"

    @property
    def operational_db_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'ops' / 'ops.db').as_posix()}"

    def ensure_dirs(self) -> None:
        for path in (
            self.event_log_path.parent,
            self.warehouse_path,
            self.data_dir / "catalog",
            self.data_dir / "ops",
        ):
            path.mkdir(parents=True, exist_ok=True)
