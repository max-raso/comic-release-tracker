"""String normalisation, issue-number parsing, and product-format classification.

This module is deliberately dependency-free (standard library only) so the most
error-prone logic in the application can be unit-tested without a database,
network access, or third-party packages installed.

Nothing here talks to a data source or the database; it operates purely on the
string fields that adapters extract from a source record.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

# --------------------------------------------------------------------------- #
# Publisher normalisation
# --------------------------------------------------------------------------- #

_PUBLISHER_ALIASES = {
    "marvel": "Marvel Comics",
    "marvel comics": "Marvel Comics",
    "marvel worldwide": "Marvel Comics",
    "dc": "DC Comics",
    "dc comics": "DC Comics",
    "dc entertainment": "DC Comics",
    "detective comics": "DC Comics",  # legacy formal name
}

SUPPORTED_PUBLISHERS = ("Marvel Comics", "DC Comics")


def normalise_publisher(raw: str | None) -> str | None:
    """Map a source's publisher label to a canonical publisher name.

    Returns None when the publisher is not one we support, so the ingestion
    filter can drop the record early.
    """
    if not raw:
        return None
    key = re.sub(r"\s+", " ", raw.strip().lower())
    return _PUBLISHER_ALIASES.get(key)


# --------------------------------------------------------------------------- #
# Title normalisation
# --------------------------------------------------------------------------- #

# Tokens that appear as trailing product descriptors rather than part of the
# series identity. Stripped only from the *end* of a title during normalisation.
_TRAILING_DESCRIPTORS = (
    "variant",
    "variant cover",
    "director's cut",
    "facsimile edition",
    "facsimile",
    "2nd printing",
    "second printing",
    "3rd printing",
    "third printing",
    "reprint",
)

_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalise_title(raw: str | None) -> str:
    """Return a canonical, comparable form of a series title.

    - lower-cased, accent-stripped, ASCII punctuation collapsed to spaces
    - leading articles ("the ") removed
    - "&" -> "and", volume markers folded ("vol. 2" -> "vol 2")
    - trailing product descriptors (variant, 2nd printing, ...) removed
    - collapsed whitespace

    It intentionally does NOT strip the volume/year because different volumes
    must stay distinguishable (see matching.py).
    """
    if not raw:
        return ""
    text = _strip_accents(raw).lower()
    text = text.replace("&", " and ")
    # A hash-prefixed number is always an issue number, never part of the series
    # identity: "X-Men #1 Variant" -> the series is "X-Men".
    text = re.sub(r"#\s*\d+(?:\.\d+)?[a-z]{0,4}\b", " ", text)
    # unify various dashes and punctuation to spaces
    text = re.sub(r"[#\u2010-\u2015\-_/:;,.!?'\"()\[\]{}]", " ", text)
    text = re.sub(r"\bvol\b\.?", "vol", text)
    text = re.sub(r"\bvolume\b", "vol", text)
    text = re.sub(r"\s+", " ", text).strip()

    # strip trailing descriptors iteratively (e.g. "... variant 2nd printing")
    changed = True
    while changed:
        changed = False
        for descriptor in _TRAILING_DESCRIPTORS:
            if text.endswith(" " + descriptor) or text == descriptor:
                text = text[: -len(descriptor)].strip()
                changed = True
    # remove a leading article
    text = re.sub(r"^(the|a|an)\s+", "", text)
    # fold trailing roman numerals used as volume markers ("spider man iii")
    parts = text.split()
    if parts and parts[-1] in _ROMAN and len(parts) > 1:
        parts[-1] = _ROMAN[parts[-1]]
        text = " ".join(parts)
    return text.strip()


def title_tokens(raw: str | None) -> frozenset[str]:
    """Token set of a normalised title, for token-based similarity."""
    return frozenset(normalise_title(raw).split())


# --------------------------------------------------------------------------- #
# Issue-number parsing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class IssueNumber:
    """A parsed issue number split into a comparable numeric part and suffix.

    Examples
    --------
    "8"        -> value="8",  suffix=None
    "8.1"      -> value="8.1", suffix=None       (decimal issue)
    "1AU"      -> value="1",  suffix="AU"        (lettered legacy/event issue)
    "LGY #900" -> value="900", suffix="LGY"      (legacy numbering)
    """

    value: str | None
    suffix: str | None
    raw: str

    @property
    def sort_key(self) -> tuple[float, str]:
        try:
            numeric = float(self.value) if self.value is not None else float("inf")
        except ValueError:
            numeric = float("inf")
        return (numeric, self.suffix or "")


_ISSUE_RE = re.compile(
    r"""
    ^\s*
    (?P<lgy>lgy[\s#:]*)?            # optional legacy marker
    \#?\s*
    (?P<num>\d+(?:\.\d+)?)?         # numeric part, allows decimals
    \s*
    (?P<suffix>[A-Za-z]{1,4})?      # short alpha suffix e.g. AU, DX
    \s*$
    """,
    re.VERBOSE | re.IGNORECASE,
)


def parse_issue_number(raw: str | None) -> IssueNumber:
    """Parse a messy issue-number string into value + suffix.

    Falls back to (None, None) when nothing numeric can be found, which the
    caller can treat as a malformed record.
    """
    if raw is None:
        return IssueNumber(value=None, suffix=None, raw="")
    text = str(raw).strip()
    if not text:
        return IssueNumber(value=None, suffix=None, raw=text)

    match = _ISSUE_RE.match(text)
    if not match or match.group("num") is None:
        # Sometimes the number is embedded: "Amazing Spider-Man #8.1"
        embedded = re.search(r"#\s*(\d+(?:\.\d+)?)\s*([A-Za-z]{1,4})?", text)
        if embedded:
            return IssueNumber(
                value=embedded.group(1),
                suffix=(embedded.group(2) or None),
                raw=text,
            )
        return IssueNumber(value=None, suffix=None, raw=text)

    suffix = match.group("suffix")
    if match.group("lgy"):
        suffix = "LGY"
    return IssueNumber(
        value=match.group("num"),
        suffix=(suffix.upper() if suffix else None),
        raw=text,
    )


# --------------------------------------------------------------------------- #
# Product-format classification
# --------------------------------------------------------------------------- #


class FormatKind(str, Enum):
    STANDARD = "standard"          # ordinary single issue
    ANNUAL = "annual"
    SPECIAL = "special"            # special / one-shot
    VARIANT = "variant"            # variant cover of a single issue
    SECOND_PRINTING = "second_printing"
    FACSIMILE = "facsimile"
    COLLECTED = "collected"        # TPB / HC / omnibus / GN -> always excluded
    UNKNOWN = "unknown"


# Order matters: the first pattern that matches wins.
_FORMAT_PATTERNS: tuple[tuple[FormatKind, re.Pattern[str]], ...] = (
    (
        FormatKind.COLLECTED,
        re.compile(
            r"\b(tpb|trade paperback|hardcover|\bhc\b|omnibus|graphic novel|"
            r"\bogn\b|epic collection|complete collection|deluxe edition|"
            r"compendium|box set|slipcase|library edition|absolute edition|"
            r"the deluxe|collected edition|masterworks)\b",
            re.IGNORECASE,
        ),
    ),
    (FormatKind.FACSIMILE, re.compile(r"\bfacsimile\b", re.IGNORECASE)),
    (
        FormatKind.SECOND_PRINTING,
        re.compile(r"\b(\d+(?:st|nd|rd|th)\s+printing|reprint)\b", re.IGNORECASE),
    ),
    (FormatKind.ANNUAL, re.compile(r"\bannual\b", re.IGNORECASE)),
    (
        FormatKind.SPECIAL,
        re.compile(r"\b(one[\s-]?shot|special|giant[\s-]?size)\b", re.IGNORECASE),
    ),
    (
        FormatKind.VARIANT,
        re.compile(
            r"\b(variant|cover [b-z]\b|virgin cover|\d+:\d+\s*(ratio|variant)?)\b",
            re.IGNORECASE,
        ),
    ),
)


def classify_format(
    title: str | None,
    format_hint: str | None = None,
    number: str | None = None,
) -> FormatKind:
    """Classify a source record by inspecting its title, an optional format
    string from the source, and the issue number.

    The title and the source's own format label are both searched because
    different sources put the descriptor in different places.
    """
    haystack = " ".join(part for part in (title, format_hint, number) if part)
    if not haystack.strip():
        return FormatKind.UNKNOWN
    for kind, pattern in _FORMAT_PATTERNS:
        if pattern.search(haystack):
            return kind
    return FormatKind.STANDARD


# Formats that are single issues we may care about (subject to per-series config).
SINGLE_ISSUE_FORMATS = frozenset(
    {FormatKind.STANDARD, FormatKind.ANNUAL, FormatKind.SPECIAL, FormatKind.VARIANT}
)

# Formats that are never a trackable single issue for the MVP.
EXCLUDED_FORMATS = frozenset(
    {FormatKind.COLLECTED, FormatKind.FACSIMILE, FormatKind.SECOND_PRINTING}
)


def is_single_issue(
    kind: FormatKind,
    *,
    include_annuals: bool,
    include_specials: bool,
) -> bool:
    """Decide whether a classified record counts as a trackable single issue
    given the tracked-series configuration."""
    if kind in EXCLUDED_FORMATS or kind == FormatKind.UNKNOWN:
        return False
    if kind == FormatKind.ANNUAL:
        return include_annuals
    if kind == FormatKind.SPECIAL:
        return include_specials
    # STANDARD and VARIANT are single issues; variant consolidation is handled
    # later in the ingestion pipeline, not here.
    return True
