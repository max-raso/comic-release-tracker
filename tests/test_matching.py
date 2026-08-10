"""Unit tests for the pure-logic matching module (no DB, no network)."""

from comic_tracker.matching import MatchStatus, TrackedSeriesKey, match_series

TRACKED = [
    TrackedSeriesKey(1, "Marvel Comics", "The Amazing Spider-Man",
                     ("ASM", "Amazing Spider-Man"), 2022),
    TrackedSeriesKey(2, "Marvel Comics", "The Amazing Spider-Man", (), 2018),
    TrackedSeriesKey(3, "DC Comics", "Batman", ("The Bat",), 2016),
]


def _match(title, publisher, year):
    return match_series(source_title=title, record_publisher=publisher,
                        record_start_year=year, tracked=TRACKED)


def test_alias_match():
    r = _match("ASM", "Marvel Comics", 2022)
    assert r.series_id == 1 and r.status == MatchStatus.AUTO
    assert r.reason.startswith("alias")


def test_two_volumes_disambiguated_by_year():
    assert _match("Amazing Spider-Man", "Marvel Comics", 2018).series_id == 2
    assert _match("Amazing Spider-Man", "Marvel Comics", 2022).series_id == 1


def test_two_volumes_without_year_go_to_review():
    r = _match("Amazing Spider-Man", "Marvel Comics", None)
    assert r.status == MatchStatus.REVIEW and r.series_id is None


def test_exact_title_wrong_year_is_review():
    r = _match("Batman", "DC Comics", 1999)
    assert r.status == MatchStatus.REVIEW


def test_clean_match():
    r = _match("Batman", "DC Comics", 2016)
    assert r.series_id == 3 and r.status == MatchStatus.AUTO


def test_wrong_publisher_rejected():
    assert _match("Batman", "Marvel Comics", None).status == MatchStatus.REJECTED


def test_unrelated_title_rejected():
    assert _match("Moon Knight", "Marvel Comics", 2021).status == MatchStatus.REJECTED
