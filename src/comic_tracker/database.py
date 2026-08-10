"""Database engine, session lifecycle, and table creation.

SQLite is created lazily. ``init_db`` creates every table from the SQLModel
metadata, so there is no separate migration tool to run for the MVP; the schema
in ``models.py`` is the single source of truth.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine, select

from .config import Settings, get_settings
from .logging_config import get_logger
from .models import AppSetting, utcnow

log = get_logger("comic_tracker.db")

_engine: Optional[Engine] = None


def _enable_sqlite_fk(engine: Engine) -> None:
    """SQLite ignores foreign keys unless explicitly enabled per connection."""

    @event.listens_for(engine, "connect")
    def _set_pragma(dbapi_conn, _record):  # noqa: ANN001
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_engine(settings: Settings | None = None) -> Engine:
    global _engine
    if _engine is None:
        settings = settings or get_settings()
        _engine = create_engine(
            settings.database_url,
            echo=False,
            connect_args={"check_same_thread": False}
            if settings.database_url.startswith("sqlite")
            else {},
        )
        if settings.database_url.startswith("sqlite"):
            _enable_sqlite_fk(_engine)
    return _engine


def init_db(settings: Settings | None = None) -> None:
    """Create all tables. Safe to call repeatedly (idempotent)."""
    engine = get_engine(settings)
    # Import side effect: ensure all table classes are registered on metadata.
    from . import models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    log.info("db_initialised", extra={"url": str(engine.url)})


@contextmanager
def session_scope(settings: Settings | None = None) -> Iterator[Session]:
    """Transactional session context manager."""
    engine = get_engine(settings)
    session = Session(engine)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Small key/value settings store (used for e.g. last successful ingest time)
# --------------------------------------------------------------------------- #


def set_app_setting(session: Session, key: str, value: str) -> None:
    existing = session.get(AppSetting, key)
    if existing:
        existing.value = value
        existing.updated_at = utcnow()
        session.add(existing)
    else:
        session.add(AppSetting(key=key, value=value))


def get_app_setting(session: Session, key: str, default: str | None = None) -> str | None:
    row = session.get(AppSetting, key)
    return row.value if row else default


def reset_engine() -> None:
    """Drop the cached engine (used by tests that swap databases)."""
    global _engine
    _engine = None
