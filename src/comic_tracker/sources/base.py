"""Source-adapter interface and factory.

Every data source implements ``SourceAdapter`` and returns a stream of
``NormalizedRelease`` objects for a date window. Because the rest of the
pipeline only ever sees ``NormalizedRelease``, sources are fully interchangeable
and new ones (another publisher, a retailer feed, an HTML page) can be added by
writing one class and registering it here — nothing downstream changes.
"""

from __future__ import annotations

import abc
from datetime import date
from typing import Iterable

from ..config import Settings
from ..logging_config import get_logger
from ..models import NormalizedRelease

log = get_logger("comic_tracker.sources")


class SourceError(RuntimeError):
    """Raised by an adapter when a fetch fails. Ingestion catches this per
    source so one failing source never aborts the whole run."""


class SourceAdapter(abc.ABC):
    #: short, stable machine name stored on each release (e.g. "metron").
    name: str = "base"

    #: "official" | "community" | "retailer" | "distributor" | "fixture"
    kind: str = "unknown"

    @abc.abstractmethod
    def available(self) -> bool:
        """Return True when the adapter has what it needs to run (credentials,
        fixture file, etc.). Ingestion skips unavailable adapters."""

    @abc.abstractmethod
    def fetch(self, window_start: date, window_end: date) -> Iterable[NormalizedRelease]:
        """Yield normalised releases whose store date falls in the window.

        Adapters should raise ``SourceError`` on failure rather than returning
        partial/garbage data.
        """


def build_adapters(settings: Settings) -> list[SourceAdapter]:
    """Instantiate the adapters enabled in settings, in priority order.

    Imports are local so that enabling one source never forces the optional
    dependencies of another to be installed.
    """
    adapters: list[SourceAdapter] = []

    if settings.enable_metron:
        from .primary_source import MetronSource

        adapters.append(MetronSource(settings))

    if settings.enable_marvel:
        from .secondary_source import MarvelSource

        adapters.append(MarvelSource(settings))

    if settings.enable_fixture_source:
        from .fixture_source import FixtureSource

        adapters.append(FixtureSource(settings))

    if not adapters:
        log.warning("no_sources_enabled")
    return adapters
