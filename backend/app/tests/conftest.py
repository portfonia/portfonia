"""Shared pytest fixtures.

`session_test_db`: provisions one throwaway Postgres database for the whole
pytest session, migrates it to head once, and drops it at teardown (issue #26).

`db_session` / `app_client`: open a connection-level transaction + SAVEPOINT
on that database. ``commit()`` in a test only releases the SAVEPOINT; the
outer transaction rolls back when the test ends, so committed writes do not
leak. ``SessionLocal()`` is rebound to the same connection so task code that
opens its own session still participates (issue #27).

`alembic_cfg`: a *separate* throwaway database for the Alembic
upgrade/downgrade walk. It must not share a name with ``session_test_db``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from alembic import command
from app.core.config import get_settings
from app.core.database import TEST_DATABASE_NAME, get_engine, reset_engine
from app.core.deps import Principal, current_principal
from app.core.timezones import ET
from app.main import app
from app.models.holding import Holding
from app.models.report import Report
from app.models.user import User

TEST_DB_NAME = TEST_DATABASE_NAME
# Same PID-suffixing rationale as TEST_DATABASE_NAME (issue #152) — this is a
# separate database from TEST_DB_NAME (see module docstring), so it needs its
# own unique suffix, not a reuse of TEST_DATABASE_NAME's.
MIGRATION_DB_NAME = f"portfonia_test_alembic_{os.getpid()}"
TEST_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

# Ring 1 stage-A shared UAT fixture (design doc §7.1, Hermes/Portfonia/Docs/
# Ring 1-A design.md, issue #128) — reused across the A1/A2/A3/A4 checkpoints
# so each doesn't build its own ad hoc multi-user holdings set.
U1_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
U2_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a2")
U3_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a3")


def seed_user(session: Session, user_id: uuid.UUID, email: str | None = None) -> User:
    """Minimal valid `users` row for a fixture id — issue #129 checkpoint B7.

    Before B7, `holdings`/`reports`/`upload_jobs`/`news_surfaced` had no real
    FK to `users`, so pre-B4 test files routinely wrote rows under an
    arbitrary UUID with no matching `users` row at all. B7 adds
    `ON DELETE RESTRICT` FKs on all four, which is exactly the gap those
    tests were never written to close — this helper is the one-line fix
    each such file's fixtures now need, not a new abstraction for its own
    sake. Not autouse anywhere: several router test files (test_me_router.py
    et al.) intentionally build their own richly-configured `User` row
    (custom email/delivery_email/tos_accepted_at) under `TEST_USER_ID` after
    `app_client` has already run — an autouse insert at the `app_client`
    level would collide with that pattern's primary key.
    """
    row = User(
        id=user_id,
        auth_provider="supabase",
        auth_subject=f"sub-{user_id}",
        email=email or f"{user_id}@example.com",
        status="active",
        locale="zh",
        base_currency="USD",
        report_cadence="mwf",
    )
    session.add(row)
    session.flush()
    return row


def capture_user_day(session: Session, user_id: uuid.UUID, snapshot_date: date) -> tuple[int, str]:
    """Stage + apply one user-day the way the daily task does (issue #373).

    Returns the writer's `(rows_written, status)` pair — `"complete"` once the
    frozen payload has been published, `"skipped_deps"` when a dependency was
    missing and nothing was frozen.
    """
    from app.services.portfolio_history import apply_outbox_row, stage_user_snapshot
    from app.services.snapshot_outbox import get_outbox_row

    written, status = stage_user_snapshot(session, user_id, snapshot_date)
    if status != "computed":
        return written, status
    outbox_row = get_outbox_row(session, user_id, snapshot_date)
    assert outbox_row is not None
    return apply_outbox_row(session, outbox_row), "complete"


# Modules that import these by name (`from x import y`), each needing its own patch.
_EXTERNAL_NOTIFY_MODULES = (
    "app.routers.auth",
    "app.services.report_generator",
    "app.services.price_capture",
    "app.services.market_sessions",
    "app.tasks.report_tasks",
    "app.tasks.capture_tasks",
    "app.tasks.backup_tasks",
    "app.tasks.cache_tasks",
    "app.tasks.intel_tasks",
    "app.tasks.admin_tasks",
    # issue #264: holdings_tasks.cleanup_upload_jobs calls send_ops_alert on
    # retry exhaustion (same pattern as cache_tasks).
    "app.tasks.holdings_tasks",
    # issue #354: update_fx_rates() now alerts on per-pair fetch failure and
    # on a request-time resolvable-rate gap/staleness — both existing
    # test_fx_fetcher.py fixtures (all-pairs-failed, partial-failure) would
    # otherwise hit the real Resend API.
    "app.services.fx_fetcher",
    # issue #372: weekday capture-health probe.
    "app.services.capture_health",
    "app.routers.paddle_webhooks",
    "app.routers.admin",
    # issue #672: the daily waitlist task emails one ops digest.
    "app.tasks.waitlist_tasks",
    "app.services.subscription",
    "app.services.paid_usage",
    "app.services.account_retention",
    "app.tasks.account_retention_tasks",
    "app.services.account_email",
)


@pytest.fixture(autouse=True)
def _rate_limit_memory(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Every test gets a fresh in-memory counter. A live Redis would leak
    buckets across tests and 503 if the daemon is down (issue #190).

    Also stub `send_admin_alert_task.delay` so a 429 cannot enqueue real
    Celery work against the local broker. Tests that assert call counts
    re-patch `.delay` and shadow this mock.
    """
    from app.core.rate_limit import InMemoryBackend, set_backend

    set_backend(InMemoryBackend())
    monkeypatch.setattr("app.core.rate_limit.send_admin_alert_task.delay", MagicMock())
    yield
    set_backend(None)


@pytest.fixture(autouse=True)
def _idle_activity_memory() -> Generator[None, None, None]:
    """Every test gets a fresh in-memory idle-activity store (issue #235).

    Without this, current_principal's idle check would hit a real Redis
    (leaking timestamps across tests, and 503-adjacent failures if the
    daemon is down locally) — same rationale as _rate_limit_memory above.
    """
    from app.core.idle_activity import InMemoryBackend as IdleInMemoryBackend
    from app.core.idle_activity import set_backend as set_idle_backend

    set_idle_backend(IdleInMemoryBackend())
    yield
    set_idle_backend(None)


@pytest.fixture(autouse=True)
def _alert_dedup_memory() -> Generator[None, None, None]:
    """Every test gets a fresh in-memory alert-dedup store (issue #298).

    Without this, _send_nav_alert's already_alerted/mark_alerted would hit a
    real Redis from any test that triggers a fund-NAV alert — same rationale
    as _rate_limit_memory/_idle_activity_memory above.
    """
    from app.core.alert_dedup import InMemoryBackend as AlertDedupInMemoryBackend
    from app.core.alert_dedup import set_backend as set_alert_dedup_backend

    set_alert_dedup_backend(AlertDedupInMemoryBackend())
    yield
    set_alert_dedup_backend(None)


@pytest.fixture(autouse=True)
def _no_external_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a test hit the real Resend/GitHub APIs.

    2026-06-19: `send_ops_alert` was unmocked, and `test_report_generator.py`
    uses a fixed historical `_TODAY = date(2026, 6, 4)` that always trips the
    FX-staleness check against the real current date. Three same-day pytest
    runs sent 42 real "FX rates stale" emails to the admin inbox. Individual
    tests may still re-patch these within a `with` block to assert call args —
    that only shadows this default for the duration of the `with` block.
    """
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_holdings_change_alert_task.delay", MagicMock()
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_news_flash_retry_task.apply_async", MagicMock()
    )
    monkeypatch.setattr("app.services.news_flash.send_news_flash", MagicMock(return_value=True))
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice_task.delay", MagicMock()
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_email_recipient_notice_task.delay",
        MagicMock(),
    )
    monkeypatch.setattr(
        "app.services.email_sender.send_email_recipient_notice",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_account_email_changed_notice_task.delay",
        MagicMock(),
    )
    monkeypatch.setattr(
        "app.services.email_sender.send_account_email_changed_notice",
        MagicMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.services.subscription.send_subscription_notice",
        MagicMock(return_value="test-provider-id"),
    )
    monkeypatch.setattr(
        "app.services.account_retention.send_deletion_warning",
        MagicMock(return_value="test-provider-id"),
    )
    monkeypatch.setattr(
        "app.services.account_retention.send_refund_window_notice",
        MagicMock(return_value="test-provider-id"),
    )
    monkeypatch.setattr(
        "app.tasks.account_retention_tasks.poll_account_retention_delivery.apply_async",
        MagicMock(),
    )
    # Every paid endpoint must be explicitly mocked by its test.
    # Existing tests have no Exa fixture; never inherit the developer's live key.
    monkeypatch.setattr(get_settings(), "EXA_API_KEY", None)
    monkeypatch.setattr(
        "app.services.exa_search.post",
        MagicMock(side_effect=AssertionError("Exa API network is forbidden in tests")),
    )
    monkeypatch.setattr(
        "app.services.paid_search.post",
        MagicMock(side_effect=AssertionError("paid API network is forbidden in tests")),
    )
    for module in _EXTERNAL_NOTIFY_MODULES:
        monkeypatch.setattr(f"{module}.send_ops_alert", MagicMock(), raising=False)
        monkeypatch.setattr(f"{module}.create_bug_report", MagicMock(), raising=False)
    monkeypatch.setattr(
        "app.services.report_generator.send_report_email", MagicMock(return_value=True)
    )
    # issue #260: same rationale as send_report_email above — default to a
    # fake success (a string provider id) so create_verification()'s happy
    # path is exercisable without a real Resend call. The Celery poll task
    # this schedules on success is separately stubbed so it can't enqueue
    # against a real local broker (mirrors _rate_limit_memory's
    # send_admin_alert_task.delay stub above).
    monkeypatch.setattr(
        "app.services.email_verification.send_verification_email",
        MagicMock(return_value="test-provider-id"),
    )
    monkeypatch.setattr(
        "app.tasks.email_verification_tasks.poll_email_verification_delivery.apply_async",
        MagicMock(),
    )
    # issue #202: same rationale as send_report_email above — a router test
    # exercising POST /portfolio/send-overview must not hit real Resend, and
    # the Celery dispatch it makes must not enqueue against a real broker.
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_portfolio_overview_email", MagicMock(return_value=True)
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_portfolio_overview_email_task.delay", MagicMock()
    )


def _admin_engine() -> Engine:
    s = get_settings()
    url = (
        f"postgresql+psycopg://{s.DB_USER}:{s.DB_PASSWORD.get_secret_value()}"
        f"@{s.DB_HOST}:{s.DB_PORT}/postgres"
    )
    return create_engine(url, isolation_level="AUTOCOMMIT")


def _drop_test_db(engine: Engine, name: str) -> None:
    with engine.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :db AND pid <> pg_backend_pid()"
            ),
            {"db": name},
        )
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))


def _create_test_db(admin: Engine, name: str) -> None:
    _drop_test_db(admin, name)
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))


def _restore_db_name(previous: str | None) -> None:
    if previous is None:
        os.environ.pop("DB_NAME", None)
    else:
        os.environ["DB_NAME"] = previous
    get_settings.cache_clear()
    reset_engine()


@pytest.fixture(scope="session")
def session_test_db() -> Generator[None, None, None]:
    """Create and migrate the integration test database once per pytest session."""
    admin = _admin_engine()
    _create_test_db(admin, TEST_DB_NAME)

    previous = os.environ.get("DB_NAME")
    os.environ["DB_NAME"] = TEST_DB_NAME
    get_settings.cache_clear()
    reset_engine()
    try:
        command.upgrade(Config("alembic.ini"), "head")
        yield
    finally:
        _restore_db_name(previous)
        _drop_test_db(admin, TEST_DB_NAME)
        admin.dispose()


@pytest.fixture
def alembic_cfg() -> Generator[Config, None, None]:
    """Empty throwaway DB for the Alembic revision walk — not the session DB."""
    admin = _admin_engine()
    _create_test_db(admin, MIGRATION_DB_NAME)

    previous = os.environ.get("DB_NAME")
    os.environ["DB_NAME"] = MIGRATION_DB_NAME
    get_settings.cache_clear()
    reset_engine()
    try:
        yield Config("alembic.ini")
    finally:
        _restore_db_name(previous)
        _drop_test_db(admin, MIGRATION_DB_NAME)
        admin.dispose()


@pytest.fixture
def db_session(
    session_test_db: None, monkeypatch: pytest.MonkeyPatch
) -> Generator[Session, None, None]:
    """Yield a live session whose commits roll back with the test.

    Isolation comes from an outer transaction + SAVEPOINT, not from dropping
    the database. ``SessionLocal()`` is pointed at the same connection so a
    forgotten task-level session cannot commit past the rollback.
    """
    connection = get_engine().connect()
    outer = connection.begin()

    def _session_local() -> Session:
        return Session(
            bind=connection,
            join_transaction_mode="create_savepoint",
            autoflush=False,
            autocommit=False,
        )

    monkeypatch.setattr("app.core.database.SessionLocal", _session_local)

    session = _session_local()
    try:
        yield session
    finally:
        session.close()
        if outer.is_active:
            outer.rollback()
        connection.close()


SHARED_COMPUTE_NOW = datetime(2026, 6, 8, 17, tzinfo=ET)


@pytest.fixture
def shared_compute_clock() -> Generator[datetime, None, None]:
    """Freeze the task's batch clock, leaving the generator clock independent.

    A missing batch-now argument must still yield distinct generator timestamps
    and fail the A1 shared-cache assertion rather than being hidden by a global
    clock freeze.
    """
    with (
        patch("app.tasks.report_tasks.datetime", wraps=datetime) as clock,
        patch("app.core.timezones.datetime", wraps=datetime) as et_clock,
    ):
        clock.now.return_value = SHARED_COMPUTE_NOW
        et_clock.now.return_value = SHARED_COMPUTE_NOW
        yield SHARED_COMPUTE_NOW


@pytest.fixture
def three_user_holdings(
    db_session: Session, shared_compute_clock: datetime
) -> dict[str, uuid.UUID]:
    """U1/U2/U3 holdings (design doc §7.1) shared across Ring 1 stage-A
    checkpoints. Ticker/asset_class choices, verbatim from the design doc:

    U1: NVDA, AAPL, QQQM, 110011 (offshore fund), cash — baseline user,
        covers the auto/manual and fund paths.
    U2: NVDA, AAPL, 0700.HK, USD cash — overlaps U1 on 2 tickers (shared L0
        compute); AAPL is classified EQUITY_US_TECH here vs U1's STOCK, so
        the SAME identifier's SAME global move can clear one user's
        threshold and not the other's (design doc §3.3).
    U3: 513650.SS, 019547, SGOL — zero overlap with U1/U2, to prove
        isolation doesn't degenerate into "nobody's report has anything".

    QQQM/110011/0700.HK/513650.SS/019547 intentionally get no price_snapshot
    rows in this fixture alone — tests that need them anomalous add their
    own snapshots; tests that don't just exercise the "holding present, no
    usable baseline" path for free.
    """

    def _h(**kwargs: object) -> Holding:
        defaults: dict[str, object] = {"pricing_mode": "auto", "currency": "USD"}
        return Holding(**{**defaults, **kwargs})

    def _u(user_id: uuid.UUID, email: str) -> User:
        # Issue #276: the fan-out requires a verified address, and these
        # three are stand-ins for existing books — stamp the account email
        # verified so they still enter active_user_ids().
        from app.core.timezones import today_et
        from app.services.subscription import next_expiry

        today = today_et()
        return User(
            id=user_id,
            auth_provider="supabase",
            auth_subject=f"sub-{user_id}",
            email=email,
            status="active",
            locale="zh",
            base_currency="USD",
            report_cadence="mwf",
            subscription_status="active",
            subscription_type="mwf",
            subscription_period_start=today,
            subscription_anchor_day=today.day,
            subscription_expires_on=next_expiry(today, today.day),
            email_verified_at=datetime(2026, 8, 31, 12, 0),
        )

    db_session.add_all(
        [
            _u(U1_USER_ID, "u1@example.com"),
            _u(U2_USER_ID, "u2@example.com"),
            _u(U3_USER_ID, "u3@example.com"),
        ]
    )
    # These three are stand-ins for existing books, not brand-new signups.
    # Seed a DONE report seven calendar days before the frozen batch, at
    # 16:00 ET so the normal window remains strictly later than the floor.
    # New-user cold start is covered by test_window_data.py.
    baseline = (shared_compute_clock - timedelta(days=7)).replace(hour=16)
    for uid in (U1_USER_ID, U2_USER_ID, U3_USER_ID):
        db_session.add(
            Report(
                user_id=uid,
                report_date=baseline.date(),
                report_type="incremental",
                session_node="fixture_seed",
                status="success",
                report_md="fixture watermark seed",
                period_start=baseline,
                period_end=baseline,
            )
        )
    db_session.add_all(
        [
            _h(user_id=U1_USER_ID, name="NVIDIA", ticker="NVDA", asset_class="EQUITY_US_TECH"),
            _h(user_id=U1_USER_ID, name="Apple", ticker="AAPL", asset_class="STOCK"),
            _h(
                user_id=U1_USER_ID,
                name="Invesco QQQM",
                ticker="QQQM",
                asset_class="EQUITY_US_BROAD",
            ),
            _h(
                user_id=U1_USER_ID,
                name="Offshore Fund",
                fund_code="110011",
                currency="CNY",
                asset_class="EQUITY_CN",
            ),
            _h(
                user_id=U1_USER_ID,
                name="Cash",
                pricing_mode="manual",
                asset_class="CASH_EQUIV",
                current_value=Decimal("1000"),
            ),
            _h(user_id=U2_USER_ID, name="NVIDIA", ticker="NVDA", asset_class="EQUITY_US_TECH"),
            _h(user_id=U2_USER_ID, name="Apple", ticker="AAPL", asset_class="EQUITY_US_TECH"),
            _h(
                user_id=U2_USER_ID,
                name="Tencent",
                ticker="0700.HK",
                currency="HKD",
                asset_class="EQUITY_CN",
            ),
            _h(
                user_id=U2_USER_ID,
                name="Cash",
                pricing_mode="manual",
                asset_class="CASH_EQUIV",
                current_value=Decimal("500"),
            ),
            _h(
                user_id=U3_USER_ID,
                name="CSI 500 ETF",
                ticker="513650.SS",
                currency="CNY",
                asset_class="EQUITY_BROAD",
            ),
            _h(
                user_id=U3_USER_ID,
                name="Gold Fund",
                fund_code="019547",
                currency="CNY",
                asset_class="PRECIOUS_METALS",
            ),
            _h(user_id=U3_USER_ID, name="Gold ETF", ticker="SGOL", asset_class="PRECIOUS_METALS"),
        ]
    )
    db_session.flush()
    return {"U1": U1_USER_ID, "U2": U2_USER_ID, "U3": U3_USER_ID}


@pytest.fixture
def app_client(db_session: Session) -> Generator[TestClient, None, None]:
    """TestClient with DB and identity dependencies overridden for the test DB.

    Only `current_principal` needs overriding (PR #181 review): every
    identity-bearing route depends on it now, not on `get_current_user_id`
    directly — `current_principal` calls that as a plain function, not a
    FastAPI sub-dependency, so overriding it separately would do nothing.
    """
    from app.core.database import get_session

    def _override_session() -> Generator[Session, None, None]:
        yield db_session

    def _override_principal() -> Principal:
        return Principal(user_id=TEST_USER_ID)

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[current_principal] = _override_principal
    try:
        # Match production uvicorn --proxy-headers so XFF rewrites
        # request.client without an app-level parser (issue #190).
        #
        # The ignore below is a stub-granularity mismatch, not a real bug:
        # uvicorn's ProxyHeadersMiddleware is typed against the strict
        # TypedDict ASGI scope/event protocol (HTTPScope | WebSocketScope |
        # LifespanScope, typed message unions), while Starlette's
        # TestClient/FastAPI.__call__ are typed against the older loose ASGI
        # convention (Callable[[MutableMapping[str, Any], ...], ...]). Both
        # are valid ASGI3 callables at runtime.
        yield TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"))  # type: ignore[arg-type]
    finally:
        app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _no_unmocked_intel_classifiers() -> Generator[None, None, None]:
    """Every collection/search test must explicitly mock its classifier boundary."""
    from app.services import instrument_news_capture, intel_deepen

    with (
        patch.object(
            instrument_news_capture,
            "classify_headlines",
            side_effect=AssertionError("collection classifier must be mocked"),
        ),
        patch.object(
            intel_deepen,
            "classify_headlines",
            side_effect=AssertionError("search classifier must be mocked"),
        ),
    ):
        yield
