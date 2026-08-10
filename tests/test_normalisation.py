"""Unit tests for the pure-logic normalisation module (no DB, no network)."""

from comic_tracker.normalisation import (
    FormatKind,
    classify_format,
    is_single_issue,
    normalise_publisher,
    normalise_title,
    parse_issue_number,
)


def test_title_strips_articles_and_punctuation():
    assert normalise_title("The Amazing Spider-Man") == "amazing spider man"
    assert normalise_title("Batman & Robin") == "batman and robin"


def test_title_strips_hash_issue_number_and_variant():
    assert normalise_title("X-Men #1 Variant") == "x men"
    assert normalise_title("Amazing Spider-Man #8.1") == "amazing spider man"


def test_title_keeps_volume_marker():
    assert normalise_title("Batman (Vol. 3)") == "batman vol 3"


def test_publisher_canonicalisation():
    assert normalise_publisher("MARVEL") == "Marvel Comics"
    assert normalise_publisher("DC Entertainment") == "DC Comics"
    assert normalise_publisher("Image Comics") is None


def test_issue_number_variants():
    assert parse_issue_number("8").value == "8"
    dec = parse_issue_number("8.1")
    assert dec.value == "8.1" and dec.suffix is None
    au = parse_issue_number("1AU")
    assert au.value == "1" and au.suffix == "AU"
    lgy = parse_issue_number("LGY #900")
    assert lgy.value == "900" and lgy.suffix == "LGY"
    assert parse_issue_number("").value is None
    assert parse_issue_number(None).value is None


def test_format_classification():
    assert classify_format("Amazing Spider-Man #8") == FormatKind.STANDARD
    assert classify_format("ASM Annual #1", "Annual") == FormatKind.ANNUAL
    assert classify_format("ASM #1", "Variant") == FormatKind.VARIANT
    assert classify_format("Batman #150", "2nd Printing") == FormatKind.SECOND_PRINTING
    assert classify_format("Batman: Court of Owls TPB") == FormatKind.COLLECTED
    assert classify_format("Spider-Man Omnibus HC") == FormatKind.COLLECTED
    assert classify_format("Fantastic Four #1 Facsimile Edition") == FormatKind.FACSIMILE
    assert classify_format("The Lost Special One-Shot") == FormatKind.SPECIAL


def test_is_single_issue_respects_config():
    assert is_single_issue(FormatKind.STANDARD, include_annuals=False, include_specials=False)
    assert not is_single_issue(FormatKind.ANNUAL, include_annuals=False, include_specials=False)
    assert is_single_issue(FormatKind.ANNUAL, include_annuals=True, include_specials=False)
    assert not is_single_issue(FormatKind.COLLECTED, include_annuals=True, include_specials=True)
    assert not is_single_issue(FormatKind.SECOND_PRINTING, include_annuals=True, include_specials=True)
