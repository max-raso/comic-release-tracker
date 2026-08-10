"""Shared pytest fixtures.

Each test gets an isolated SQLite database in a temp directory and a Settings
object wired to the bundled JSON fixture, with only the offline fixture source
enabled. No network or credentials are ever required to run the suite.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlmodel import Session

from comic_tracker import config as config_module
from comic_tracker import database
from comic_tracker.config import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "metron_sample.json"

TRACKED_YAML = """
series:
  - publisher: Marvel Comics
    title: The Amazing Spider-Man
    year: 2022
    aliases: ["ASM"]
    include_annuals: true
  - publisher: Marvel Comics
    title: Immortal X-Men
    year: 2022
    include_specials: true
  - publisher: DC Comics
    title: Batman
    year: 2016
    include_annuals: true
  - publisher: DC Comics
    title: Detective Comics
    year: 2016
    aliases: ["'Tec"]
  - publisher: DC Comics
    title: Absolute Batman
    year: 2024
    consolidate_variants: false
"""


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    tracked = tmp_path / "tracked_series.yaml"
    tracked.write_text(TRACKED_YAML, encoding="utf-8")
    s = Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        tracked_series_path=tracked,
        fixture_path=FIXTURE,
        enable_fixture_source=True,
        enable_metron=False,
        enable_marvel=False,
        email_dry_run=True,
        timezone="Europe/London",
    )
    # Point the cached accessor and engine at this test's settings.
    config_module._settings = s
    database.reset_engine()
    database.init_db(s)
    yield s
    database.reset_engine()
    config_module._settings = None


@pytest.fixture()
def session(settings: Settings) -> Session:
    engine = database.get_engine(settings)
    with Session(engine) as s:
        yield s
