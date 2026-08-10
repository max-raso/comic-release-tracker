"""Secondary live source: the official Marvel Comics API via the ``esak`` wrapper.

Role
----
Marvel-only, official. Used as a cross-check / fallback for Marvel titles. The
Marvel API is authoritative for Marvel metadata but is known for (a) being
Marvel-only and (b) upcoming on-sale dates that can lag or shift, so it is the
secondary source, not the primary one. DC has no comparable official API, which
is the main reason the community Metron source is primary.

>>> VERIFY BEFORE ENABLING <<<
Marvel's ``comics`` endpoint supports ``dateRange`` and a ``format=comic`` /
``formatType=comic`` filter. Confirm the current esak method + attribute names:

    python -c "import esak; m=esak.api(public_key=PUB, private_key=PRIV); \
        cs=m.comics_list({'format':'comic','formatType':'comic', \
        'dateDescriptor':'thisWeek','limit':5}); \
        x=list(cs)[0]; print(vars(x))"

Adjust ``_map_comic`` to the confirmed field names. The rest of the app is
unaffected.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Iterable, Optional

from ..config import Settings
from ..logging_config import get_logger
from ..models import NormalizedRelease
from ..normalisation import classify_format
from .base import SourceAdapter, SourceError

log = get_logger("comic_tracker.sources.marvel")


def _onsale_date(comic: object) -> Optional[date]:
    """Pull the on-sale date out of a Marvel comic object defensively."""
    dates = getattr(comic, "dates", None)
    if dates is None:
        return None
    # esak may expose .onsale directly or a list of {type, date} entries.
    onsale = getattr(dates, "onsale", None)
    if isinstance(onsale, datetime):
        return onsale.date()
    if isinstance(onsale, date):
        return onsale
    if isinstance(dates, (list, tuple)):
        for entry in dates:
            if getattr(entry, "type", None) == "onsaleDate":
                value = getattr(entry, "date", None)
                if isinstance(value, datetime):
                    return value.date()
                if isinstance(value, date):
                    return value
    return None


class MarvelSource(SourceAdapter):
    name = "marvel"
    kind = "official"

    def __init__(self, settings: Settings):
        self._settings = settings

    def available(self) -> bool:
        if not self._settings.enable_marvel:
            return False
        if not (self._settings.marvel_public_key and self._settings.marvel_private_key):
            log.warning("marvel_missing_credentials")
            return False
        try:
            import esak  # noqa: F401
        except ImportError:
            log.warning("marvel_wrapper_not_installed", extra={"pip": "pip install esak"})
            return False
        return True

    def _api(self):
        import esak

        return esak.api(
            public_key=self._settings.marvel_public_key,
            private_key=self._settings.marvel_private_key,
        )

    def _map_comic(self, comic: object) -> Optional[NormalizedRelease]:
        title = getattr(comic, "title", None) or ""
        series = getattr(comic, "series", None)
        series_name = getattr(series, "name", None) if series else None
        # Marvel titles look like "Amazing Spider-Man (2022) #10 (Variant)".
        base_title = series_name or title.split("#")[0].strip()
        if not base_title:
            raise SourceError(f"marvel comic {getattr(comic, 'id', '?')} has no title")

        number = getattr(comic, "issue_number", None)
        images = getattr(comic, "images", None) or []
        cover = None
        if images:
            first = images[0]
            cover = getattr(first, "path", None)
            if cover:
                cover = f"{cover}.jpg"

        fmt = classify_format(title=title, format_hint=getattr(comic, "format", None),
                              number=str(number) if number is not None else None)

        return NormalizedRelease.from_raw(
            publisher="Marvel Comics",
            source_series_title=base_title,
            raw_issue_number=str(number) if number is not None else None,
            release_date=_onsale_date(comic),
            source_name=self.name,
            source_id=str(getattr(comic, "id", "")),
            series_start_year=getattr(series, "start_year", None) if series else None,
            cover_url=cover,
            product_url=next(
                (getattr(u, "url", None) for u in (getattr(comic, "urls", None) or [])
                 if getattr(u, "type", None) == "detail"),
                None,
            ),
            format=fmt,
        )

    def fetch(self, window_start: date, window_end: date) -> Iterable[NormalizedRelease]:
        try:
            api = self._api()
        except Exception as exc:
            raise SourceError(f"could not initialise Marvel client: {exc}") from exc

        date_range = f"{window_start.isoformat()},{window_end.isoformat()}"
        params = {
            "format": "comic",
            "formatType": "comic",       # excludes collections at the source
            "noVariants": True,           # let Marvel drop variant covers
            "dateRange": date_range,
            "limit": 100,
        }
        try:
            comics = api.comics_list(params)
        except Exception as exc:
            raise SourceError(f"Marvel comics_list failed: {exc}") from exc

        for comic in comics:
            try:
                release = self._map_comic(comic)
            except SourceError as exc:
                log.warning("skip_malformed_marvel_comic", extra={"error": str(exc)})
                continue
            if release is None:
                continue
            if release.release_date and not (
                window_start <= release.release_date <= window_end
            ):
                continue
            yield release
