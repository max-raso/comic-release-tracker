"""Email alerting.

Three alert types:

* **digest**       — weekly summary of the next 7 days, grouped by date & series.
* **reminder**     — a day-before nudge for issues shipping tomorrow.
* **date_change**  — notice when a tracked issue's release date moves.

Idempotency
-----------
Every send writes an ``AlertHistory`` row keyed by a deterministic ``dedupe_key``.
Before sending, we check for that key; if present, the send is skipped. Date
changes additionally flip ``ReleaseDateChange.alerted`` so a moved date is only
ever announced once. Dry-run renders the email to ``previews/`` and records
nothing, so you can preview repeatedly.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, select_autoescape
from sqlmodel import Session, select

from .config import PROJECT_ROOT, Settings, get_settings
from .database import session_scope
from .logging_config import get_logger
from .models import AlertHistory, Release, ReleaseDateChange, ReviewStatus, utcnow

log = get_logger("comic_tracker.alerts")

PREVIEW_DIR = PROJECT_ROOT / "previews"

_VISIBLE_STATUSES = (ReviewStatus.AUTO.value, ReviewStatus.CONFIRMED.value)


# --------------------------------------------------------------------------- #
# Templates
# --------------------------------------------------------------------------- #

_env = Environment(autoescape=select_autoescape(["html", "xml"]))

_DIGEST_HTML = _env.from_string(
    """
<h2>Your comics for the week of {{ week_of }}</h2>
{% for group in groups %}
  <h3>{{ group.date }}</h3>
  <ul>
  {% for item in group['items'] %}
    <li>
      <strong>{{ item.series }}</strong> #{{ item.number }}{{ item.suffix }}
      {% if item.url %}— <a href="{{ item.url }}">source</a>{% endif %}
    </li>
  {% endfor %}
  </ul>
{% else %}
  <p>Nothing scheduled in this window.</p>
{% endfor %}
<hr><p style="color:#888;font-size:12px">Data via tracked sources. Dates can change.</p>
"""
)

_DIGEST_TEXT = _env.from_string(
    """Your comics for the week of {{ week_of }}
{% for group in groups %}
{{ group.date }}
{% for item in group['items'] %}  - {{ item.series }} #{{ item.number }}{{ item.suffix }}{% if item.url %}  {{ item.url }}{% endif %}
{% endfor %}{% else %}Nothing scheduled in this window.
{% endfor %}"""
)

_REMINDER_HTML = _env.from_string(
    """<h2>Shipping tomorrow ({{ day }})</h2>
<ul>{% for item in items %}
  <li><strong>{{ item.series }}</strong> #{{ item.number }}{{ item.suffix }}
  {% if item.url %}— <a href="{{ item.url }}">source</a>{% endif %}</li>
{% endfor %}</ul>"""
)

_CHANGE_HTML = _env.from_string(
    """<h2>Release date changes</h2>
