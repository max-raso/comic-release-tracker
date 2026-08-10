"""Build and send (or preview) email alerts.

Usage:
    python scripts/send_digest.py                 # respects EMAIL_DRY_RUN
    python scripts/send_digest.py --send          # force real send
    python scripts/send_digest.py --kinds digest  # only the weekly digest
"""

import argparse

from comic_tracker.alerts import run_alerts
from comic_tracker.config import get_settings
from comic_tracker.database import init_db
from comic_tracker.logging_config import configure_logging


def main() -> None:
    parser = argparse.ArgumentParser(description="Send or preview comic alerts")
    parser.add_argument("--send", action="store_true", help="force a real send")
    parser.add_argument(
        "--kinds",
        nargs="+",
        default=["digest", "reminder", "date_change"],
        choices=["digest", "reminder", "date_change"],
    )
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    init_db(settings)

    dry_run = None if not args.send else False
    results = run_alerts(settings, kinds=tuple(args.kinds), dry_run=dry_run)
    for kind, status in results.items():
        print(f"{kind}: {status}")


if __name__ == "__main__":
    main()
