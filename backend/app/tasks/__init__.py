"""Celery application and Beat schedule (Stage H + ADR-002 capture layer)."""

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from celery import Celery  # type: ignore[import-untyped]
from celery.schedules import crontab  # type: ignore[import-untyped]
from celery.signals import before_task_publish, task_postrun  # type: ignore[import-untyped]

from app.core.config import get_settings
from app.core.timezones import BERLIN, CST, ET, HKT, JST, KST, LONDON
from app.services.markets import CAPTURE_MARKET_ORDER

_settings = get_settings()

celery_app = Celery(
    "portfonia",
    broker=_settings.redis_url,
    backend=_settings.redis_url,
    include=[
        "app.tasks.jade_tasks",
        "app.tasks.report_tasks",
        "app.tasks.capture_tasks",
        "app.tasks.holdings_tasks",
        "app.tasks.backup_tasks",
        "app.tasks.cache_tasks",
        "app.tasks.intel_tasks",
        "app.tasks.admin_tasks",
        "app.tasks.email_verification_tasks",
        "app.tasks.report_delivery_tasks",
        "app.tasks.invitation_letter_tasks",
        "app.tasks.waitlist_tasks",
        "app.tasks.notification_tasks",
        "app.tasks.operational_events_tasks",
        "app.tasks.host_metrics_tasks",
        "app.tasks.account_retention_tasks",
    ],
)

# Publication-time telemetry (issue #446, Design §3): restricted to the two
# report task names only — this hook fires for EVERY task published on this
# Celery app, and instrumenting the rest is explicitly out of scope
# (Contract constraints #6). `before_task_publish` runs in the PUBLISHING
# process (the Beat/API/admin process calling `.delay()`/`.apply_async()`),
# not the worker — so this cannot use app.core.operational_events' run/span
# context (no run exists yet) and writes a standalone `emit_dispatch` record
# instead, correlated to the eventual worker-side run only via the
# `dispatch_id` header propagated below.
_TELEMETRY_TASK_NAMES = frozenset(
    {
        "app.tasks.report_tasks.generate_incremental_report",
        "app.tasks.report_tasks.generate_report_job",
    }
)


@before_task_publish.connect  # type: ignore[untyped-decorator]
def _emit_report_task_dispatch(
    sender: str | None = None,
    headers: dict[str, Any] | None = None,
    **_kwargs: Any,
) -> None:
    if headers is not None and sender in heavy_api_task_names() and headers.get("id"):
        from app.core.rate_limit import get_backend

        try:
            get_backend().set_ttl(f"agent:quiet:active:{headers['id']}", 14400)
        except Exception:
            logging.getLogger(__name__).warning("Could not mark agent quiet window on publication")
    if sender not in _TELEMETRY_TASK_NAMES or headers is None:
        return
    from app.core.operational_events import emit_dispatch

    dispatch_id = uuid.uuid4()
    # Propagated to the worker via Celery's own task headers (picked up by
    # the task itself, e.g. `self.request.dispatch_id` — Celery merges
    # arbitrary header keys onto `self.request`). A retry publication
    # (`self.retry(...)`) goes through this same signal again and gets a
    # NEW dispatch_id; a broker redelivery of the SAME message does not
    # re-publish, so it keeps the original headers unchanged (Design §1).
    headers["dispatch_id"] = str(dispatch_id)
    headers["published_at"] = datetime.now(UTC).isoformat()
    emit_dispatch(f"{sender}.dispatch", dispatch_id=dispatch_id, task_id=headers.get("id"))


# Market session nodes (ADR-002). Each (market, tz, [(node, hour, minute)]).
# No call-auction, no after-hours for HK/CN.
# Close anchors (issue #311): UK 16:30 London, Europe 17:30 Berlin,
# Japan 15:00 Tokyo, Korea 15:30 Seoul. Open+close only — same shape as
# HK/CN (no after-hours). Order matches CAPTURE_MARKET_ORDER.
_MARKET_NODES: tuple[tuple[str, Any, tuple[tuple[str, int, int], ...]], ...] = (
    ("US", ET, (("pre_open", 9, 0), ("open", 9, 30), ("close", 16, 0), ("after_close", 20, 0))),
    ("HK", HKT, (("open", 9, 30), ("close", 16, 0))),
    ("A-Share", CST, (("open", 9, 30), ("close", 15, 0))),
    ("UK", LONDON, (("open", 8, 0), ("close", 16, 30))),
    ("Europe", BERLIN, (("open", 9, 0), ("close", 17, 30))),
    ("Japan", JST, (("open", 9, 0), ("close", 15, 0))),
    ("Korea", KST, (("open", 9, 0), ("close", 15, 30))),
)
assert tuple(m for m, _, _ in _MARKET_NODES) == CAPTURE_MARKET_ORDER


