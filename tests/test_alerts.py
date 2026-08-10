"""Tests for alert construction, dry-run preview, and idempotency."""

from __future__ import annotations

from comic_tracker.alerts import (
    build_date_change_alert,
    build_weekly_digest,
    dispatch,
    run_alerts,
)
from comic_tracker.models import AlertHistory
from comic_tracker.services.ingestion import run_ingestion


def test_digest_lists_upcoming(session, settings):
    run_ingestion(settings, session=session)
    payload = build_weekly_digest(session, settings)
    # T+7 releases (ASM #10, #10.1, Batman #150, Detective #1085) are within a week.
    assert payload.release_ids
    assert "week of" in payload.html


def test_dry_run_writes_preview_and_records_nothing(session, settings, tmp_path, monkeypatch):
    run_ingestion(settings, session=session)
    # Redirect preview dir to a temp location.
    import comic_tracker.alerts as alerts_mod
    monkeypatch.setattr(alerts_mod, "PREVIEW_DIR", tmp_path / "previews")

    results = run_alerts(settings, dry_run=True, session=session)
    assert any(v.startswith("previewed") for v in results.values())
    # Nothing recorded in AlertHistory for a dry run.
    assert session.exec(alerts_mod.select(AlertHistory)).first() is None


def test_dedupe_blocks_second_send(session, settings):
    run_ingestion(settings, session=session)
    payload = build_weekly_digest(session, settings)
    # Pre-record the dedupe key: a real send should now be treated as duplicate
    # WITHOUT attempting SMTP.
    session.add(AlertHistory(alert_type=payload.alert_type,
                             dedupe_key=payload.dedupe_key, subject=payload.subject))
    session.flush()
    status = dispatch(session, settings, payload, dry_run=False)
    assert status == "duplicate"


def test_date_change_alert_payload(session, settings, tmp_path):
    import json
    fixture = tmp_path / "one.json"
    rec = [{
        "id": 6001,
        "series": {"name": "Detective Comics", "year": 2016},
        "number": "1090",
        "publisher": {"name": "DC Comics"},
        "store_date": "T+7",
    }]
    fixture.write_text(json.dumps(rec), encoding="utf-8")
    settings.fixture_path = fixture
    run_ingestion(settings, session=session)
    rec[0]["store_date"] = "T+20"
    fixture.write_text(json.dumps(rec), encoding="utf-8")
    run_ingestion(settings, session=session)

    payload = build_date_change_alert(session, settings)
    assert payload.change_ids
    assert "Detective Comics" in payload.html
