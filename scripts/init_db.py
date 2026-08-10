"""Initialise the database (create all tables). Idempotent."""

from comic_tracker.config import get_settings
from comic_tracker.database import init_db
from comic_tracker.logging_config import configure_logging


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    init_db(settings)
    print(f"Database ready at {settings.database_url}")


if __name__ == "__main__":
    main()
