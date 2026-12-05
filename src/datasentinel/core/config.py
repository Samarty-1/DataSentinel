"""Typed, profile-aware settings.

Settings come from environment variables prefixed ``DS_`` (or a ``.env`` file). The development
profile needs no secrets. The ground-truth location is deliberately *not* part of these settings: it
belongs to the simulation, and operational code never learns where it is (threat T-07).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import AnyHttpUrl, Field, SecretStr, field_validator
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
    # Standard profile (phase 11). Unset: the development profile's local SQLite and files.
    kafka_bootstrap: str | None = Field(default=None, description="Kafka bootstrap servers")
    kafka_prefix: str = Field(default="", description="namespace for this platform's topics and groups")
    cdc_connect_url: AnyHttpUrl = AnyHttpUrl("http://connect:8083")
    cdc_connector_name: str = Field(default="datasentinel-customers", pattern=r"^[A-Za-z0-9._-]+$")
    cdc_topic_prefix: str = Field(default="cdc", pattern=r"^[A-Za-z0-9._-]+$")
    cdc_tables: str = Field(default="public.customers", min_length=1)
    cdc_slot: str = Field(default="datasentinel_customers", pattern=r"^[a-z0-9_]{1,63}$")
    cdc_database: str = Field(default="shop", min_length=1)
    cdc_host: str = Field(default="postgres", min_length=1)
    cdc_port: int = Field(default=5432, ge=1, le=65535)
    cdc_user: str = Field(default="datasentinel", min_length=1)
    cdc_wait_seconds: float = Field(default=120, gt=0)
    operational_db: str | None = Field(default=None, description="SQLAlchemy URL of the operational store")
    mlops_db: str | None = Field(
        default=None, description="SQLAlchemy URL of the model registry (default: the operational database)"
    )
    catalog_db: str | None = Field(default=None, description="SQLAlchemy URL of the Iceberg SQL catalogue")
    warehouse: str | None = Field(default=None, description="Iceberg warehouse URI, e.g. s3://warehouse")
    s3_endpoint: str | None = None
    s3_access_key: str | None = None
    s3_secret_key: SecretStr | None = None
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
    def warehouse_location(self) -> str | Path:
        return self.warehouse or self.warehouse_path

    @property
    def io_properties(self) -> dict[str, str]:
        """pyiceberg FileIO properties for an S3-compatible warehouse (empty for local files)."""
        props = {}
        if self.s3_endpoint:
            props["s3.endpoint"] = self.s3_endpoint
            props["s3.region"] = "us-east-1"
        if self.s3_access_key:
            props["s3.access-key-id"] = self.s3_access_key
        if self.s3_secret_key:
            props["s3.secret-access-key"] = self.s3_secret_key.get_secret_value()
        return props

    @property
    def catalog_uri(self) -> str:
        if self.catalog_db:
            return self.catalog_db
        return f"sqlite:///{(self.data_dir / 'catalog' / 'catalog.db').as_posix()}"

    @property
    def mlops_db_path(self) -> Path:
        return self.data_dir / "mlops" / "mlops.db"

    @property
    def mlops_target(self) -> Path | str:
        """Where the registry lives: its own URL, else the operational database when that is set (the
        standard profile, so the registry outlives any one pod), else a SQLite file in the data dir."""
        return self.mlops_db or self.operational_db or self.mlops_db_path

    @property
    def operational_db_url(self) -> str:
        if self.operational_db:
            return self.operational_db
        return f"sqlite:///{(self.data_dir / 'ops' / 'ops.db').as_posix()}"

    def ensure_dirs(self) -> None:
        for path in (
            self.event_log_path.parent,
            self.warehouse_path,
            self.data_dir / "catalog",
            self.data_dir / "ops",
        ):
            path.mkdir(parents=True, exist_ok=True)
