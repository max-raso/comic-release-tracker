"""Data models: the normalised release DTO (Pydantic) and the persistence
tables (SQLModel).

Design notes
------------
* Every adapter must return ``NormalizedRelease`` instances. That DTO is the one
  shape the rest of the pipeline understands, which is what keeps the source
  layer replaceable.
* ``logical_key`` is the natural identity of a *release* across sources and
  across variant covers. It is what makes ingestion idempotent and what stops a
  variant cover from becoming a second alertable release.
* ``source_key`` (source_name + source_id) is the identity of a single *source
  record*, used for provenance in ``SourceRecord``.
* Timestamps are timezone-aware UTC. ``release_date`` is a calendar ``date`` and
  therefore carries no timezone (a book ships on a day, not at an instant).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field as PydField, field_validator
from sqlalchemy import JSON, Column, UniqueConstraint
from sqlmodel import Field, SQLModel

from .matching import MatchStatus
from .normalisation import FormatKind, normalise_title, parse_issue_number


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ReviewStatus(str, Enum):
    AUTO = "auto"          # auto-accepted match, shown on the dashboard
    REVIEW = "review"      # awaiting human confirmation
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


def build_logical_key(
    publisher: str,
    series_title: str,
    start_year: int | None,
    issue_value: str | None,
    issue_suffix: str | None,
) -> str:
    """Stable identity for a release, independent of source and cover variant."""
    return "|".join(
        [
            publisher,
            normalise_title(series_title),
            str(start_year) if start_year is not None else "?",
            issue_value or "?",
            (issue_suffix or "").upper(),
        ]
    )


# --------------------------------------------------------------------------- #
# Normalised DTO returned by every source adapter
# --------------------------------------------------------------------------- #


class NormalizedRelease(BaseModel):
    """The single normalised shape all adapters emit."""

    publisher: str
    canonical_series_title: str            # our preferred title once matched
    source_series_title: str               # exactly as the source spelled it
    series_start_year: Optional[int] = None
    issue_number: Optional[str] = None     # numeric part, e.g. "8" or "8.1"
    issue_suffix: Optional[str] = None      # e.g. "AU", "LGY"
    release_date: Optional[date] = None
    previous_release_date: Optional[date] = None
    cover_url: Optional[str] = None
    product_url: Optional[str] = None
    creators: list[str] = PydField(default_factory=list)
    format: FormatKind = FormatKind.UNKNOWN
    source_name: str = ""
    source_id: str = ""
    first_observed_at: datetime = PydField(default_factory=utcnow)
    last_checked_at: datetime = PydField(default_factory=utcnow)

    @field_validator("publisher")
    @classmethod
    def _publisher_not_blank(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("publisher is required")
        return v

    @property
    def logical_key(self) -> str:
        return build_logical_key(
            self.publisher,
            self.source_series_title,
            self.series_start_year,
            self.issue_number,
            self.issue_suffix,
        )

    @property
    def source_key(self) -> str:
        return f"{self.source_name}:{self.source_id}"

    @classmethod
    def from_raw(
        cls,
        *,
        publisher: str,
        source_series_title: str,
        raw_issue_number: str | None,
        release_date: date | None,
        source_name: str,
        source_id: str,
        series_start_year: int | None = None,
        cover_url: str | None = None,
        product_url: str | None = None,
        creators: list[str] | None = None,
        format: FormatKind = FormatKind.UNKNOWN,
    ) -> "NormalizedRelease":
        """Helper that parses the messy issue number for an adapter."""
        parsed = parse_issue_number(raw_issue_number)
        return cls(
            publisher=publisher,
            canonical_series_title=source_series_title,
            source_series_title=source_series_title,
            series_start_year=series_start_year,
            issue_number=parsed.value,
            issue_suffix=parsed.suffix,
            release_date=release_date,
            cover_url=cover_url,
            product_url=product_url,
            creators=creators or [],
            format=format,
            source_name=source_name,
            source_id=str(source_id),
        )


# --------------------------------------------------------------------------- #
# Persistence tables
# --------------------------------------------------------------------------- #


class TrackedSeries(SQLModel, table=True):
    __tablename__ = "tracked_series"

    id: Optional[int] = Field(default=None, primary_key=True)
    publisher: str = Field(index=True)
    preferred_title: str
    normalised_title: str = Field(index=True)
    aliases: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    start_year: Optional[int] = None
    include_annuals: bool = False
    include_specials: bool = False
    consolidate_variants: bool = True
    status: str = Field(default="active", index=True)  # active | paused
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class Release(SQLModel, table=True):
    __tablename__ = "release"
    __table_args__ = (UniqueConstraint("logical_key", name="uq_release_logical_key"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    logical_key: str = Field(index=True)
    publisher: str = Field(index=True)
    canonical_series_title: str = Field(index=True)
    source_series_title: str
    series_start_year: Optional[int] = None
    issue_number: Optional[str] = None
    issue_suffix: Optional[str] = None
    release_date: Optional[date] = Field(default=None, index=True)
    previous_release_date: Optional[date] = None
    cover_url: Optional[str] = None
    product_url: Optional[str] = None
    creators: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    format: str = Field(default=FormatKind.UNKNOWN.value)
    source_name: str = ""
    source_id: str = ""
    tracked_series_id: Optional[int] = Field(
        default=None, foreign_key="tracked_series.id", index=True
    )
    match_confidence: float = 0.0
    match_reason: str = ""
    review_status: str = Field(default=ReviewStatus.AUTO.value, index=True)
    is_purchased: bool = False
    is_read: bool = False
    first_seen_at: datetime = Field(default_factory=utcnow)
    last_checked_at: datetime = Field(default_factory=utcnow)


class SourceRecord(SQLModel, table=True):
    """Raw provenance for a single source record; one row per (source, id)."""

    __tablename__ = "source_record"
    __table_args__ = (
        UniqueConstraint("source_name", "source_id", name="uq_source_record"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    source_name: str = Field(index=True)
    source_id: str = Field(index=True)
    logical_key: str = Field(index=True)
    raw_json: dict = Field(default_factory=dict, sa_column=Column(JSON))
    fetched_at: datetime = Field(default_factory=utcnow)


class ReleaseDateChange(SQLModel, table=True):
    __tablename__ = "release_date_change"

    id: Optional[int] = Field(default=None, primary_key=True)
    release_id: int = Field(foreign_key="release.id", index=True)
    logical_key: str = Field(index=True)
    old_date: Optional[date] = None
    new_date: Optional[date] = None
    detected_at: datetime = Field(default_factory=utcnow)
    alerted: bool = Field(default=False, index=True)


class AlertHistory(SQLModel, table=True):
    __tablename__ = "alert_history"
    __table_args__ = (UniqueConstraint("dedupe_key", name="uq_alert_dedupe"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    alert_type: str = Field(index=True)     # digest | reminder | date_change
    dedupe_key: str = Field(index=True)
    recipient: str = ""
    subject: str = ""
    release_ids: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    dry_run: bool = False
    sent_at: datetime = Field(default_factory=utcnow)


class AppSetting(SQLModel, table=True):
    __tablename__ = "app_setting"

    key: str = Field(primary_key=True)
    value: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


# Re-exported so callers have one import site for status enums.
__all__ = [
    "NormalizedRelease",
    "TrackedSeries",
    "Release",
    "SourceRecord",
    "ReleaseDateChange",
    "AlertHistory",
    "AppSetting",
    "ReviewStatus",
    "MatchStatus",
    "FormatKind",
    "build_logical_key",
    "utcnow",
]