class _NowIn:
    """Picklable nowfun: returns the current time in a fixed zone.

    Must be a top-level callable, not a lambda/closure — Beat's
    PersistentScheduler shelves (pickles) the schedule, and a local lambda is not
    picklable (it crashes beat at startup).
    """

    def __init__(self, tz: Any) -> None:
        self._tz = tz

    def __call__(self) -> datetime:
        return datetime.now(self._tz)


def _node_cron(tz: Any, hour: int, minute: int) -> crontab:
    """A crontab evaluated in *tz* via nowfun.

    This is how one Beat instance schedules across DST regimes: US uses ET
    (DST-aware), HK/CN use their own zones (no DST → effectively fixed UTC+8).
    """
    return crontab(hour=hour, minute=minute, nowfun=_NowIn(tz))


# Cadences own report nodes and quote times; batches own Beat dispatch.
# Daily and Mon/Wed/Fri share one weekday batch so a serial worker cannot
# delay the second cadence past the stale-trigger tolerance.
_REPORT_CADENCES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("daily", "daily_close", {"hour": 17, "minute": 0, "day_of_week": "mon-fri"}),
    ("mwf", "after_close", {"hour": 17, "minute": 0, "day_of_week": "mon,wed,fri"}),
    ("weekly", "weekend_snapshot", {"hour": 19, "minute": 0, "day_of_week": "sat"}),
)
_REPORT_BATCHES: tuple[tuple[str, dict[str, Any], tuple[str, ...]], ...] = (
    (
        "report-incremental-weekday",
        {"hour": 17, "minute": 0, "day_of_week": "mon-fri"},
        ("daily", "mwf"),
    ),
    ("report-incremental-weekly", {"hour": 19, "minute": 0, "day_of_week": "sat"}, ("weekly",)),
)
_batch_cadences = [cadence for _, _, cadences in _REPORT_BATCHES for cadence in cadences]
assert sorted(_batch_cadences) == sorted(cadence for cadence, _, _ in _REPORT_CADENCES)
for _cadence, _, _cron in _REPORT_CADENCES:
    assert _batch_cadences.count(_cadence) == 1
    for _, _batch_cron, _cadences in _REPORT_BATCHES:
        if _cadence in _cadences:
            assert (_cron["hour"], _cron["minute"]) == (_batch_cron["hour"], _batch_cron["minute"])


def cadence_is_due(cadence: str, today: date) -> bool:
    """Read Celery's Sunday-zero weekday set rather than duplicate cron rules."""
    for row_cadence, _, cron_kwargs in _REPORT_CADENCES:
        if row_cadence == cadence:
            return (today.weekday() + 1) % 7 in crontab(**cron_kwargs).day_of_week
    raise ValueError(f"unknown report cadence: {cadence!r}")


def next_occurrence_for_cadence(cadence: str, now: datetime) -> datetime:
    """Next ET fire time for *cadence*, per `_REPORT_CADENCES` (issue #202).

    Reads the same `cron_kwargs` Beat schedules from, via `crontab.
    remaining_estimate`, rather than a second hand-rolled weekday/hour
    calculation that could drift from the real schedule.

    `remaining_estimate` measures "remaining" from its own `nowfun()`, not
    from the `last_run_at` argument (that argument only anchors which past
    occurrence to search forward from) — so `nowfun` must be pinned to
    *now_et* or the result silently drifts to whatever the real wall clock
    is when this happens to run, exactly the `_NowIn` problem `_node_cron`
    already solves for Beat's own schedule.

    Add the absolute duration in UTC so timezone transitions preserve the ET fire time.
    """
    for row_cadence, _, cron_kwargs in _REPORT_CADENCES:
        if row_cadence == cadence:
            now_et = now.astimezone(ET)
            cron = crontab(**cron_kwargs, nowfun=lambda pinned=now_et: pinned)
            delta: timedelta = cron.remaining_estimate(now_et)
            return (now_et.astimezone(UTC) + delta).astimezone(ET)
    raise ValueError(f"unknown report cadence: {cadence!r}")


