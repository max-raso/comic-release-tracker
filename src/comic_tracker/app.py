"""Streamlit dashboard.

Run with:  streamlit run src/comic_tracker/app.py

Shows the upcoming schedule, per-series breakdown, recent releases, release-date
changes, and a review queue for uncertain matches; lets you mark issues
purchased/read, confirm or reject review items, and trigger an ingest or an
email preview. A staleness banner warns when data hasn't refreshed recently.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import streamlit as st
from sqlmodel import Session, select

from comic_tracker.alerts import run_alerts
from comic_tracker.config import get_settings
from comic_tracker.database import get_app_setting, get_engine, init_db
from comic_tracker.models import Release, ReleaseDateChange, ReviewStatus, TrackedSeries
from comic_tracker.services.ingestion import run_ingestion

st.set_page_config(page_title="Comic Release Tracker", layout="wide")
settings = get_settings()
init_db(settings)
engine = get_engine(settings)
TZ = ZoneInfo(settings.timezone)


def _today() -> date:
    return datetime.now(TZ).date()


def _session() -> Session:
    return Session(engine)


# --------------------------------------------------------------------------- #
# Staleness banner
# --------------------------------------------------------------------------- #

with _session() as s:
    last_success = get_app_setting(s, "last_success_at")

if last_success:
    age = datetime.now(tz=ZoneInfo("UTC")) - datetime.fromisoformat(last_success)
    if age > timedelta(days=2):
        st.warning(
            f"Data may be stale — last successful refresh was "
            f"{age.days} day(s) ago. Run an ingest to update.",
            icon="⚠️",
        )
else:
    st.info("No successful ingest yet. Use **Refresh data** in the sidebar.", icon="ℹ️")


# --------------------------------------------------------------------------- #
# Sidebar: actions + filters
# --------------------------------------------------------------------------- #

st.sidebar.header("Actions")
if st.sidebar.button("🔄 Refresh data (ingest)"):
    with st.spinner("Ingesting…"):
        report = run_ingestion(settings)
    st.sidebar.success(
        f"+{report.inserted} new, {report.updated} updated, "
        f"{report.review} to review, {report.date_changes} date change(s)."
    )
    for outcome in report.sources:
        label = "ok" if outcome.error is None else f"error: {outcome.error}"
        st.sidebar.caption(f"{outcome.source}: {outcome.fetched} fetched ({label})")

if st.sidebar.button("✉️ Preview emails (dry-run)"):
    results = run_alerts(settings, dry_run=True)
    st.sidebar.success(f"Previews written: {results}")

st.sidebar.header("Filters")
with _session() as s:
    publishers = sorted({r.publisher for r in s.exec(select(Release)).all()})
    series_names = sorted({r.canonical_series_title for r in s.exec(select(Release)).all()})

sel_publishers = st.sidebar.multiselect("Publisher", publishers, default=publishers)
sel_series = st.sidebar.multiselect("Series", series_names)
horizon = st.sidebar.slider("Upcoming horizon (days)", 7, 90, settings.upcoming_days)


def _apply_filters(rows: list[Release]) -> list[Release]:
    out = rows
    if sel_publishers:
        out = [r for r in out if r.publisher in sel_publishers]
    if sel_series:
        out = [r for r in out if r.canonical_series_title in sel_series]
    return out


# --------------------------------------------------------------------------- #
# Header + this/next week summary
# --------------------------------------------------------------------------- #

st.title("📚 Comic Release Tracker")
today = _today()
week_end = today + timedelta(days=7)
next_week_end = today + timedelta(days=14)

with _session() as s:
    visible = [
        r
        for r in s.exec(
            select(Release).where(
                Release.review_status.in_(  # type: ignore[attr-defined]
                    (ReviewStatus.AUTO.value, ReviewStatus.CONFIRMED.value)
                )
            )
        ).all()
    ]

visible = _apply_filters(visible)
this_week = [r for r in visible if r.release_date and today <= r.release_date <= week_end]
next_week = [
    r for r in visible if r.release_date and week_end < r.release_date <= next_week_end
]

c1, c2, c3 = st.columns(3)
c1.metric("This week", len(this_week))
c2.metric("Next week", len(next_week))
c3.metric("Tracked (visible)", len(visible))


def _release_table(rows: list[Release]) -> list[dict]:
    return [
        {
            "Date": r.release_date.isoformat() if r.release_date else "TBD",
            "Publisher": r.publisher,
            "Series": r.canonical_series_title,
            "#": f"{r.issue_number or '?'}{(' ' + r.issue_suffix) if r.issue_suffix else ''}",
            "Format": r.format,
            "Purchased": r.is_purchased,
            "Read": r.is_read,
            "Confidence": round(r.match_confidence, 2),
        }
        for r in sorted(rows, key=lambda x: (x.release_date or date.max,
                                             x.canonical_series_title))
    ]


tab_sched, tab_series, tab_recent, tab_changes, tab_review = st.tabs(
    ["Upcoming", "By series", "Recent", "Date changes", "Review queue"]
)

# --- Upcoming (calendar) ---
with tab_sched:
    horizon_end = today + timedelta(days=horizon)
    upcoming = [r for r in visible if r.release_date and today <= r.release_date <= horizon_end]
    st.subheader(f"Calendar — {today:%b} {today.day} to {horizon_end:%b} {horizon_end.day}")

    by_date: dict[date, list[Release]] = {}
    for r in upcoming:
        by_date.setdefault(r.release_date, []).append(r)

    week_start = today - timedelta(days=today.weekday())  # Monday of this week
    week_end_last = horizon_end + timedelta(days=(6 - horizon_end.weekday()))  # Sunday of last week
    num_weeks = (week_end_last - week_start).days // 7 + 1

    header_cols = st.columns(7)
    for col, label in zip(header_cols, ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
        col.markdown(f"**{label}**")

    day_cursor = week_start
    max_badges = 3
    for _ in range(num_weeks):
        cols = st.columns(7)
        for col in cols:
            in_range = today <= day_cursor <= horizon_end
            is_today = day_cursor == today
            day_releases = sorted(
                by_date.get(day_cursor, []), key=lambda x: x.canonical_series_title
            )
            box_style = "border-radius:6px;padding:4px;min-height:76px;"
            box_style += "background-color:rgba(31,111,235,0.15);" if is_today else ""
            box_style += "" if in_range else "opacity:0.35;"
            parts = [f"<div style='{box_style}'>"]
            parts.append(
                f"<div style='font-size:0.8em;font-weight:{'700' if is_today else '400'}'>"
                f"{day_cursor:%b} {day_cursor.day}</div>"
            )
            for r in day_releases[:max_badges]:
                parts.append(
                    f"<div style='font-size:0.75em'>📕 {r.canonical_series_title} "
                    f"#{r.issue_number or '?'}</div>"
                )
            if len(day_releases) > max_badges:
                parts.append(
                    f"<div style='font-size:0.7em'>+{len(day_releases) - max_badges} more</div>"
                )
            parts.append("</div>")
            col.markdown("".join(parts), unsafe_allow_html=True)
            day_cursor += timedelta(days=1)

    with st.expander("Full list (table)"):
        if upcoming:
            st.dataframe(_release_table(upcoming), use_container_width=True, hide_index=True)
        else:
            st.write("Nothing scheduled in this window.")

# --- By series ---
with tab_series:
    by_series: dict[str, list[Release]] = {}
    for r in visible:
        by_series.setdefault(r.canonical_series_title, []).append(r)
    for name in sorted(by_series):
        rows = by_series[name]
        with st.expander(f"{name} ({len(rows)})"):
            st.dataframe(_release_table(rows), use_container_width=True, hide_index=True)
            # Purchased/read toggles per issue.
            for r in sorted(rows, key=lambda x: (x.release_date or date.max)):
                label = (
                    f"{r.canonical_series_title} #{r.issue_number or '?'}"
                    f"{(' ' + r.issue_suffix) if r.issue_suffix else ''}"
                )
                a, b = st.columns(2)
                if a.checkbox(f"Purchased — {label}", value=r.is_purchased, key=f"p{r.id}"):
                    if not r.is_purchased:
                        with _session() as s:
                            row = s.get(Release, r.id)
                            row.is_purchased = True
                            s.add(row)
                            s.commit()
                if b.checkbox(f"Read — {label}", value=r.is_read, key=f"r{r.id}"):
                    if not r.is_read:
                        with _session() as s:
                            row = s.get(Release, r.id)
                            row.is_read = True
                            s.add(row)
                            s.commit()

# --- Recent ---
with tab_recent:
    start = today - timedelta(days=settings.recent_days)
    recent = [r for r in visible if r.release_date and start <= r.release_date < today]
    st.subheader(f"Released in the last {settings.recent_days} days")
    st.dataframe(_release_table(recent), use_container_width=True, hide_index=True)

# --- Date changes ---
with tab_changes:
    with _session() as s:
        changes = s.exec(
            select(ReleaseDateChange).order_by(ReleaseDateChange.detected_at.desc())
        ).all()
        rows = []
        for ch in changes:
            rel = s.get(Release, ch.release_id)
            if rel is None:
                continue
            rows.append(
                {
                    "Series": rel.canonical_series_title,
                    "#": rel.issue_number,
                    "Old date": ch.old_date.isoformat() if ch.old_date else "—",
                    "New date": ch.new_date.isoformat() if ch.new_date else "—",
                    "Detected": ch.detected_at.date().isoformat(),
                    "Alerted": ch.alerted,
                }
            )
    st.subheader("Release-date changes")
    st.dataframe(rows, use_container_width=True, hide_index=True) if rows else st.write(
        "No date changes recorded."
    )

# --- Review queue ---
with tab_review:
    st.subheader("Uncertain matches awaiting review")
    with _session() as s:
        review_rows = s.exec(
            select(Release).where(Release.review_status == ReviewStatus.REVIEW.value)
        ).all()
        tracked = {t.id: t for t in s.exec(select(TrackedSeries)).all()}
    if not review_rows:
        st.write("Nothing to review. 🎉")
    for r in review_rows:
        st.markdown(
            f"**{r.source_series_title}** #{r.issue_number or '?'} "
            f"({r.publisher}, {r.series_start_year or 'year?'}) — "
            f"reason: `{r.match_reason}`, confidence {r.match_confidence:.2f}"
        )
        col1, col2 = st.columns(2)
        if col1.button("✅ Confirm", key=f"confirm{r.id}"):
            with _session() as s:
                row = s.get(Release, r.id)
                row.review_status = ReviewStatus.CONFIRMED.value
                s.add(row)
                s.commit()
            st.rerun()
        if col2.button("❌ Reject", key=f"reject{r.id}"):
            with _session() as s:
                row = s.get(Release, r.id)
                row.review_status = ReviewStatus.REJECTED.value
                s.add(row)
                s.commit()
            st.rerun()

st.caption(
    f"Timezone: {settings.timezone} · "
    f"Sources enabled: "
    f"{'fixture ' if settings.enable_fixture_source else ''}"
    f"{'metron ' if settings.enable_metron else ''}"
    f"{'marvel' if settings.enable_marvel else ''}"
)
