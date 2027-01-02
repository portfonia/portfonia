"""Issue #863 correlation groups acceptance tests on real Postgres; no provider calls."""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.rate_limit import get_backend
from app.models.holding import Holding
from app.models.user import User
from app.services import jade_correlation as correlation
from app.services import jade_price_history as history
from app.services import jade_replay as replay
from app.services.jade_correlation import cluster_correlations, compute_correlation
from app.tests.conftest import TEST_USER_ID, seed_user
from app.tests.test_agent_api import bearer, create
from app.tests.test_jade_replay import E, calendar, holding, series


def _days(count: int = 121) -> list[date]:
    return [E - timedelta(days=count - 1 - i) for i in range(count)]


def _prices_from_returns(returns: np.ndarray) -> list[float]:
    values = [100.0]
    for r in returns:
        values.append(values[-1] * (1.0 + float(r)))
    return values


def _correlated_returns(corr_matrix: np.ndarray, n: int = 120) -> np.ndarray:
    """Construct exact-correlation daily return series via Cholesky on demeaned unit vectors."""
    k = corr_matrix.shape[0]
    rng = np.random.default_rng(863)
    raw = rng.normal(0.0, 1.0, (n, k))
    raw -= raw.mean(axis=0)
    q, _ = np.linalg.qr(raw)
    chol = np.linalg.cholesky(corr_matrix)
    return 0.01 * (q @ chol.T)


@pytest.fixture(autouse=True)
def setup(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_user(db_session, TEST_USER_ID)
    monkeypatch.setattr(replay, "today_et", lambda: E)
    monkeypatch.setattr(correlation, "today_et", lambda: E)
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice_task.delay", lambda _: None
    )
    monkeypatch.setattr(
        history, "fetch_ohlcv_range_bounded", Mock(side_effect=AssertionError("provider call"))
    )
    monkeypatch.setattr(
        history, "fetch_nav_history_pages", Mock(side_effect=AssertionError("provider call"))
    )


def _add_holding(
    session: Session,
    *,
    name: str,
    value: str = "100",
    auto: bool = True,
    ticker: str | None = None,
    fund_code: str | None = None,
    asset_type: str = "other",
    asset_class: str = "STOCK",
    broker: str | None = None,
    position: int = 0,
) -> Holding:
    h = Holding(
        user_id=TEST_USER_ID,
        name=name,
        current_value=Decimal(value),
        currency="USD",
        pricing_mode="auto" if auto else "manual",
        asset_type=asset_type,
        asset_class=asset_class,
        market="US",
        ticker=ticker,
        fund_code=fund_code,
        broker=broker,
        shares=Decimal(1),
        market_price=Decimal(value),
        position=position,
    )
    session.add(h)
    session.flush()
    return h


