"""Primary live source: the Metron Comic Book Database via the ``mokkari`` wrapper.

Why Metron is primary
---------------------
* Covers Marvel **and** DC (and others), so a single adapter serves the MVP.
* ``issues_list`` supports ``store_date_range_after`` / ``store_date_range_before``
  and ``publisher_name`` filters — exactly the "what ships in this window" query.
* Community-maintained with a documented REST API and a maintained Python wrapper.
* mokkari enforces Metron's rate limits locally and raises on breach.

>>> VERIFY BEFORE ENABLING <<<
The exact attribute names on mokkari's issue-list objects can vary by version.
Before turning this source on, run:

    python -c "import mokkari; m=mokkari.api(U,P); \
        i=m.issues_list({'store_date_range_after':'2025-01-01', \
        'store_date_range_before':'2025-01-14','publisher_name':'marvel'}); \
        x=list(i)[0]; print(type(x)); print(vars(x))"

and confirm the field names used in ``_map_issue`` below (series/name/year,
number, store_date, image). Adjust the getattr fallbacks if needed. Everything
else in the application is source-agnostic and needs no change.
"""

from __future__ import annotations

from datetime import date
from typing import Iterable, Optional

from ..config import Settings
from ..logging_config import get_logger
from ..models import NormalizedRelease
from ..normalisation import classify_format, normalise_publisher
from .base import SourceAdapter, SourceError

log = get_logger("comic_tracker.sources.metron")

# Metron publisher_name filter values.
_METRON_PUBLISHERS = ("marvel", "dc comics")


def _first_attr(obj: object, *names: str):
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return None


class MetronSource(SourceAdapter):
    name = "metron"
    kind = "community"

    def __init__(self, settings: Settings):
        self._settings = settings

    def available(self) -> bool:
        if not self._settings.enable_metron:
            return False
        if not (self._settings.metron_username and self._settings.metron_password):
            log.warning("metron_missing_credentials")
            return False
        try:
            import mokkari  # noqa: F401
        except ImportError:
            log.warning("metron_wrapper_not_installed", extra={"pip": "pip install mokkari"})
            return False
        return True

    def _api(self):
        import mokkari

        return mokkari.api(
            self._settings.metron_username, self._settings.metron_password
        )

    def _map_issue(self, item: object, publisher_query: str) -> Optional[NormalizedRelease]:
        series = getattr(item, "series", None)
        series_name = _first_attr(series, "name") if series else None
        if not series_name:
            raise SourceError(f"metron item {getattr(item, 'id', '?')} missing series")

        start_year = _first_attr(series, "year_began", "year") if series else None
        number = getattr(item, "number", None)
        issue_name = _first_attr(item, "issue", "issue_name")
        store_date = getattr(item, "store_date", None)  # mokkari returns a date
        cover = _first_attr(item, "image", "cover")
        cover = str(cover) if cover is not None else None  # mokkari returns HttpUrl, not str

        publisher = normalise_publisher(publisher_query)
        if publisher is None:
            return None

        fmt = classify_format(
            title=" ".join(str(p) for p in (series_name, issue_name) if p),
            number=str(number) if number is not None else None,
        )

        resource_url = _first_attr(item, "resource_url")
        return NormalizedRelease.from_raw(
            publisher=publisher,
            source_series_title=series_name,
            raw_issue_number=str(number) if number is not None else None,
            release_date=store_date,
            source_name=self.name,
            source_id=str(getattr(item, "id", "")),
            series_start_year=start_year,
            cover_url=cover,
            product_url=str(resource_url) if resource_url is not None else None,
            format=fmt,
        )

    def fetch(self, window_start: date, window_end: date) -> Iterable[NormalizedRelease]:
        try:
            api = self._api()
        except Exception as exc:  # credential / import failure
            raise SourceError(f"could not initialise Metron client: {exc}") from exc

        for publisher_query in _METRON_PUBLISHERS:
            params = {
                "store_date_range_after": window_start.isoformat(),
                "store_date_range_before": window_end.isoformat(),
                "publisher_name": publisher_query,
            }
            try:
                items = api.issues_list(params)
            except Exception as exc:
                # Rate limits, transport errors, etc. Fail this publisher only.
                raise SourceError(
                    f"Metron issues_list failed for {publisher_query}: {exc}"
                ) from exc

            for item in items:
                try:
                    release = self._map_issue(item, publisher_query)
                except SourceError as exc:
                    log.warning("skip_malformed_metron_item", extra={"error": str(exc)})
                    continue
                if release is None:
                    continue
                yield release
