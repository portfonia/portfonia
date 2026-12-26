"""Acceptance tests for issue #953 PR A."""

from __future__ import annotations

import uuid
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezones import ET, today_et
from app.models.holding import Holding
from app.services import portfolio_weights as pw
from app.services import report_generator as rg
from app.services.intel_records import link_instrument, store_headline
from app.services.news_fetcher import NewsItem
from app.services.report_context import ReportContext
from app.services.report_prompts import _build_pass2_prompt
from app.tests.conftest import TEST_USER_ID, seed_user
from app.tests.test_issue_639_headlines import NOW
from app.tests.test_issue_639_reports import pipeline
from app.tests.test_report_generator import _FAKE_LLM_PASS2, _portfolio_snap

TIER_WEIGHTS = {"watch": 0.05, "focus": 0.10, "critical": 0.15}


@pytest.fixture
def writer(
    app_client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    monkeypatch.setattr("app.tasks.capture_tasks.backfill_ohlcv_task.delay", lambda _: None)
    monkeypatch.setattr("app.tasks.capture_tasks.backfill_fund_navs_task.delay", lambda _: None)
    user = seed_user(db_session, TEST_USER_ID)
    user.subscription_status = "inactive"
    user.subscription_type = None
    user.report_cadence = "none"
    user.credit_cash_balance = Decimal("0.00")
    user.credit_gift_balance = Decimal("60.00")
    user.jade_discount_periods_used = 0
    db_session.commit()
    monkeypatch.setattr("app.core.agent_limits.quiet_retry_after", lambda _: None)
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_access_notice_task.delay", lambda _: None
    )
    monkeypatch.setattr(
        "app.tasks.notification_tasks.send_api_modification_notice_task.delay", lambda _: None
    )
    token = app_client.post(
        "/me/api-tokens", json={"name": "writer-953", "permission": "holdings_write"}
    )
    assert token.status_code == 201
    return {"Authorization": f"Bearer {token.json()['token']}"}


def test_953_1_post_auto_ticker_requires_asset_type(
    app_client: TestClient, db_session: Session, writer: dict[str, str]
) -> None:
    row = {"name": "Apple", "currency": "USD", "pricing_mode": "auto", "ticker": "AAPL"}
    bad = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-bad"},
        json={"version": "0", "holding": row},
    )
    assert bad.status_code == 422, bad.text
    detail = bad.json()["detail"]
    assert detail["code"] == "invalid_holding"
    assert detail["path"] == "holding.asset_type"
    assert db_session.scalars(select(Holding).where(Holding.user_id == TEST_USER_ID)).all() == []

    good = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-good"},
        json={"version": "0", "holding": {**row, "asset_type": "stock"}},
    )
    assert good.status_code == 201, good.text
    assert good.json()["holding"]["asset_type"] == "stock"


def test_953_2_put_replace_all_allows_existing_null_type_and_rejects_new_null_type(
    app_client: TestClient, db_session: Session, writer: dict[str, str]
) -> None:
    legacy = Holding(
        user_id=TEST_USER_ID,
        name="Legacy",
        currency="USD",
        pricing_mode="auto",
        ticker="MSFT",
        asset_type=None,
        market="US",
        capture_supported=True,
        position=0,
    )
    db_session.add(legacy)
    db_session.commit()

    book = app_client.get("/agent/v1/holdings", headers=writer).json()
    existing = book["holdings"][0]
    new_typed = {
        "name": "Apple",
        "currency": "USD",
        "pricing_mode": "auto",
        "ticker": "AAPL",
        "asset_type": "stock",
    }
    ok = app_client.put(
        "/agent/v1/holdings",
        headers=writer,
        json={"version": book["version"], "holdings": [existing, new_typed], "delete_ids": []},
    )
    assert ok.status_code == 200, ok.text
    assert len(ok.json()["holdings"]) == 2

    new_untyped = {
        "name": "Nvidia",
        "currency": "USD",
        "pricing_mode": "auto",
        "ticker": "NVDA",
        "asset_type": None,
    }
    bad = app_client.put(
        "/agent/v1/holdings",
        headers=writer,
        json={
            "version": ok.json()["version"],
            "holdings": [*ok.json()["holdings"], new_untyped],
            "delete_ids": [],
        },
    )
    assert bad.status_code == 422, bad.text
    detail = bad.json()["detail"]
    assert detail["code"] == "invalid_holding"
    assert detail["path"] == "holdings.2.asset_type"


def test_953_3_weighted_identifiers_and_large_weights_with_tiers() -> None:
    holdings = [
        {"ticker": "AAA", "market_value_base": 7_000.0},
        {"ticker": "BBB", "market_value_base": 0.0, "watch_tier": "focus"},
        {"ticker": "CCC", "market_value_base": 0.0},
    ]
    assert pw._weighted_identifiers(holdings, 100_000.0, tier_weights=TIER_WEIGHTS) == [
        (0.10, "BBB"),
        (0.07, "AAA"),
        (0.0, "CCC"),
    ]
    assert pw.large_weight_identifiers(holdings, 100_000.0, tier_weights=TIER_WEIGHTS) == [
        "BBB",
        "AAA",
    ]
    assert pw.large_weight_identifiers(holdings, 100_000.0) == ["AAA"]


def test_953_4_zero_total_book_with_watched_rows() -> None:
    holdings = [
        {"ticker": "AAA", "market_value_base": 0.0, "watch_tier": "watch"},
        {"ticker": "BBB", "market_value_base": 0.0, "watch_tier": "critical"},
        {"ticker": "CCC", "market_value_base": 0.0},
    ]
    assert pw.large_weight_identifiers(holdings, 0.0, tier_weights=TIER_WEIGHTS) == ["BBB", "AAA"]
    assert pw.large_weight_identifiers(holdings, 0.0) == []


