"""Integration tests for the ingestion pipeline (uses the offline fixture)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlmodel import Session, select

from comic_tracker.database import get_engine
from comic_tracker.models import Release, ReleaseDateChange, ReviewStatus
from comic_tracker.services.ingestion import run_ingestion


def _all(session: Session) -> list[Release]:
    return list(session.exec(select(Release)).all())


def test_ingestion_populates_and_filters(session, settings):
    run_ingestion(settings, session=session)
    releases = _all(session)
    titles = {(r.canonical_series_title, r.issue_number, r.issue_suffix) for r in releases}

    # Standard + decimal kept.
    assert ("The Amazing Spider-Man", "10", None) in titles
    assert ("The Amazing Spider-Man", "10.1", None) in titles
    # Annual kept because the series opts in.
    assert ("The Amazing Spider-Man", "1", None) in titles
    # Collected edition and 2nd printing excluded.
    assert all(r.format != "collected" for r in releases)
    assert all(r.format != "second_printing" for r in releases)
    # Untracked Marvel series (Wolverine) and non-Marvel/DC (Saga) absent.
    assert all(r.canonical_series_title != "Wolverine" for r in releases)
    assert all(r.publisher in ("Marvel Comics", "DC Comics") for r in releases)


def test_variant_consolidation_and_optout(session, settings):
    run_ingestion(settings, session=session)
    releases = _all(session)
    # ASM #11 base + variant collapse to ONE release (consolidate on).
    asm11 = [r for r in releases
             if r.canonical_series_title == "The Amazing Spider-Man" and r.issue_number == "11"]
    assert len(asm11) == 1
    # Absolute Batman opts OUT, so #5 base + variant stay as TWO rows.
    ab5 = [r for r in releases
           if r.canonical_series_title == "Absolute Batman" and r.issue_number == "5"]
    assert len(ab5) == 2


def test_two_volume_same_title_goes_to_review(session, settings):
    run_ingestion(settings, session=session)
    review = [r for r in _all(session) if r.review_status == ReviewStatus.REVIEW.value]
    # Batman (2011) #100 conflicts with tracked Batman (2016) on year -> review.
    assert any(r.series_start_year == 2011 for r in review)


def test_reingest_is_idempotent(session, settings):
    run_ingestion(settings, session=session)
    first = len(_all(session))
    run_ingestion(settings, session=session)
    second = len(_all(session))
    assert first == second  # no duplicate rows on a second identical run


def test_date_change_detected(tmp_path: Path, settings, session):
    # Point at a single-record fixture we can mutate between runs.
    fixture = tmp_path / "one.json"
    record = [{
        "id": 5001,
        "series": {"name": "Batman", "year": 2016},
        "number": "160",
        "publisher": {"name": "DC Comics"},
        "store_date": "T+7",
    }]
    fixture.write_text(json.dumps(record), encoding="utf-8")
    settings.fixture_path = fixture

    run_ingestion(settings, session=session)
    # Move the release later and re-ingest.
    record[0]["store_date"] = "T+21"
    fixture.write_text(json.dumps(record), encoding="utf-8")
    run_ingestion(settings, session=session)

    changes = list(session.exec(select(ReleaseDateChange)).all())
    assert len(changes) == 1
    rel = session.exec(
        select(Release).where(Release.issue_number == "160")
    ).first()
    assert rel.previous_release_date is not None
    assert rel.previous_release_date != rel.release_date


def test_source_failure_preserves_existing_data(tmp_path: Path, settings, session):
    run_ingestion(settings, session=session)
    before = len(_all(session))
    assert before > 0

    # Now point the fixture at a missing file: the adapter errors, but the run
    # must not delete anything already stored.
    settings.fixture_path = tmp_path / "does_not_exist.json"
    report = run_ingestion(settings, session=session)
    assert any(o.error for o in report.sources)
    assert len(_all(session)) == before
