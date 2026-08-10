"""Fixture-backed demo adapter.

Reads Metron-shaped records from a local JSON file and emits ``NormalizedRelease``
objects. This adapter has no external dependencies and always works, so the
whole application (ingestion, dashboard, email preview) can be demonstrated and
tested with zero credentials and no network. It is enabled by default.

The mapping here is deliberately identical in spirit to the live Metron adapter,
so the fixture is a faithful stand-in for real Metron output.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from ..config import Settings
from ..logging_config import get_logger
from ..models import NormalizedRelease
from ..normalisation import classify_format, normalise_publisher
from .base import SourceAdapter, SourceError

log = get_logger("comic_tracker.sources.fixture")


_REL_RE = re.compile(r"^T([+-]\d+)?$")


def _parse_date(value: Optional[str], *, anchor: Optional[date] = None) -> Optional[date]:
    """Parse a fixture date.

    Accepts absolute ISO dates ("2025-06-11") and relative tokens anchored to
    today ("T", "T+3", "T-5"), so the bundled demo data always looks current.
    """
    if not value:
        return None
    rel = _REL_RE.match(value.strip())
    if rel:
        offset = int(rel.group(1)) if rel.group(1) else 0
        return (anchor or date.today()) + timedelta(days=offset)
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def map_metron_like(rec: dict, source_name: str) -> Optional[NormalizedRelease]:
    """Map one Metron-shaped record dict to a NormalizedRelease.

    Returns None when the publisher is unsupported or the record is too broken
    to use (missing series name). Shared shape with the live Metron adapter.
    """
    series = rec.get("series") or {}
    publisher_raw = (rec.get("publisher") or {}).get("name")
    publisher = normalise_publisher(publisher_raw)
    if publisher is None:
        return None

    series_name = series.get("name")
    if not series_name:
        # Malformed record: no series to attribute the issue to.
        raise SourceError(f"record {rec.get('id')} missing series name")

    number = rec.get("number")
    format_hint = rec.get("format")
    # Feed the classifier the richest possible haystack.
    fmt = classify_format(
        title=" ".join(str(p) for p in (series_name, rec.get("title")) if p),
        format_hint=format_hint,
        number=str(number) if number is not None else None,
    )

    image = rec.get("image") or rec.get("cover")
    creators = [c.get("creator") if isinstance(c, dict) else str(c)
                for c in (rec.get("credits") or [])]

    return NormalizedRelease.from_raw(
        publisher=publisher,
        source_series_title=series_name,
        raw_issue_number=str(number) if number is not None else None,
        release_date=_parse_date(rec.get("store_date")),
        source_name=source_name,
        source_id=str(rec.get("id")),
        series_start_year=series.get("year"),
        cover_url=image,
        product_url=rec.get("resource_url"),
        creators=[c for c in creators if c],
        format=fmt,
    )


class FixtureSource(SourceAdapter):
    name = "fixture"
    kind = "fixture"

    def __init__(self, settings: Settings):
        self._path = Path(settings.fixture_path)

    def available(self) -> bool:
        return self._path.exists()

    def fetch(self, window_start: date, window_end: date) -> Iterable[NormalizedRelease]:
        if not self.available():
            raise SourceError(f"fixture file not found: {self._path}")
        try:
            records = json.loads(self._path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SourceError(f"fixture is not valid JSON: {exc}") from exc

        for rec in records:
            try:
                release = map_metron_like(rec, self.name)
            except SourceError as exc:
                # One malformed record must not lose the rest of the batch.
                log.warning("skip_malformed_record", extra={"error": str(exc)})
                continue
            if release is None:
                continue
            if release.release_date and not (
                window_start <= release.release_date <= window_end
            ):
                continue
            yield release
