"""Acceptance tests for issue #956."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezones import today_et
from app.models.user import User
from app.tests.conftest import TEST_USER_ID, seed_user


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
        "/me/api-tokens", json={"name": "writer-956", "permission": "holdings_write"}
    )
    assert token.status_code == 201
    return {"Authorization": f"Bearer {token.json()['token']}"}


def _stock(ticker: str, watch_tier: str | None = None, shares: str = "0") -> dict[str, object]:
    row: dict[str, object] = {
        "name": ticker,
        "currency": "USD",
        "pricing_mode": "auto",
        "ticker": ticker,
        "asset_type": "stock",
        "shares": shares,
    }
    if watch_tier is not None:
        row["watch_tier"] = watch_tier
    return row


def test_956_1_post_watched_returns_next_steps_and_plain_omits_it(
    app_client: TestClient, writer: dict[str, str]
) -> None:
    watched = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-watched"},
        json={"version": "0", "holding": _stock("AAPL", watch_tier="watch")},
    )
    assert watched.status_code == 201, watched.text
    steps = watched.json()["next_steps"]
    assert isinstance(steps, list)
    assert len(steps) == 1

    plain = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-plain"},
        json={"version": watched.json()["version"], "holding": _stock("MSFT", shares="1")},
    )
    assert plain.status_code == 201, plain.text
    assert "next_steps" not in plain.json()


def test_956_2_next_steps_differs_between_daily_and_unsubscribed(
    app_client: TestClient, db_session: Session, writer: dict[str, str]
) -> None:
    unsub = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-unsub"},
        json={"version": "0", "holding": _stock("AAPL", watch_tier="watch")},
    )
    assert unsub.status_code == 201, unsub.text
    unsub_steps = unsub.json()["next_steps"]
    assert len(unsub_steps) == 1

    user = db_session.get(User, TEST_USER_ID)
    assert user is not None
    user.subscription_status = "active"
    user.subscription_type = "daily"
    user.report_cadence = "daily"
    user.subscription_expires_on = today_et() + timedelta(days=30)
    db_session.commit()

    daily = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-daily"},
        json={"version": unsub.json()["version"], "holding": _stock("NVDA", watch_tier="focus")},
    )
    assert daily.status_code == 201, daily.text
    daily_steps = daily.json()["next_steps"]
    assert len(daily_steps) == 1
    assert daily_steps != unsub_steps


def test_956_3_patch_setting_tier_returns_next_steps_and_shares_only_omits_it(
    app_client: TestClient, writer: dict[str, str]
) -> None:
    created = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-patch-seed"},
        json={"version": "0", "holding": _stock("AAPL", shares="1")},
    )
    assert created.status_code == 201, created.text
    hid = created.json()["holding"]["id"]

    set_tier = app_client.patch(
        f"/agent/v1/holdings/{hid}",
        headers=writer,
        json={"version": created.json()["version"], "changes": {"watch_tier": "critical"}},
    )
    assert set_tier.status_code == 200, set_tier.text
    assert len(set_tier.json()["next_steps"]) == 1

    shares_only = app_client.patch(
        f"/agent/v1/holdings/{hid}",
        headers=writer,
        json={"version": set_tier.json()["version"], "changes": {"shares": "2"}},
    )
    assert shares_only.status_code == 200, shares_only.text
    assert "next_steps" not in shares_only.json()


def test_956_4_whole_put_returns_next_steps_only_for_new_watched_row(
    app_client: TestClient, writer: dict[str, str]
) -> None:
    seeded = app_client.post(
        "/agent/v1/holdings",
        headers={**writer, "Idempotency-Key": "k-956-put-seed"},
        json={"version": "0", "holding": _stock("AAPL", watch_tier="watch")},
    )
    assert seeded.status_code == 201, seeded.text
    existing = seeded.json()["holding"]

    existing_only = app_client.put(
        "/agent/v1/holdings",
        headers=writer,
        json={
            "version": seeded.json()["version"],
            "holdings": [{**existing, "shares": "1"}],
            "delete_ids": [],
        },
    )
    assert existing_only.status_code == 200, existing_only.text
    assert "next_steps" not in existing_only.json()

    with_new = app_client.put(
        "/agent/v1/holdings",
        headers=writer,
        json={
            "version": existing_only.json()["version"],
            "holdings": [existing_only.json()["holdings"][0], _stock("MSFT", watch_tier="focus")],
            "delete_ids": [],
        },
    )
    assert with_new.status_code == 200, with_new.text
    assert len(with_new.json()["next_steps"]) == 1


def test_956_5_idempotent_replay_of_watched_post_matches_first_response(
    app_client: TestClient, writer: dict[str, str]
) -> None:
    payload = {"version": "0", "holding": _stock("AAPL", watch_tier="watch")}
    headers = {**writer, "Idempotency-Key": "k-956-replay"}
    first = app_client.post("/agent/v1/holdings", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    assert len(first.json()["next_steps"]) == 1

    replay = app_client.post("/agent/v1/holdings", headers=headers, json=payload)
    assert replay.status_code == 201, replay.text
    assert replay.headers.get("Idempotency-Replayed") == "true"
    assert replay.json() == first.json()