def _build_report_schedule() -> dict[str, dict[str, Any]]:
    sched: dict[str, dict[str, Any]] = {}
    for name, cron_kwargs, cadences in _REPORT_BATCHES:
        sched[name] = {
            "task": "app.tasks.report_tasks.generate_incremental_report",
            "schedule": crontab(**cron_kwargs),
            "kwargs": {
                "report_type": "incremental",
                "cadences": list(cadences),
                # Beat's PersistentScheduler fires a missed crontab tick as soon
                # as it comes back up (e.g. after a machine reboot took the
                # scheduler down for days) instead of skipping it — the task
                # verifies its own invocation is actually close to this
                # intended fire time so a stale catch-up run doesn't silently
                # generate + email an unwanted report. See issue #71.
                "trigger_hour": cron_kwargs["hour"],
                "trigger_minute": cron_kwargs.get("minute", 0),
            },
        }
    return sched


def _build_capture_schedule() -> dict[str, dict[str, Any]]:
    sched: dict[str, dict[str, Any]] = {}
    for market, tz, nodes in _MARKET_NODES:
        for node, hour, minute in nodes:
            sched[f"capture-prices-{market}-{node}"] = {
                "task": "app.tasks.capture_tasks.capture_prices_task",
                "schedule": _node_cron(tz, hour, minute),
                "args": (market, node),
            }
            # Piggyback a news fetch here — news is global; dedup makes the overlap free.
            sched[f"capture-news-{market}-{node}"] = {
                "task": "app.tasks.capture_tasks.capture_news_task",
                "schedule": _node_cron(tz, hour, minute),
            }
    return sched


