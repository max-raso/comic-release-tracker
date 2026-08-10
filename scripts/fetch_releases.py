"""One-off ingestion run. Fetches from enabled sources and upserts releases.

Usage:
    python scripts/fetch_releases.py
"""

from comic_tracker.config import get_settings
from comic_tracker.database import init_db
from comic_tracker.logging_config import configure_logging
from comic_tracker.services.ingestion import run_ingestion


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    init_db(settings)
    report = run_ingestion(settings)
    print(
        f"Inserted={report.inserted} updated={report.updated} "
        f"review={report.review} date_changes={report.date_changes} "
        f"excluded={report.skipped_excluded} unmatched={report.skipped_unmatched}"
    )
    for outcome in report.sources:
        status = outcome.error or "ok"
        print(f"  source {outcome.source}: fetched={outcome.fetched} ({status})")


if __name__ == "__main__":
    main()