<ul>{% for item in items %}
  <li><strong>{{ item.series }}</strong> #{{ item.number }}{{ item.suffix }}:
      {{ item.old or 'unscheduled' }} &rarr; <strong>{{ item.new }}</strong></li>
{% endfor %}</ul>"""
)


# --------------------------------------------------------------------------- #
# Payload
# --------------------------------------------------------------------------- #


@dataclass
class AlertPayload:
    alert_type: str
    dedupe_key: str
    subject: str
    html: str
    text: str
    release_ids: list[int] = field(default_factory=list)
    change_ids: list[int] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.release_ids and not self.change_ids


def _tz(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _today(settings: Settings) -> date:
    return datetime.now(_tz(settings)).date()


def _item_from_release(r: Release) -> dict:
    return {
        "series": r.canonical_series_title,
        "number": r.issue_number or "?",
        "suffix": f" {r.issue_suffix}" if r.issue_suffix else "",
        "url": r.product_url,
        "date": r.release_date.isoformat() if r.release_date else "TBD",
    }


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #


def build_weekly_digest(session: Session, settings: Settings) -> AlertPayload:
    today = _today(settings)
    end = today + timedelta(days=7)
    rows = session.exec(
        select(Release)
        .where(
            Release.release_date >= today,
            Release.release_date <= end,
            Release.review_status.in_(_VISIBLE_STATUSES),  # type: ignore[attr-defined]
        )
        .order_by(Release.release_date, Release.canonical_series_title)
    ).all()

    groups: list[dict] = []
    current: dict | None = None
    for r in rows:
        item = _item_from_release(r)
        if current is None or current["date"] != item["date"]:
            current = {"date": item["date"], "items": []}
            groups.append(current)
        current["items"].append(item)

    iso = today.isocalendar()
    payload = AlertPayload(
        alert_type="digest",
        dedupe_key=f"digest:{iso.year}-W{iso.week:02d}",
        subject=f"Comics this week ({today.isoformat()})",
        html=_DIGEST_HTML.render(groups=groups, week_of=today.isoformat()),
        text=_DIGEST_TEXT.render(groups=groups, week_of=today.isoformat()),
        release_ids=[r.id for r in rows],
    )
    return payload


def build_reminders(session: Session, settings: Settings) -> AlertPayload:
    tomorrow = _today(settings) + timedelta(days=1)
    rows = session.exec(
        select(Release).where(
            Release.release_date == tomorrow,
            Release.review_status.in_(_VISIBLE_STATUSES),  # type: ignore[attr-defined]
        )
    ).all()
    items = [_item_from_release(r) for r in rows]
    return AlertPayload(
        alert_type="reminder",
        dedupe_key=f"reminder:{tomorrow.isoformat()}",
        subject=f"Shipping tomorrow ({tomorrow.isoformat()})",
        html=_REMINDER_HTML.render(items=items, day=tomorrow.isoformat()),
        text="\n".join(f"- {i['series']} #{i['number']}{i['suffix']}" for i in items),
        release_ids=[r.id for r in rows],
    )


def build_date_change_alert(session: Session, settings: Settings) -> AlertPayload:
    changes = session.exec(
        select(ReleaseDateChange).where(ReleaseDateChange.alerted == False)  # noqa: E712
    ).all()
    items = []
    for ch in changes:
        rel = session.get(Release, ch.release_id)
        if rel is None:
            continue
        items.append(
            {
                "series": rel.canonical_series_title,
                "number": rel.issue_number or "?",
                "suffix": f" {rel.issue_suffix}" if rel.issue_suffix else "",
                "old": ch.old_date.isoformat() if ch.old_date else None,
                "new": ch.new_date.isoformat() if ch.new_date else None,
            }
        )
    change_ids = [c.id for c in changes]
    return AlertPayload(
        alert_type="date_change",
        dedupe_key=f"datechange:{'-'.join(str(c) for c in sorted(change_ids)) or 'none'}",
        subject="Comic release date changes",
        html=_CHANGE_HTML.render(items=items),
        text="\n".join(
            f"- {i['series']} #{i['number']}{i['suffix']}: {i['old']} -> {i['new']}"
            for i in items
        ),
        change_ids=change_ids,
    )


# --------------------------------------------------------------------------- #
# Sending
# --------------------------------------------------------------------------- #


def _already_sent(session: Session, dedupe_key: str) -> bool:
    return (
        session.exec(
            select(AlertHistory).where(AlertHistory.dedupe_key == dedupe_key)
        ).first()
        is not None
    )


def _write_preview(payload: AlertPayload) -> Path:
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    safe = payload.dedupe_key.replace(":", "_").replace("/", "_")
    path = PREVIEW_DIR / f"{safe}.html"
    path.write_text(
        f"<!-- subject: {payload.subject} -->\n{payload.html}", encoding="utf-8"
    )
    return path


def _smtp_send(settings: Settings, payload: AlertPayload) -> None:
    if not (settings.smtp_username and settings.smtp_password and settings.email_from):
        raise RuntimeError(
            "SMTP not configured: set SMTP_USERNAME, SMTP_PASSWORD, EMAIL_FROM."
        )
    if not settings.recipients:
        raise RuntimeError("No recipients: set EMAIL_TO.")

    msg = EmailMessage()
    msg["Subject"] = payload.subject
    msg["From"] = str(settings.email_from)
    msg["To"] = ", ".join(settings.recipients)
    msg.set_content(payload.text or "(no text body)")
    msg.add_alternative(payload.html, subtype="html")

    context = ssl.create_default_context()
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
        server.starttls(context=context)
        server.login(settings.smtp_username, settings.smtp_password)
        server.send_message(msg)


def dispatch(
    session: Session,
    settings: Settings,
    payload: AlertPayload,
    *,
    dry_run: bool,
) -> str:
    """Send or preview one payload. Returns a short status string."""
    if payload.is_empty():
        return "empty"

    if dry_run:
        path = _write_preview(payload)
        log.info("alert_previewed", extra={"type": payload.alert_type, "file": str(path)})
        return f"previewed:{path}"

    if _already_sent(session, payload.dedupe_key):
        log.info("alert_duplicate_skipped", extra={"dedupe_key": payload.dedupe_key})
        return "duplicate"

    _smtp_send(settings, payload)
    session.add(
        AlertHistory(
            alert_type=payload.alert_type,
            dedupe_key=payload.dedupe_key,
            recipient=", ".join(settings.recipients),
            subject=payload.subject,
            release_ids=payload.release_ids,
            dry_run=False,
        )
    )
    # Mark date changes announced.
    if payload.change_ids:
        for cid in payload.change_ids:
            ch = session.get(ReleaseDateChange, cid)
            if ch:
                ch.alerted = True
                session.add(ch)
    session.flush()
    log.info("alert_sent", extra={"type": payload.alert_type})
    return "sent"


def run_alerts(
    settings: Settings | None = None,
    *,
    kinds: tuple[str, ...] = ("digest", "reminder", "date_change"),
    dry_run: bool | None = None,
    session: Session | None = None,
) -> dict[str, str]:
    """Build and dispatch the requested alert kinds. Returns {kind: status}."""
    settings = settings or get_settings()
    dry_run = settings.email_dry_run if dry_run is None else dry_run

    def _work(s: Session) -> dict[str, str]:
        results: dict[str, str] = {}
        builders = {
            "digest": build_weekly_digest,
            "reminder": build_reminders,
            "date_change": build_date_change_alert,
        }
        for kind in kinds:
            payload = builders[kind](s, settings)
            results[kind] = dispatch(s, settings, payload, dry_run=dry_run)
        return results

    if session is not None:
        return _work(session)
    with session_scope(settings) as own:
        return _work(own)
