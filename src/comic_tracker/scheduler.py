"""Optional in-process scheduler (APScheduler).

For a Windows *local* machine the recommended approach is Windows Task Scheduler
driving the CLI scripts (see README) — it survives reboots and needs no
long-running process. This module is the alternative for an always-on host
(a home server or a small VM): one blocking process that ingests on a cron and
sends the digest weekly.
"""

from __future__ import annotations

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .alerts import run_alerts
from .config import get_settings
from .logging_config import configure_logging, get_logger
from .services.ingestion import run_ingestion

log = get_logger("comic_tracker.scheduler")


def _ingest_job() -> None:
    try:
        report = run_ingestion()
        log.info("scheduled_ingest_done", extra={"inserted": report.inserted,
                                                 "updated": report.updated})
    except Exception:  # never let one failure kill the scheduler
        log.exception("scheduled_ingest_failed")


def _alert_job() -> None:
    try:
        results = run_alerts(kinds=("date_change", "reminder"))
        log.info("scheduled_alert_done", extra={"results": results})
    except Exception:
        log.exception("scheduled_alert_failed")


def _digest_job() -> None:
    try:
        results = run_alerts(kinds=("digest",))
        log.info("scheduled_digest_done", extra={"results": results})
    except Exception:
        log.exception("scheduled_digest_failed")


def build_scheduler() -> BlockingScheduler:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    scheduler = BlockingScheduler(timezone=settings.timezone)

    # Ingest twice daily (07:00 and 19:00 local).
    scheduler.add_job(_ingest_job, CronTrigger(hour="7,19", minute=0), id="ingest")
    # Reminder + date-change check every morning at 08:00.
    scheduler.add_job(_alert_job, CronTrigger(hour=8, minute=0), id="alerts")
    # Weekly digest: Tuesdays 08:30 (new-comic day in much of the world).
    scheduler.add_job(_digest_job, CronTrigger(day_of_week="tue", hour=8, minute=30),
                      id="digest")
    return scheduler


def main() -> None:
    scheduler = build_scheduler()
    log.info("scheduler_starting")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        log.info("scheduler_stopped")


if __name__ == "__main__":
    main()