_beat_schedule: dict[str, dict[str, Any]] = {
    # Forward calendar (#1): refresh the next ~2 weeks of US macro + earnings dates
    # once a day, before US pre-open. Catch-up is in the task (idempotent upsert).
    "capture-forward-events-daily": {
        "task": "app.tasks.capture_tasks.capture_forward_events_task",
        "schedule": crontab(hour=8, minute=0, day_of_week="mon-fri"),
    },
    # FX rates (R-4, issue #519): live-quote fetch, not a daily-close bar —
    # a `=X` FX ticker trades 24/5 and has no real daily close to wait for.
    # Every #509-era timing (16:05, 17:15, then 19:30/20:00 ET) consistently
    # captured the *previous* calendar day's yfinance daily bar regardless
    # of clock time, confirmed against production `fx_rates` rows across
    # two full weeks straddling the #509 deploy — the variable was never
    # *when* you asked, it was *what* you asked for (a bar has to be
    # aggregated after close; a live quote does not). 16:00 ET (US equity
    # day-session close) is the first of two symmetric same-day attempts,
    # the second at 20:00 ET (capture-fx-evening-daily) before the 20:30 ET
    # portfolio snapshot. A genuine non-trading day (weekend/holiday) is an
    # idempotent source-dated upsert of whatever live quote comes back, not
    # a new row invented for "today".
    "capture-fx-daily": {
        "task": "app.tasks.capture_tasks.capture_fx_task",
        "schedule": crontab(hour=16, minute=0),
    },
    # Fund NAV (Tiantian Fund): settled NAV for fund_code holdings is published by
    # the fund manager after A-share close (usually same evening). 20:00 CST
    # every calendar day (issue #487); idempotent upsert in price_snapshots
    # keyed by the source NAV date, not fetch-time.
    "capture-fund-navs-daily": {
        "task": "app.tasks.capture_tasks.capture_fund_navs_task",
        "schedule": crontab(hour=20, minute=0, nowfun=_NowIn(CST)),
    },
    # Stuck-pending UploadJob backstop (issue #85): a plain interval, not a
    # crontab — this is a fast, always-on sweep, not a market-session-timed
    # one. 30s keeps the sweeper's own detection lag small relative to the
    # 60s stale threshold (holdings_tasks._SWEEP_STALE_AFTER_SECONDS) it's
    # backstopping.
    "sweep-stale-upload-jobs": {
        "task": "app.tasks.holdings_tasks.sweep_stale_upload_jobs",
        "schedule": 30.0,
    },
    # Upload-job retention sweep (issue #264): daily cleanup of upload_jobs
    # rows (encrypted holdings preview + terminal shell rows) older than 30
    # days. 04:30 ET — every day, staggered from the 03:00 ET backup and
    # the 04:00 ET intelligence-retention sweep.
    "cleanup-upload-jobs-daily": {
        "task": "app.tasks.holdings_tasks.cleanup_upload_jobs",
        "schedule": crontab(hour=4, minute=30),
    },
    # Daily Postgres -> OCI Object Storage backup (issue #106). Runs at
    # 03:00 ET, off-peak relative to every other daily cadence (forward
    # events 08:00 ET, FX 16:05 ET, fund NAV 20:00 CST). Every day, not just
    # trading days — a weekend DB state (e.g. an in-progress holdings
    # confirm) is still worth a restore point. No-ops locally
    # (BACKUP_OCI_NAMESPACE unset by default — see Settings).
    "backup-database-daily": {
        "task": "app.tasks.backup_tasks.backup_database_task",
        "schedule": crontab(hour=3, minute=0),
    },
    # Intelligence-record retention (issue #620/#639; name kept from the
    # removed shared-intel cache sweep, issue #640 — see
    # app/tasks/cache_tasks.py module docstring). Off-peak, distinct from the
    # 03:00 ET backup and the other
    # daily cadences (forward events 08:00 ET, FX 16:00/20:00 ET, fund NAV
    # 20:00 CST). Every day, not just trading days, matching
    # backup-database-daily's rationale.
    "sweep-stale-shared-intel-cache-daily": {
        "task": "app.tasks.cache_tasks.sweep_stale_shared_intel_cache",
        "schedule": crontab(hour=4, minute=0),
    },
    # Portfolio Performance (issue #360 Phase 1). 20:30 ET every calendar
    # day (issue #487) — after every market's close node (latest is US
    # after_close at 20:00 ET) and after the 20:00 ET evening FX capture
    # (capture-fx-evening-daily, issue #519), so a user's day almost always
    # resolves its FX dependency on the first try
    # (capture_portfolio_value_snapshot's own per-user skipped_deps check
    # covers the rare case it doesn't). A Saturday/Sunday run writes a
    # complete batch with carried-forward marks disclosed as approx_carried.
    "capture-portfolio-value-snapshot-daily": {
        "task": "app.tasks.capture_tasks.capture_portfolio_value_snapshot_task",
        "schedule": crontab(hour=20, minute=30),
    },
    # Same cadence as the snapshot task above — benchmark closes (sp500/
    # dow30/nasdaq/csi300, D9 + #383) are independent of holdings/FX and
    # could run earlier, but sharing one fixed time keeps the schedule easy
    # to reason about; both tasks are idempotent source-dated upserts
    # (issue #487: every calendar day; no new bar → no new dated row).
    "capture-benchmark-index-prices-daily": {
        "task": "app.tasks.capture_tasks.capture_benchmark_index_prices_task",
        "schedule": crontab(hour=20, minute=30),
    },
    # Issue #372 slice B: lag/skipped_deps probe after the 20:30 ET window.
    # Every calendar day (issue #487) so a failed weekend portfolio capture
    # is detected that night, not deferred to Monday.
    "check-capture-health-daily": {
        "task": "app.tasks.capture_tasks.check_capture_health_task",
        "schedule": crontab(hour=21, minute=30),
    },
    # FX evening capture (issue #519, was a "catch-up" under #426/#509): a
    # second, symmetric live-quote attempt 30 minutes before the 20:30 ET
    # portfolio snapshot — not a retry chasing the 16:00 ET attempt's
    # specific miss, since a live quote either fetches now or falls back to
    # Twelve Data now, on its own. Runs every calendar day including
    # weekends (issue #519 — folded into this single schedule rather than
    # #487's separate weekend-only backfill script, which this issue
    # retires).
    "capture-fx-evening-daily": {
        "task": "app.tasks.capture_tasks.capture_fx_evening_task",
        "schedule": crontab(hour=20, minute=0),
    },
    "sample-host-every-5-minutes": {
        "task": "app.tasks.host_metrics_tasks.sample_host",
        "schedule": crontab(minute="*/5"),
    },
    # operational_events retention sweep (issue #446, Design §4): 05:00 UTC
    # specifically, not ET like this schedule's other daily entries — the
    # confirmed 90-day retention policy is a UTC-window policy (occurred_at/
    # recorded_at are stored in UTC), not tied to a US market session.
    "cleanup-operational-events-daily": {
        "task": "app.tasks.operational_events_tasks.cleanup_operational_events",
        "schedule": crontab(hour=5, minute=0, nowfun=_NowIn(UTC)),
    },
    "refresh-jade-price-history-daily": {
        "task": "app.tasks.jade_tasks.refresh_jade_price_history_task",
        "schedule": crontab(hour=22, minute=15),
    },
    # Eligible pending waitlist entries (issue #672). Every day, including
    # weekends. 0 on WAITLIST_AUTO_INVITE_DAILY_LIMIT pauses the run.
    "waitlist-auto-invite-daily": {
        "task": "app.tasks.waitlist_tasks.auto_invite_waitlist",
        "schedule": crontab(hour=10, minute=0),
    },
    # Daily visitor activity and Web signup conversion email (issue #973).
    "daily-activity-digest": {
        "task": "app.tasks.admin_tasks.send_daily_activity_digest",
        "schedule": crontab(hour=8, minute=0),
    },
    # Account retention warnings, 180-day deletion and refund-window notices (#987).
    "account-retention-daily": {
        "task": "app.tasks.account_retention_tasks.run_account_retention",
        "schedule": crontab(hour=11, minute=0),
    },
}
for _slot, _hour, _minute in [
    ("pre_open", 7, 30),
    ("midday", 13, 0),
    ("post_close", 16, 15),
    ("evening", 21, 0),
]:
    _beat_schedule["intel-slot-" + _slot] = {
        "task": "app.tasks.intel_tasks.intel_slot_task",
        "schedule": crontab(hour=_hour, minute=_minute),
        "args": (_slot,),
    }