def test_953_5_zero_share_critical_stock_among_six_headline_holdings(
    db_session: Session,
) -> None:
    user_id = uuid.UUID("00000000-0000-0000-0000-000000000953")
    seed_user(db_session, user_id)
    base = _portfolio_snap()
    rows = [
        ("S1", 20, None),
        ("S2", 18, None),
        ("S3", 14, None),
        ("S4", 12, None),
        ("S5", 10, None),
        ("S6", 8, None),
        ("CRIT", 0, "critical"),
    ]
    holdings = [
        replace(
            base.holdings[0],
            ticker=ticker,
            asset_type="stock",
            shares=Decimal(0) if ticker == "CRIT" else Decimal(1),
            market_value_base=Decimal(weight),
            market_value=Decimal(weight),
            watch_tier=tier,
        )
        for ticker, weight, tier in rows
    ]
    for ticker, _, _ in rows:
        item = replace(_news_item_for(ticker), published_at=NOW - timedelta(hours=1))
        nid, _ = store_headline(db_session, item, "instrument", "article", "keep")
        link_instrument(db_session, nid, ticker)
    captured_prompts: list[str] = []

    def _capture_llm(_client: object, _model: str, _sys: str, user_prompt: str, **_: object) -> str:
        captured_prompts.append(user_prompt)
        return _FAKE_LLM_PASS2

    with ExitStack() as stack:
        pipeline(
            stack,
            replace(base, holdings=holdings, total_base=Decimal(100)),
            [],
            [_FAKE_LLM_PASS2],
        )
        stack.enter_context(patch.object(rg, "_call_llm", side_effect=_capture_llm))
        report = rg.generate_report(db_session, user_id=user_id, now=NOW, output_lang="en")
    assert report.report_inputs is not None
    selected = list(report.report_inputs["holding_news"])
    assert len(selected) == 6
    assert "CRIT" in selected
    assert len(captured_prompts) == 1
    news_block = captured_prompts[0].split("=== HOLDING-RELEVANT NEWS", 1)[1].split("\n\n", 1)[0]
    prompt_idents = [line[:-1] for line in news_block.splitlines()[1:] if line.endswith(":")]
    assert len(prompt_idents) == 6
    assert "CRIT" in prompt_idents


def _news_item_for(ticker: str) -> NewsItem:
    from app.tests.test_report_generator import _news_item

    return _news_item(f"{ticker} company development")


def test_953_6_pass2_prompt_marks_only_watched_holding() -> None:
    portfolio = {
        "total_base": 10000,
        "base_currency": "USD",
        "fx_rates_as_of": {},
        "holdings": [
            {
                "name": "Watched Co",
                "ticker": "WATCH",
                "currency": "USD",
                "market_value": 0.0,
                "market_value_base": 0.0,
                "asset_class": "STOCK",
                "capture_supported": True,
                "watch_tier": "focus",
            },
            {
                "name": "Plain Co",
                "ticker": "PLAIN",
                "currency": "USD",
                "market_value": 10000.0,
                "market_value_base": 10000.0,
                "asset_class": "STOCK",
                "capture_supported": True,
                "watch_tier": None,
            },
        ],
    }
    prompt = _build_pass2_prompt(portfolio, {}, [], [])
    lines = prompt.splitlines()
    watched_line = next(line for line in lines if "Watched Co" in line)
    plain_line = next(line for line in lines if "Plain Co" in line)
    assert watched_line.endswith(" | watched: focus")
    assert "watched:" not in plain_line


@pytest.mark.parametrize(
    ("plan", "expected_schedule"),
    [
        ("daily", "Monday to Friday at 18:00 ET, or Monday to Friday at 08:30 ET"),
        ("mwf", "Monday, Wednesday and Friday at 18:00 ET, or Monday to Friday at 08:30 ET"),
        ("weekly", "Saturday at 20:00 ET, or Monday at 08:30 ET"),
    ],
)
def test_953_7_subscription_next_steps_match_cadence_and_account_omits_them(
    plan: str,
    expected_schedule: str,
    app_client: TestClient,
    writer: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.subscription.maybe_send_low_balance_reminder", Mock())
    account = app_client.get("/agent/v1/account", headers=writer)
    assert account.status_code == 200, account.text
    assert "next_steps" not in account.json()

    resp = app_client.post("/agent/v1/subscription", json={"type": plan}, headers=writer)
    assert resp.status_code == 200, resp.text
    steps = resp.json()["next_steps"]
    assert len(steps) == 3
    assert expected_schedule in steps[1]
    assert today_et().isoformat() not in steps[0]  # expires_on is next month


def test_953_holding_order_merges_case_variants() -> None:
    ctx = ReportContext()
    ctx.portfolio_summary = {
        "total_base": 100.0,
        "holdings": [
            {"ticker": "aapl", "market_value_base": 20.0},
            {"ticker": "MSFT", "market_value_base": 35.0},
            {"ticker": "AAPL", "market_value_base": 25.0},
        ],
    }
    assert rg._holding_order(ctx) == ["AAPL", "MSFT"]


def test_953_intel_since_midnight_six_days_ago_boundary(
    app_client: TestClient, writer: dict[str, str]
) -> None:
    oldest = datetime.combine(today_et() - timedelta(days=6), time.min, tzinfo=ET)
    ok = app_client.get("/agent/v1/intel", params={"since": oldest.isoformat()}, headers=writer)
    assert ok.status_code == 200, ok.text
    too_old = app_client.get(
        "/agent/v1/intel",
        params={"since": (oldest - timedelta(seconds=1)).isoformat()},
        headers=writer,
    )
    assert too_old.status_code == 422, too_old.text
