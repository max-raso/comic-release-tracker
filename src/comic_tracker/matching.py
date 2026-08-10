"""Match a source record's series title to a configured tracked series.

Like ``normalisation``, this module is standard-library only so it can be tested
exhaustively without a database or network. It takes plain values (titles,
years, aliases) rather than ORM objects, which keeps the algorithm isolated and
easy to reason about.

Matching strategy (in priority order):

1. Explicit alias match          -> confidence 1.00, auto-accept
2. Exact normalised-title match  -> confidence 0.95, reconciled against volume year
3. Fuzzy token similarity        -> score-dependent: auto / review / reject

A volume-year mismatch never silently merges two different volumes with the same
title; it downgrades the result to the review queue instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
from enum import Enum

from .normalisation import normalise_title, title_tokens

# Thresholds (tunable). Kept as module constants so tests can reference them.
AUTO_ACCEPT = 0.90
REVIEW_FLOOR = 0.72


class MatchStatus(str, Enum):
    AUTO = "auto"          # confident enough to accept automatically
    REVIEW = "review"      # plausible but must be confirmed by a human
    REJECTED = "rejected"  # not a match for any tracked series


@dataclass(frozen=True)
class TrackedSeriesKey:
    """The subset of a tracked-series configuration that matching needs."""

    series_id: int
    publisher: str
    preferred_title: str
    aliases: tuple[str, ...] = ()
    start_year: int | None = None

    @property
    def normalised_title(self) -> str:
        return normalise_title(self.preferred_title)

    @property
    def normalised_aliases(self) -> frozenset[str]:
        return frozenset(normalise_title(a) for a in self.aliases)


@dataclass(frozen=True)
class MatchResult:
    series_id: int | None
    confidence: float
    reason: str
    status: MatchStatus
    reviewed_candidates: tuple[int, ...] = field(default=())


def _token_similarity(a: str, b: str) -> float:
    """Blend a token-set Jaccard score with a sequence ratio.

    Using both means "Batman" vs "Batman (2016)" scores high on tokens even if
    the raw ratio is dragged down, while "X-Men" vs "X-Force" is kept apart
    because the token sets differ.
    """
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return 0.0
    jaccard = len(ta & tb) / len(ta | tb)
    seq = SequenceMatcher(None, normalise_title(a), normalise_title(b)).ratio()
    return round(0.6 * jaccard + 0.4 * seq, 4)


def _year_agrees(record_year: int | None, series_year: int | None) -> bool | None:
    """Return True/False if both years are known, else None (unknown)."""
    if record_year is None or series_year is None:
        return None
    return record_year == series_year


def match_series(
    *,
    source_title: str,
    record_publisher: str,
    record_start_year: int | None,
    tracked: list[TrackedSeriesKey],
) -> MatchResult:
    """Match one source record's series against the tracked-series list."""
    norm_source = normalise_title(source_title)
    if not norm_source:
        return MatchResult(None, 0.0, "empty-title", MatchStatus.REJECTED)

    # Only consider tracked series from the same publisher.
    candidates = [t for t in tracked if t.publisher == record_publisher]
    if not candidates:
        return MatchResult(None, 0.0, "no-candidate-for-publisher", MatchStatus.REJECTED)

    # 1+2) Strong candidates: matched by explicit alias or by exact normalised
    # title. Both are high-trust signals, but a known volume year must always be
    # able to disambiguate (and to veto) them, so they are reconciled together
    # rather than short-circuiting.
    strong: list[tuple[TrackedSeriesKey, str]] = []
    for t in candidates:
        if norm_source in t.normalised_aliases:
            strong.append((t, "alias"))
        elif t.normalised_title == norm_source:
            strong.append((t, "title-exact"))

    if strong:
        # If the record's year is known, prefer candidates whose year agrees and
        # drop candidates whose year explicitly disagrees.
        agreeing = [(t, why) for t, why in strong
                    if _year_agrees(record_start_year, t.start_year) is True]
        not_disagreeing = [(t, why) for t, why in strong
                           if _year_agrees(record_start_year, t.start_year) is not False]

        if len(agreeing) == 1:
            t, why = agreeing[0]
            conf = 1.0 if why == "alias" else 0.97
            return MatchResult(t.series_id, conf, f"{why}+year", MatchStatus.AUTO)
        if not agreeing and len(not_disagreeing) == 1:
            t, why = not_disagreeing[0]
            conf = 1.0 if why == "alias" else 0.95
            return MatchResult(t.series_id, conf, why, MatchStatus.AUTO)
        if not not_disagreeing:
            # Every strong candidate's year contradicts the record.
            t, why = strong[0]
            return MatchResult(t.series_id, 0.60, f"{why}-but-year-differs",
                               MatchStatus.REVIEW,
                               reviewed_candidates=tuple(s.series_id for s, _ in strong))
        # Multiple plausible volumes and the year cannot pick one -> review.
        return MatchResult(
            None,
            0.55,
            "ambiguous-volume(same-title-multiple-volumes)",
            MatchStatus.REVIEW,
            reviewed_candidates=tuple(t.series_id for t, _ in not_disagreeing),
        )

    # 3) Fuzzy similarity.
    scored = sorted(
        ((_token_similarity(source_title, t.preferred_title), t) for t in candidates),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0

    if best_score >= AUTO_ACCEPT and (best_score - runner_up) >= 0.05:
        agrees = _year_agrees(record_start_year, best.start_year)
        if agrees is False:
            return MatchResult(best.series_id, best_score * 0.7,
                               "fuzzy-high-but-year-differs", MatchStatus.REVIEW,
                               reviewed_candidates=(best.series_id,))
        return MatchResult(best.series_id, best_score, "fuzzy-high", MatchStatus.AUTO)

    if best_score >= REVIEW_FLOOR:
        return MatchResult(
            best.series_id,
            best_score,
            "fuzzy-uncertain",
            MatchStatus.REVIEW,
            reviewed_candidates=tuple(t.series_id for _, t in scored if _ >= REVIEW_FLOOR),
        )

    return MatchResult(None, best_score, "below-threshold", MatchStatus.REJECTED)