_beat_schedule.update(_build_report_schedule())
_beat_schedule.update(_build_capture_schedule())

celery_app.conf.update(
    # App default zone (ET) governs entries without their own nowfun.
    timezone="America/New_York",
    enable_utc=True,
    # Serialisation
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # Heartbeat / reliability
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    beat_schedule=_beat_schedule,
)


API_QUIET_BEAT_ENTRIES: dict[str, bool] = {
    "sample-host-every-5-minutes": False,
    "capture-forward-events-daily": False,
    "capture-fx-daily": False,
    "capture-fund-navs-daily": False,
    "sweep-stale-upload-jobs": False,
    "cleanup-upload-jobs-daily": False,
    "backup-database-daily": False,
    "sweep-stale-shared-intel-cache-daily": False,
    "capture-portfolio-value-snapshot-daily": False,
    "capture-benchmark-index-prices-daily": False,
    "check-capture-health-daily": False,
    "capture-fx-evening-daily": False,
    "cleanup-operational-events-daily": False,
    "refresh-jade-price-history-daily": True,
    "waitlist-auto-invite-daily": False,
    "daily-activity-digest": False,
    "account-retention-daily": False,
    "intel-slot-pre_open": True,
    "intel-slot-midday": True,
    "intel-slot-post_close": True,
    "intel-slot-evening": True,
    "report-incremental-weekday": True,
    "report-incremental-weekly": True,
    "capture-prices-US-pre_open": False,
    "capture-news-US-pre_open": False,
    "capture-prices-US-open": False,
    "capture-news-US-open": False,
    "capture-prices-US-close": False,
    "capture-news-US-close": False,
    "capture-prices-US-after_close": False,
    "capture-news-US-after_close": False,
    "capture-prices-HK-open": False,
    "capture-news-HK-open": False,
    "capture-prices-HK-close": False,
    "capture-news-HK-close": False,
    "capture-prices-A-Share-open": False,
    "capture-news-A-Share-open": False,
    "capture-prices-A-Share-close": False,
    "capture-news-A-Share-close": False,
    "capture-prices-UK-open": False,
    "capture-news-UK-open": False,
    "capture-prices-UK-close": False,
    "capture-news-UK-close": False,
    "capture-prices-Europe-open": False,
    "capture-news-Europe-open": False,
    "capture-prices-Europe-close": False,
    "capture-news-Europe-close": False,
    "capture-prices-Japan-open": False,
    "capture-news-Japan-open": False,
    "capture-prices-Japan-close": False,
    "capture-news-Japan-close": False,
    "capture-prices-Korea-open": False,
    "capture-news-Korea-open": False,
    "capture-prices-Korea-close": False,
    "capture-news-Korea-close": False,
}


def heavy_api_task_names() -> set[str]:
    return {
        celery_app.conf.beat_schedule[name]["task"]
        for name, quiet in API_QUIET_BEAT_ENTRIES.items()
        if quiet
    }


@task_postrun.connect  # type: ignore[untyped-decorator]
def _finish_api_quiet_window(
    sender: Any = None, task_id: str | None = None, state: str | None = None, **_kwargs: Any
) -> None:
    if (
        sender is None
        or sender.name not in heavy_api_task_names()
        or task_id is None
        or state == "RETRY"
    ):
        return
    from app.core.rate_limit import get_backend

    try:
        get_backend().delete(f"agent:quiet:active:{task_id}")
        get_backend().set_ttl("agent:quiet:cooldown", 300)
    except Exception:
        logging.getLogger(__name__).warning("Could not finish agent quiet window")
