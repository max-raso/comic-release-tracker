"""Ingestion pipeline.

Orchestrates the full flow for one run:

    fetch -> parse -> normalise -> filter(Marvel/DC) -> filter(single issue)
          -> match -> (variant consolidation) -> idempotent upsert
          -> date-change detection -> error isolation

Key guarantees
--------------
* **Idempotent**: releases are keyed by ``logical_key``; re-ingesting the same
  record updates the row in place and never creates a duplicate.
* **Variant-safe**: variant covers share a logical key with the base issue, so
  they collapse into one release (unless the series opts out).
* **Resilient**: a source that raises is logged and skipped; previously stored
  releases are never deleted, so the last good dataset survives an outage.
* **No duplicate alerts**: because no duplicate releases are created and date
  changes are recorded once per transition.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlmodel import Session, select

from ..config import Settings, TrackedSeriesConfig, get_settings, load_tracked_series
from ..database import session_scope, set_app_setting
from ..logging_config import get_logger
from ..matching import MatchStatus, TrackedSeriesKey, match_series
from ..models import (
    NormalizedRelease,
    Release,
    ReleaseDateChange,
    ReviewStatus,
    SourceRecord,
    TrackedSeries,
    build_logical_key,
    utcnow,
)
from ..normalisation import FormatKind, is_single_issue, normalise_title
from ..sources.base import SourceError, build_adapters

log = get_logger("comic_tracker.ingestion")

# Formats that are never a trackable single issue, dropped before matching.
_COARSE_EXCLUDE = {FormatKind.COLLECTED, FormatKind.FACSIMILE,
                   FormatKind.SECOND_PRINTING, FormatKind.UNKNOWN}


@dataclass
class SourceOutcome:
    source: str
    fetched: int = 0
    error: str | None = None


@dataclass
class IngestionReport:
    inserted: int = 0
    updated: int = 0
    skipped_excluded: int = 0
    skipped_unmatched: int = 0
    review: int = 0
    date_changes: int = 0
    sources: list[SourceOutcome] = field(default_factory=list)

    @property
    def had_any_success(self) -> bool:
        return any(s.error is None for s in self.sources)


# --------------------------------------------------------------------------- #
# Tracked-series synchronisation
# --------------------------------------------------------------------------- #


def sync_tracked_series(
    session: Session, configs: list[TrackedSeriesConfig]
) -> list[TrackedSeries]:
    """Upsert the YAML tracked-series list into the database.

    Identity is (publisher, normalised_title, start_year). Existing user flags on
    a row (status) from the YAML win, so the file remains the source of truth.
    """
    rows: list[TrackedSeries] = []
    for cfg in configs:
        norm = normalise_title(cfg.preferred_title)
        stmt = select(TrackedSeries).where(
            TrackedSeries.publisher == cfg.publisher,
            TrackedSeries.normalised_title == norm,
            TrackedSeries.start_year == cfg.start_year,
        )
        existing = session.exec(stmt).first()
        if existing:
            existing.preferred_title = cfg.preferred_title
            existing.aliases = cfg.aliases
            existing.include_annuals = cfg.include_annuals
            existing.include_specials = cfg.include_specials
            existing.consolidate_variants = cfg.consolidate_variants
            existing.status = cfg.status
            existing.updated_at = utcnow()
            session.add(existing)
            rows.append(existing)
        else:
            row = TrackedSeries(
                publisher=cfg.publisher,
                preferred_title=cfg.preferred_title,
                normalised_title=norm,
                aliases=cfg.aliases,
                start_year=cfg.start_year,
                include_annuals=cfg.include_annuals,
                include_specials=cfg.include_specials,
                consolidate_variants=cfg.consolidate_variants,
                status=cfg.status,
            )
            session.add(row)
            rows.append(row)
    session.flush()  # assign ids
    return rows


def _active_keys(rows: list[TrackedSeries]) -> list[TrackedSeriesKey]:
    return [
        TrackedSeriesKey(
            series_id=row.id,
            publisher=row.publisher,
            preferred_title=row.preferred_title,
            aliases=tuple(row.aliases or ()),
            start_year=row.start_year,
        )
        for row in rows
        if row.status == "active" and row.id is not None
    ]


# --------------------------------------------------------------------------- #
# Per-record processing
# --------------------------------------------------------------------------- #


def _logical_key_for(
    release: NormalizedRelease, series_row: TrackedSeries | None
) -> str:
    key = release.logical_key
    # If the series opts out of variant consolidation, keep variants distinct by
    # appending the source id so each cover gets its own row.
    if (
        series_row is not None
        and not series_row.consolidate_variants
        and release.format == FormatKind.VARIANT
    ):
        key = f"{key}#var:{release.source_key}"
    return key


def _upsert_release(
    session: Session,
    release: NormalizedRelease,
    *,
    logical_key: str,
    series_row: TrackedSeries | None,
    confidence: float,
    reason: str,
    review_status: ReviewStatus,
    report: IngestionReport,
) -> Release:
    existing = session.exec(
        select(Release).where(Release.logical_key == logical_key)
    ).first()

    canonical_title = (
        series_row.preferred_title if series_row else release.source_series_title
    )

    if existing is None:
        row = Release(
            logical_key=logical_key,
            publisher=release.publisher,
            canonical_series_title=canonical_title,
            source_series_title=release.source_series_title,
            series_start_year=release.series_start_year,
            issue_number=release.issue_number,
            issue_suffix=release.issue_suffix,
            release_date=release.release_date,
            cover_url=release.cover_url,
            product_url=release.product_url,
            creators=release.creators,
            format=release.format.value,
            source_name=release.source_name,
            source_id=release.source_id,
            tracked_series_id=(series_row.id if series_row else None),
            match_confidence=confidence,
            match_reason=reason,
            review_status=review_status.value,
        )
        session.add(row)
        session.flush()
        report.inserted += 1
        return row

    # --- update path (idempotent) ---
    # Date-change detection.
    if (
        release.release_date is not None
        and existing.release_date is not None
        and release.release_date != existing.release_date
    ):
        session.add(
            ReleaseDateChange(
                release_id=existing.id,
                logical_key=logical_key,
                old_date=existing.release_date,
                new_date=release.release_date,
            )
        )
        existing.previous_release_date = existing.release_date
        existing.release_date = release.release_date
        report.date_changes += 1
    elif existing.release_date is None and release.release_date is not None:
        existing.release_date = release.release_date

    # Refresh mutable metadata if the new record adds detail.
    existing.cover_url = release.cover_url or existing.cover_url
    existing.product_url = release.product_url or existing.product_url
    if release.creators:
        existing.creators = release.creators
    existing.last_checked_at = utcnow()

    # Never downgrade a human-confirmed match; otherwise keep the best match.
    if existing.review_status != ReviewStatus.CONFIRMED.value:
        if confidence >= existing.match_confidence:
            existing.match_confidence = confidence
            existing.match_reason = reason
            existing.review_status = review_status.value
            if series_row:
                existing.tracked_series_id = series_row.id
                existing.canonical_series_title = series_row.preferred_title

    session.add(existing)
    report.updated += 1
    return existing


def _record_provenance(session: Session, release: NormalizedRelease, logical_key: str) -> None:
    existing = session.exec(
        select(SourceRecord).where(
            SourceRecord.source_name == release.source_name,
            SourceRecord.source_id == release.source_id,
        )
    ).first()
    payload = release.model_dump(mode="json")
    if existing:
        existing.raw_json = payload
        existing.logical_key = logical_key
        existing.fetched_at = utcnow()
        session.add(existing)
    else:
        session.add(
            SourceRecord(
                source_name=release.source_name,
                source_id=release.source_id,
                logical_key=logical_key,
                raw_json=payload,
            )
        )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def run_ingestion(
    settings: Settings | None = None,
    *,
    session: Session | None = None,
    window_start: date | None = None,
    window_end: date | None = None,
) -> IngestionReport:
    """Run one ingestion cycle. Reuses a caller session if given (tests), else
    opens its own transactional scope."""
    settings = settings or get_settings()

    if session is not None:
        return _run_with_session(settings, session, window_start, window_end)

    with session_scope(settings) as own_session:
        return _run_with_session(settings, own_session, window_start, window_end)


def _run_with_session(
    settings: Settings,
    session: Session,
    window_start: date | None,
    window_end: date | None,
) -> IngestionReport:
    today = date.today()
    window_start = window_start or (today - timedelta(days=settings.recent_days))
    window_end = window_end or (today + timedelta(days=settings.upcoming_days))

    configs = load_tracked_series(settings.tracked_series_path)
    tracked_rows = sync_tracked_series(session, configs)
    keys = _active_keys(tracked_rows)
    rows_by_id = {r.id: r for r in tracked_rows}

    report = IngestionReport()
    adapters = build_adapters(settings)

    for adapter in adapters:
        outcome = SourceOutcome(source=adapter.name)
        report.sources.append(outcome)
        if not adapter.available():
            outcome.error = "unavailable"
            log.info("source_unavailable", extra={"source": adapter.name})
            continue
        try:
            releases = list(adapter.fetch(window_start, window_end))
        except SourceError as exc:
            outcome.error = str(exc)
            log.error("source_failed", extra={"source": adapter.name, "error": str(exc)})
            continue  # preserve existing data; move on

        outcome.fetched = len(releases)
        for release in releases:
            _process_release(session, release, keys, rows_by_id, report)

    # Stamp run metadata for staleness detection on the dashboard.
    set_app_setting(session, "last_ingest_at", utcnow().isoformat())
    if report.had_any_success:
        set_app_setting(session, "last_success_at", utcnow().isoformat())
    session.flush()

    log.info(
        "ingestion_complete",
        extra={
            "inserted": report.inserted,
            "updated": report.updated,
            "review": report.review,
            "date_changes": report.date_changes,
            "excluded": report.skipped_excluded,
        },
    )
    return report


def _process_release(
    session: Session,
    release: NormalizedRelease,
    keys: list[TrackedSeriesKey],
    rows_by_id: dict[int, TrackedSeries],
    report: IngestionReport,
) -> None:
    # Coarse single-issue filter (publisher-independent exclusions).
    if release.format in _COARSE_EXCLUDE:
        report.skipped_excluded += 1
        return

    result = match_series(
        source_title=release.source_series_title,
        record_publisher=release.publisher,
        record_start_year=release.series_start_year,
        tracked=keys,
    )

    if result.status == MatchStatus.REJECTED:
        report.skipped_unmatched += 1
        return

    series_row = rows_by_id.get(result.series_id) if result.series_id else None

    # Fine-grained format acceptance using the matched series' configuration.
    if series_row is not None:
        if not is_single_issue(
            release.format,
            include_annuals=series_row.include_annuals,
            include_specials=series_row.include_specials,
        ):
            report.skipped_excluded += 1
            return

    review_status = (
        ReviewStatus.AUTO if result.status == MatchStatus.AUTO else ReviewStatus.REVIEW
    )
    if review_status == ReviewStatus.REVIEW:
        report.review += 1

    logical_key = _logical_key_for(release, series_row)
    _upsert_release(
        session,
        release,
        logical_key=logical_key,
        series_row=series_row,
        confidence=result.confidence,
        reason=result.reason,
        review_status=review_status,
        report=report,
    )
    _record_provenance(session, release, logical_key)