def test_01_abc_example_groups_a_and_b(db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    corr = np.array([[1.0, 0.90, 0.70], [0.90, 1.0, 0.85], [0.70, 0.85, 1.0]])
    rets = _correlated_returns(corr)
    for idx, (sym, name, val) in enumerate(
        [("AAA", "Alpha", "40"), ("BBB", "Beta", "35"), ("CCC", "Gamma", "25")]
    ):
        series(db_session, f"yf:{sym}", days, _prices_from_returns(rets[:, idx]))
        _add_holding(db_session, name=name, ticker=sym, value=val, position=idx)

    out = compute_correlation(db_session, TEST_USER_ID)
    assert out.status == "ok"
    assert out.window_start == days[0]
    assert out.window_end == days[-1]
    assert out.return_count == 120
    assert out.threshold == "0.80"
    assert out.included_count == 3
    assert out.not_included == []
    assert len(out.groups) == 1
    assert out.groups[0].share == "0.750000"
    assert [(m.name, m.symbol, m.share) for m in out.groups[0].members] == [
        ("Alpha", "AAA", "0.400000"),
        ("Beta", "BBB", "0.350000"),
    ]


def test_02_same_ticker_two_accounts_is_one_instrument_insufficient(db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    rets = np.linspace(-0.01, 0.01, 120)
    series(db_session, "yf:AAPL", days, _prices_from_returns(rets))
    _add_holding(
        db_session, name="Apple IRA", ticker="AAPL", value="60", broker="Fidelity", position=0
    )
    _add_holding(
        db_session, name="Apple Taxable", ticker="AAPL", value="40", broker="Schwab", position=1
    )

    out = compute_correlation(db_session, TEST_USER_ID)
    assert out.status == "insufficient"
    assert out.included_count == 1
    assert out.groups == []
    assert out.not_included == []


def test_03_cash_counts_in_portfolio_total(db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    corr = np.array([[1.0, 0.92], [0.92, 1.0]])
    rets = _correlated_returns(corr)
    series(db_session, "yf:AAA", days, _prices_from_returns(rets[:, 0]))
    series(db_session, "yf:BBB", days, _prices_from_returns(rets[:, 1]))
    _add_holding(db_session, name="Alpha", ticker="AAA", value="30", position=0)
    _add_holding(db_session, name="Beta", ticker="BBB", value="20", position=1)
    _add_holding(
        db_session,
        name="USD Cash",
        asset_type="cash",
        asset_class="CASH_EQUIV",
        auto=False,
        value="50",
        position=2,
    )

    out = compute_correlation(db_session, TEST_USER_ID)
    assert out.status == "ok"
    assert out.included_count == 2
    assert len(out.groups) == 1
    assert out.groups[0].share == "0.500000"
    assert [(m.symbol, m.share) for m in out.groups[0].members] == [
        ("AAA", "0.300000"),
        ("BBB", "0.200000"),
    ]
    assert out.not_included == ["USD Cash"]


def test_04_not_included_short_constant_manual_cash(db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    corr = np.array([[1.0, 0.95], [0.95, 1.0]])
    rets = _correlated_returns(corr)
    series(db_session, "yf:AAA", days, _prices_from_returns(rets[:, 0]))
    series(db_session, "yf:BBB", days, _prices_from_returns(rets[:, 1]))
    # 120 dates -> 119 returns (missing first day)
    series(db_session, "yf:SHORT", days[1:], _prices_from_returns(rets[:119, 0]))
    # Constant series
    series(db_session, "yf:CONST", days, [100.0] * 121)

    _add_holding(db_session, name="Alpha", ticker="AAA", value="20", position=0)
    _add_holding(db_session, name="Beta", ticker="BBB", value="20", position=1)
    _add_holding(db_session, name="Short Fund", ticker="SHORT", value="15", position=2)
    _add_holding(db_session, name="Flat Fund", ticker="CONST", value="15", position=3)
    _add_holding(db_session, name="Private Note", auto=False, value="15", position=4)
    _add_holding(
        db_session,
        name="Cash Reserve",
        asset_type="cash",
        asset_class="CASH_EQUIV",
        auto=False,
        value="15",
        position=5,
    )

    out = compute_correlation(db_session, TEST_USER_ID)
    assert out.status == "ok"
    assert out.included_count == 2
    assert out.not_included == ["Short Fund", "Flat Fund", "Private Note", "Cash Reserve"]


def test_05_exact_threshold_does_not_join() -> None:
    matrix = np.array([[1.0, 0.80], [0.80, 1.0]])
    assert cluster_correlations(matrix, 0.8) == []


def test_06_pending_and_no_holdings(db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    out_empty = compute_correlation(db_session, TEST_USER_ID)
    assert out_empty.status == "no_holdings"
    assert out_empty.groups == []
    assert out_empty.included_count == 0

    _add_holding(db_session, name="Unattempted", ticker="NEW1", value="50", position=0)
    _add_holding(db_session, name="Unattempted2", ticker="NEW2", value="50", position=1)
    out_pending = compute_correlation(db_session, TEST_USER_ID)
    assert out_pending.status == "pending"
    assert out_pending.groups == []
    assert out_pending.not_included == ["Unattempted", "Unattempted2"]


def test_07_auth_rate_limit_and_schema(app_client: TestClient, db_session: Session) -> None:
    days = _days(121)
    calendar(db_session, days)
    holding(db_session, asset_type="cash")
    db_session.commit()

    user = db_session.get(User, TEST_USER_ID)
    assert user is not None
    user.subscription_status = "active"
    user.subscription_type = "daily"
    db_session.commit()

    headers = bearer(create(app_client))
    web_403 = app_client.get("/jade/correlation")
    assert web_403.status_code == 403 and web_403.json()["detail"] == "subscription_required"
    agent_403 = app_client.get("/agent/v1/jade/correlation", headers=headers)
    assert agent_403.status_code == 403 and agent_403.json()["detail"] == "subscription_required"

    user.subscription_type = "jade"
    user.report_cadence = "weekly"
    db_session.commit()

    get_backend().delete(f"agent:jade:interval:{TEST_USER_ID}")
    assert app_client.get("/jade/correlation").status_code == 200
    assert app_client.get("/agent/v1/jade/correlation", headers=headers).status_code == 200
    # Shared Jade 180s interval with replay
    limited = app_client.get("/agent/v1/jade/replay", headers=headers)
    assert limited.status_code == 429 and 1 <= int(limited.headers["Retry-After"]) <= 180

    doc = app_client.get("/agent/openapi.json").json()
    assert "get" in doc["paths"]["/agent/v1/jade/correlation"]
