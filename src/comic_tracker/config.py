"""Application configuration.

Two kinds of configuration:

* ``Settings`` — secrets and environment-specific knobs, loaded from environment
  variables / ``.env`` via pydantic-settings. Never put these in source control.
* ``tracked_series.yaml`` — the user's reading list, loaded and validated into
  ``TrackedSeriesConfig`` models. Safe to commit (it contains no secrets).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, EmailStr, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .normalisation import normalise_publisher

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Secrets and environment configuration (from env / .env)."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # storage
    database_url: str = "sqlite:///comic_tracker.db"

    # timezone used for all display / windowing
    timezone: str = "Europe/London"

    # ingestion window (days into the future / past to consider)
    upcoming_days: int = 28
    recent_days: int = 14

    # tracked-series file
    tracked_series_path: Path = PROJECT_ROOT / "config" / "tracked_series.yaml"

    # ---- source toggles + credentials ----
    enable_fixture_source: bool = True   # the offline demo adapter
    enable_metron: bool = False
    metron_username: Optional[str] = None
    metron_password: Optional[str] = None

    enable_marvel: bool = False
    marvel_public_key: Optional[str] = None
    marvel_private_key: Optional[str] = None

    # path to the offline fixture used by the demo adapter
    fixture_path: Path = PROJECT_ROOT / "tests" / "fixtures" / "metron_sample.json"

    # ---- email (Gmail SMTP by default) ----
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None       # Gmail *app password*, not login pw
    email_from: Optional[EmailStr] = None
    email_to: Optional[str] = None            # comma-separated recipients
    email_dry_run: bool = True                # render, do not send, by default

    # ---- HTTP behaviour ----
    http_timeout_seconds: float = 20.0
    http_max_retries: int = 3
    http_user_agent: str = (
        "comic-release-tracker/0.1 (+personal use; contact: set EMAIL_FROM)"
    )
    request_min_interval_seconds: float = 1.0

    # ---- logging ----
    log_level: str = "INFO"
    log_json: bool = True

    @property
    def recipients(self) -> list[str]:
        if not self.email_to:
            return []
        return [addr.strip() for addr in self.email_to.split(",") if addr.strip()]


class TrackedSeriesConfig(BaseModel):
    """One entry from ``tracked_series.yaml``."""

    publisher: str
    preferred_title: str = Field(alias="title")
    aliases: list[str] = Field(default_factory=list)
    start_year: Optional[int] = Field(default=None, alias="year")
    include_annuals: bool = False
    include_specials: bool = False
    consolidate_variants: bool = True
    status: str = "active"  # active | paused

    model_config = {"populate_by_name": True}

    @field_validator("publisher")
    @classmethod
    def _canonical_publisher(cls, v: str) -> str:
        canonical = normalise_publisher(v)
        if canonical is None:
            raise ValueError(
                f"Unsupported publisher '{v}'. MVP supports Marvel Comics / DC Comics."
            )
        return canonical

    @field_validator("status")
    @classmethod
    def _valid_status(cls, v: str) -> str:
        if v not in ("active", "paused"):
            raise ValueError("status must be 'active' or 'paused'")
        return v


def load_tracked_series(path: str | Path) -> list[TrackedSeriesConfig]:
    """Load and validate the tracked-series YAML file.

    Raises FileNotFoundError with a friendly message if the file is missing so
    first-run users know to copy the example.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(
            f"Tracked-series file not found at {p}. "
            "Copy config/tracked_series.example.yaml to config/tracked_series.yaml "
            "and edit it."
        )
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    entries = data.get("series", [])
    return [TrackedSeriesConfig.model_validate(entry) for entry in entries]


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """Cached settings accessor."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
