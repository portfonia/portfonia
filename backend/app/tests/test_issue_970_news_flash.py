"""Issue #970 PR 2: Jade News Flash migration, API, selection, email, and retry."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from alembic import command
from app.core import database
from app.core.config import get_settings
from app.core.rate_limit import RateLimitUnavailable, get_backend
from app.core.timezones import ET
from app.models.holding import Holding
from app.models.intel import IntelCollectionRun, IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.news_surfaced import NewsSurfaced
from app.models.user import User
from app.models.user_activity import UserActivity
from app.services import email_sender, news_flash
from app.services.email_sender import NewsFlashItem
from app.tasks import intel_tasks, notification_tasks
from app.tests.conftest import TEST_USER_ID


def _seed_flash_user(
    db_session: Session,
    *,
    user_id: uuid.UUID | None = None,
    email: str | None = None,
    locale: str = "en",
    cadence: str = "weekly",
    subscription_status: str = "active",
    subscription_type: str | None = "jade",
    news_flash_enabled: bool = True,
    verified: bool = True,
) -> User:
    uid = user_id or uuid.uuid4()
    user = User(
        id=uid,
        auth_provider="supabase",
        auth_subject=f"sub-{uid}",
        email=email or f"flash-{uid}@example.com",
        status="active",
        locale=locale,
        base_currency="USD",
        report_cadence=cadence,
        subscription_status=subscription_status,
        subscription_type=subscription_type,
        news_flash_enabled=news_flash_enabled,
        email_verified_at=datetime(2026, 12, 1, tzinfo=UTC) if verified else None,
    )
    db_session.add(user)
    db_session.flush()
    return user


def _add_holding(
    db_session: Session,
    user_id: uuid.UUID,
    *,
    name: str,
    ticker: str,
    shares: Decimal | None = Decimal("10"),
    watch_tier: str | None = None,
) -> Holding:
    row = Holding(
        user_id=user_id,
        name=name,
        ticker=ticker,
        pricing_mode="auto",
        asset_type="stock",
        asset_class="STOCK",
        currency="USD",
        shares=shares,
        watch_tier=watch_tier,
    )
    db_session.add(row)
    db_session.flush()
    return row


def _create_round(
    db_session: Session,
    *,
    slot: str,
    run_date: date,
    started_at: datetime,
    status: str = "ok",
) -> tuple[IntelSlotRun, IntelCollectionRun]:
    slot_run = IntelSlotRun(
        slot=slot,
        run_date=run_date,
        started_at=started_at,
        status="running",
        details={},
    )
    db_session.add(slot_run)
    db_session.flush()
    collection = IntelCollectionRun(
        kind="instrument",
        slot_run_id=slot_run.id,
        started_at=started_at,
        status=status,
        stats={},
        errors=[],
    )
    db_session.add(collection)
    db_session.flush()
    return slot_run, collection


def _add_structural_link(
    db_session: Session,
    *,
    identifier: str,
    title: str,
    published_at: datetime,
    assessed_at: datetime,
    fact_en: str,
    fact_zh: str = "",
    impact: str = "structural",
    relation: str | None = None,
    related_to: str | None = None,
    news_row: News | None = None,
) -> tuple[News, NewsInstrument]:
    if news_row is None:
        news_row = News(
            url_hash=uuid.uuid4().hex,
            origin="instrument",
            kind="article",
            intel_label="keep",
            published_at=published_at,
            record={
                "v": 1,
                "kind": "article",
                "title": title,
                "published_at": published_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
        )
        db_session.add(news_row)
        db_session.flush()
    assessed_at_iso = assessed_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    link = NewsInstrument(
        news_id=news_row.id,
        identifier=identifier,
        relation=relation,
        related_to=related_to,
        assessment={
            "impact": impact,
            "assessed_at": assessed_at_iso,
            "fact_en": fact_en,
            "fact_zh": fact_zh or fact_en,
        },
    )
    db_session.add(link)
    db_session.flush()
    return news_row, link


def test_migration_news_flash_enabled_default_and_downgrade(alembic_cfg: Config) -> None:
    """Acceptance 15 (migration): existing users default false; downgrade drops column."""
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k10000000001"]

    command.upgrade(alembic_cfg, "k97000000001")
    engine = create_engine(get_settings().database_url)
    user_id = uuid.uuid4()
    try:
        assert "news_flash_enabled" not in {c["name"] for c in inspect(engine).get_columns("users")}
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO users (
                        id, auth_provider, auth_subject, email, status,
                        locale, base_currency, report_cadence
                    ) VALUES (
                        :id, 'supabase', :sub, :email, 'active',
                        'en', 'USD', 'none'
                    )
                    """
                ),
                {"id": user_id, "sub": f"mig-{user_id}", "email": f"mig-{user_id}@example.com"},
            )

        command.upgrade(alembic_cfg, "head")
        with engine.connect() as conn:
            val = conn.execute(
                text("SELECT news_flash_enabled FROM users WHERE id = :id"),
                {"id": user_id},
            ).scalar_one()
            assert val is False

        command.downgrade(alembic_cfg, "k97000000001")
        assert "news_flash_enabled" not in {c["name"] for c in inspect(engine).get_columns("users")}
    finally:
        command.upgrade(alembic_cfg, "head")
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
        engine.dispose()


def test_patch_news_flash_jade_gating_disable_always_and_activity(
    app_client: TestClient, db_session: Session
) -> None:
    """Acceptance 11 (API): enabling without Jade returns 403; disabling always returns 200."""
    user = _seed_flash_user(
        db_session,
        user_id=TEST_USER_ID,
        subscription_type="daily",
        news_flash_enabled=False,
    )
    db_session.commit()

    me_resp = app_client.get("/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["news_flash_enabled"] is False

    enable_denied = app_client.patch("/me/news-flash", json={"enabled": True})
    assert enable_denied.status_code == 403

    disable_non_jade = app_client.patch("/me/news-flash", json={"enabled": False})
    assert disable_non_jade.status_code == 200
    assert disable_non_jade.json() == {"news_flash_enabled": False}

    # Upgrade to active Jade and enable
    user.subscription_type = "jade"
    db_session.commit()

    enable_ok = app_client.patch("/me/news-flash", json={"enabled": True})
    assert enable_ok.status_code == 200
    assert enable_ok.json() == {"news_flash_enabled": True}
    assert app_client.get("/me").json()["news_flash_enabled"] is True

    activities = (
        db_session.execute(
            select(UserActivity)
            .where(UserActivity.user_id == TEST_USER_ID, UserActivity.event == "settings")
            .order_by(UserActivity.id.asc())
        )
        .scalars()
        .all()
    )
    assert any(a.detail == {"setting": "news_flash_enabled", "value": True} for a in activities)

    # Downgrade preserves saved preference, and disabling still succeeds
    user.subscription_type = "daily"
    db_session.commit()
    assert app_client.get("/me").json()["news_flash_enabled"] is True

    disable_after_downgrade = app_client.patch("/me/news-flash", json={"enabled": False})
    assert disable_after_downgrade.status_code == 200
    assert disable_after_downgrade.json() == {"news_flash_enabled": False}


def test_intel_slot_task_sends_flash_before_deepen_and_isolates_errors(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Acceptance 11: Flash sends before deepening finishes, survives deepen failure and per-user errors."""
    now = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    user_a = _seed_flash_user(db_session, email="a@example.com", cadence="weekly")
    user_b = _seed_flash_user(db_session, email="b@example.com", cadence="weekly")
    user_c = _seed_flash_user(db_session, email="c@example.com", news_flash_enabled=False)
    user_d = _seed_flash_user(db_session, email="d@example.com", subscription_type="daily")
    user_e = _seed_flash_user(db_session, email="e@example.com", verified=False)
    user_f = _seed_flash_user(db_session, email="f@example.com", cadence="weekly")
    user_g = _seed_flash_user(db_session, email="g@example.com", cadence="weekly")

    _add_holding(
        db_session,
        user_a.id,
        name="Beta Corp",
        ticker="BETA",
        shares=Decimal("0"),
        watch_tier="watch",
    )
    for u in (user_b, user_c, user_d, user_e, user_f, user_g):
        _add_holding(db_session, u.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    events: list[str] = []
    b_raised = False
    eval_order: list[uuid.UUID] = []

    def fake_collect(
        session: Session,
        run: object,
        run_now: object,
        budget: object,
        on_done: object,
        **kwargs: Any,
    ) -> IntelCollectionRun:
        collection: IntelCollectionRun = kwargs["collection_run"]
        _add_structural_link(
            session,
            identifier="BETA",
            title="Gamma signs exclusive supply pact affecting Beta",
            published_at=now - timedelta(minutes=20),
            assessed_at=collection.started_at,
            fact_en="Gamma signed an exclusive long-term supply pact with Beta.",
            relation="supplier",
            related_to="Gamma",
        )
        _add_structural_link(
            session,
            identifier="MSFT",
            title="Microsoft signs 10-year cloud agreement",
            published_at=now - timedelta(minutes=15),
            assessed_at=collection.started_at,
            fact_en="Microsoft signed a 10-year cloud infrastructure agreement.",
        )
        collection.status = "ok"
        session.commit()
        return collection

    class FakeDeepen:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.pool_items: list[object] = []
            self.theme_counts: dict[str, int] = {}
            self.theme_counts_development: dict[str, int] = {}
            self.errors: list[str] = []

        def collected(self, identifier: str, items: object) -> None:
            pass

        def finish(self, *args: object, **kwargs: object) -> None:
            events.append("deepen_finish")
            raise RuntimeError("deepen failure")

        def close(self) -> None:
            pass

        def details(self) -> dict[str, object]:
            return {}

    real_eval = news_flash.evaluate_and_send_news_flash

    def guarded_eval(
        session: Session, uid: uuid.UUID, collection_id: uuid.UUID, **kw: object
    ) -> None:
        nonlocal b_raised
        eval_order.append(uid)
        if uid == user_b.id:
            b_raised = True
            raise RuntimeError("secret-user-b-detail")
        if uid == user_f.id:
            # Downgrade after lookup and before evaluation
            f_row = session.get(User, user_f.id)
            assert f_row is not None
            f_row.subscription_type = "daily"
            session.flush()
        real_eval(session, uid, collection_id, now=now)

    sent_calls: list[dict[str, object]] = []

    def fake_send(email: str, **kwargs: object) -> bool:
        events.append(f"flash:{email}")
        sent_calls.append({"email": email, **kwargs})
        return True

    a_id, b_id, e_id, f_id, g_id = user_a.id, user_b.id, user_e.id, user_f.id, user_g.id
    real_lookup = intel_tasks._opted_in_jade_user_ids
    ordered_ids = [a_id, b_id, e_id, f_id, g_id]
    lookup_called = False

    def wrapped_lookup(collection_id: uuid.UUID) -> list[uuid.UUID]:
        nonlocal lookup_called
        lookup_called = True
        found = real_lookup(collection_id)
        assert set(found) == set(ordered_ids)
        return [uid for uid in ordered_ids if uid in found]

    # Run real _opted_in_jade_user_ids query, assert exact membership, return deterministic order
    monkeypatch.setattr(intel_tasks, "SessionLocal", database.SessionLocal)
    monkeypatch.setattr(intel_tasks, "_opted_in_jade_user_ids", wrapped_lookup)
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now.date())
    monkeypatch.setattr(intel_tasks, "resolve_profiles", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "compute_signals", lambda *a, **kw: {})
    monkeypatch.setattr(intel_tasks, "select_units", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "DeepenRun", FakeDeepen)
    monkeypatch.setattr(intel_tasks, "capture_news", lambda *a, **kw: MagicMock(items=[]))
    monkeypatch.setattr(intel_tasks, "collect_slot_news", fake_collect)
    monkeypatch.setattr(intel_tasks, "evaluate_and_send_news_flash", guarded_eval)
    monkeypatch.setattr(news_flash, "openrouter_json", lambda *a, **kw: ({"labels": []}, 0.0))
    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)
    monkeypatch.setattr(intel_tasks, "build_batch_report", lambda *a, **kw: ("s", "b", "INFO"))
    monkeypatch.setattr(intel_tasks, "send_ops_alert", lambda *a, **kw: True)

    logging.getLogger("app.tasks.intel_tasks").disabled = False
    with caplog.at_level(logging.ERROR, logger="app.tasks.intel_tasks"):
        result = intel_tasks.intel_slot_task("midday")

    assert result["status"] == "partial"
    assert lookup_called is True
    assert b_raised is True
    assert eval_order.index(b_id) < eval_order.index(g_id)
    assert e_id in eval_order
    sent_emails = [c["email"] for c in sent_calls]
    assert sent_emails == ["a@example.com", "g@example.com"]
    assert events.index("flash:a@example.com") < events.index("deepen_finish")
    assert events.index("flash:g@example.com") < events.index("deepen_finish")
    assert any("RuntimeError" in r.message for r in caplog.records)
    assert all(
        "secret-user-b-detail" not in r.message and r.exc_info is None for r in caplog.records
    )
    assert db_session.scalars(select(NewsSurfaced)).all() == []


def test_intel_slot_task_per_user_error_and_lookup_failure_leave_round_ok(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Point 1 & 4: per-user error or lookup failure alone leaves an otherwise ok round ok."""
    now_mid = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    now_eve = datetime(2026, 12, 29, 21, 0, tzinfo=ET)
    user_b = _seed_flash_user(db_session, email="b-ok@example.com", cadence="weekly")
    _add_holding(db_session, user_b.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    deepen_finished: list[str] = []

    class OkDeepen:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.pool_items: list[object] = []
            self.theme_counts: dict[str, int] = {}
            self.theme_counts_development: dict[str, int] = {}
            self.errors: list[str] = []

        def collected(self, identifier: str, items: object) -> None:
            pass

        def finish(self, *args: object, **kwargs: object) -> None:
            deepen_finished.append("ok")

        def close(self) -> None:
            pass

        def details(self) -> dict[str, object]:
            return {}

    def ok_collect(
        session: Session,
        run: object,
        run_now: object,
        budget: object,
        on_done: object,
        **kwargs: Any,
    ) -> IntelCollectionRun:
        collection: IntelCollectionRun = kwargs["collection_run"]
        collection.status = "ok"
        session.commit()
        return collection

    monkeypatch.setattr(intel_tasks, "SessionLocal", database.SessionLocal)
    monkeypatch.setattr(intel_tasks, "resolve_profiles", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "compute_signals", lambda *a, **kw: {})
    monkeypatch.setattr(intel_tasks, "select_units", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "DeepenRun", OkDeepen)
    monkeypatch.setattr(intel_tasks, "capture_news", lambda *a, **kw: MagicMock(items=[]))
    monkeypatch.setattr(intel_tasks, "collect_slot_news", ok_collect)
    monkeypatch.setattr(news_flash, "openrouter_json", lambda *a, **kw: ({"labels": []}, 0.0))
    monkeypatch.setattr(intel_tasks, "build_batch_report", lambda *a, **kw: ("s", "b", "INFO"))
    monkeypatch.setattr(intel_tasks, "send_ops_alert", lambda *a, **kw: True)

    # Case 1: per-user evaluation raises
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now_mid)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now_mid.date())
    monkeypatch.setattr(
        intel_tasks,
        "evaluate_and_send_news_flash",
        MagicMock(side_effect=ValueError("per-user-secret")),
    )
    res1 = intel_tasks.intel_slot_task("midday")
    assert res1 == {"status": "ok"}
    assert len(deepen_finished) == 1

    # Case 2: lookup itself raises
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now_eve)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now_eve.date())
    monkeypatch.setattr(
        intel_tasks,
        "_opted_in_jade_user_ids",
        MagicMock(side_effect=RuntimeError("lookup-secret-detail")),
    )
    logging.getLogger("app.tasks.intel_tasks").disabled = False
    with caplog.at_level(logging.ERROR, logger="app.tasks.intel_tasks"):
        res2 = intel_tasks.intel_slot_task("evening")
    assert res2 == {"status": "ok"}
    assert len(deepen_finished) == 2
    assert any("RuntimeError" in r.message for r in caplog.records)
    assert all(
        "lookup-secret-detail" not in r.message and r.exc_info is None for r in caplog.records
    )


def test_multiple_articles_rounds_daily_four_and_same_slot_dedup(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 12: 2 articles -> 1 email (newest first); 4 rounds -> 4 emails; repeat slot -> dedup."""
    user = _seed_flash_user(db_session, cadence="weekly")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    sent: list[list[NewsFlashItem]] = []

    def fake_send(email: str, *, items: list[NewsFlashItem], **kwargs: object) -> bool:
        sent.append(items)
        return True

    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)

    run_day = date(2026, 12, 29)  # Tuesday
    slots = [
        ("pre_open", datetime(2026, 12, 29, 7, 30, tzinfo=ET)),
        ("midday", datetime(2026, 12, 29, 13, 0, tzinfo=ET)),
        ("post_close", datetime(2026, 12, 29, 16, 15, tzinfo=ET)),
        ("evening", datetime(2026, 12, 29, 21, 0, tzinfo=ET)),
    ]

    # Round 1: two qualifying articles
    _, col1 = _create_round(db_session, slot="pre_open", run_date=run_day, started_at=slots[0][1])
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Older structural headline",
        published_at=slots[0][1] - timedelta(hours=2),
        assessed_at=col1.started_at,
        fact_en="Older structural fact.",
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Newer structural headline",
        published_at=slots[0][1] - timedelta(minutes=10),
        assessed_at=col1.started_at,
        fact_en="Newer structural fact.",
    )
    db_session.commit()

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col1.id, now=slots[0][1])
    assert len(sent) == 1
    assert len(sent[0]) == 2
    assert sent[0][0].headline == "Newer structural headline"
    assert sent[0][1].headline == "Older structural headline"

    # Repeated call for same slot and day: no second email
    news_flash.evaluate_and_send_news_flash(db_session, user.id, col1.id, now=slots[0][1])
    assert len(sent) == 1

    # Rounds 2, 3, 4: new articles on the same instrument each send another email
    for slot_name, started in slots[1:]:
        _, col = _create_round(db_session, slot=slot_name, run_date=run_day, started_at=started)
        _add_structural_link(
            db_session,
            identifier="MSFT",
            title=f"Follow-up development in {slot_name}",
            published_at=started - timedelta(minutes=5),
            assessed_at=col.started_at,
            fact_en=f"Follow-up structural fact in {slot_name}.",
        )
        db_session.commit()
        news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=started)

    assert len(sent) == 4


def test_daily_cadence_suppresses_within_two_hours_of_briefing(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 13: Daily-cadence user on weekday gets midday (13:00), not post_close (16:15)."""
    user = _seed_flash_user(db_session, cadence="daily")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    sent_slots: list[str] = []

    def fake_send(email: str, *, idempotency_key: str, **kwargs: object) -> bool:
        sent_slots.append(idempotency_key)
        return True

    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)

    run_day = date(2026, 12, 29)  # Tuesday (17:00 ET briefing)
    midday_at = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    post_close_at = datetime(2026, 12, 29, 16, 15, tzinfo=ET)

    _, col_mid = _create_round(db_session, slot="midday", run_date=run_day, started_at=midday_at)
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Midday structural news",
        published_at=midday_at - timedelta(minutes=15),
        assessed_at=col_mid.started_at,
        fact_en="Midday structural fact.",
    )
    _, col_post = _create_round(
        db_session, slot="post_close", run_date=run_day, started_at=post_close_at
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Post-close structural news",
        published_at=post_close_at - timedelta(minutes=15),
        assessed_at=col_post.started_at,
        fact_en="Post-close structural fact.",
    )
    db_session.commit()

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col_post.id, now=post_close_at)
    assert sent_slots == []

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col_mid.id, now=midday_at)
    assert sent_slots == [f"news-flash-{user.id}-midday-2026-12-29"]


def test_zh_hant_delivery_and_forbidden_output_scan(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 14: zh-Hant gets Traditional copy/fact with original headline; scan-hit dropped."""
    user = _seed_flash_user(db_session, locale="zh-Hant", cadence="weekly")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    _add_holding(
        db_session,
        user.id,
        name="Beta",
        ticker="BETA",
        shares=Decimal("0"),
        watch_tier="focus",
    )
    db_session.commit()

    run_day = date(2026, 12, 29)
    started = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col = _create_round(db_session, slot="midday", run_date=run_day, started_at=started)

    clean_news, _ = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Microsoft signs 10-year cloud agreement",
        published_at=datetime(2026, 12, 29, 12, 15, tzinfo=ET),
        assessed_at=col.started_at,
        fact_en="Microsoft signed a 10-year cloud agreement.",
        fact_zh="微软签署了十年期云基础设施协议。",
    )
    _add_structural_link(
        db_session,
        identifier="BETA",
        title="Microsoft signs 10-year cloud agreement",
        published_at=datetime(2026, 12, 29, 12, 15, tzinfo=ET),
        assessed_at=col.started_at,
        fact_en="Microsoft signed a 10-year cloud agreement.",
        fact_zh="微软签署了十年期云基础设施协议。",
        relation="supplier",
        related_to="Gamma",
        news_row=clean_news,
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="You should buy Microsoft shares now",
        published_at=datetime(2026, 12, 29, 12, 30, tzinfo=ET),
        assessed_at=col.started_at,
        fact_en="Clean fact sentence.",
        fact_zh="干净的事实描述。",
    )
    db_session.commit()

    captured: list[dict[str, object]] = []

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_client = MagicMock()

    def capture_post(url: str, *, headers: dict[str, str], json: dict[str, object]) -> MagicMock:
        captured.append({"headers": headers, "json": json})
        return mock_resp

    mock_client.__enter__.return_value.post.side_effect = capture_post
    monkeypatch.setattr(news_flash, "send_news_flash", email_sender.send_news_flash)
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=started)
    assert len(captured) == 1
    headers = captured[0]["headers"]
    payload = captured[0]["json"]
    assert isinstance(headers, dict)
    assert isinstance(payload, dict)
    assert headers["Idempotency-Key"] == f"news-flash-{user.id}-midday-2026-12-29"
    copy = email_sender._NEWS_FLASH_COPY["zh-Hant"]
    relations = copy["relations"]
    assert isinstance(relations, dict)
    assert payload["subject"] == copy["subject"]
    assert "html" not in payload
    body = str(payload["text"])
    assert "微軟" in body
    assert "Microsoft signs 10-year cloud agreement" in body
    assert "You should buy Microsoft" not in body
    assert f"Microsoft (MSFT), {copy['held']}" in body
    expected_through = str(copy["through"]).format(relation=relations["supplier"], name="Gamma")
    assert f"Beta (BETA), {copy['watching']}, {expected_through}" in body
    assert "2026-12-29 12:15 ET" in body
    assert "https://portfonia.com/profile" in body
    assert "http://" not in body


def test_delivery_failure_enqueues_single_retry_and_redis_error_suppresses(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Delivery failure schedules one 300s retry with link IDs; Redis failure sends nothing."""
    user = _seed_flash_user(db_session, cadence="weekly")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    run_day = date(2026, 12, 29)
    started = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col = _create_round(db_session, slot="midday", run_date=run_day, started_at=started)
    _, link = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Microsoft announces new datacenter",
        published_at=started - timedelta(minutes=10),
        assessed_at=col.started_at,
        fact_en="Microsoft announced a new datacenter.",
    )
    db_session.commit()

    retry_mock = MagicMock()
    monkeypatch.setattr(notification_tasks.send_news_flash_retry_task, "apply_async", retry_mock)
    monkeypatch.setattr(news_flash, "send_news_flash", lambda *a, **kw: False)

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=started)
    retry_mock.assert_called_once()
    call_kwargs = retry_mock.call_args.kwargs
    assert call_kwargs["countdown"] == 300
    assert call_kwargs["args"] == [str(user.id), str(col.id), [str(link.id)]]

    # Execute the retry task and confirm it uses the same idempotency key
    retry_keys: list[str] = []

    def fake_retry_send(email: str, *, idempotency_key: str, **kwargs: object) -> bool:
        retry_keys.append(idempotency_key)
        return True

    monkeypatch.setattr(news_flash, "_now_et", lambda: started + timedelta(seconds=300))
    monkeypatch.setattr(news_flash, "send_news_flash", fake_retry_send)
    notification_tasks.send_news_flash_retry_task(str(user.id), str(col.id), [str(link.id)])
    assert retry_keys == [f"news-flash-{user.id}-midday-2026-12-29"]

    # Redis failure on another round suppresses without sending
    _, col2 = _create_round(
        db_session,
        slot="evening",
        run_date=run_day,
        started_at=datetime(2026, 12, 29, 21, 0, tzinfo=ET),
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Evening structural news",
        published_at=datetime(2026, 12, 29, 20, 30, tzinfo=ET),
        assessed_at=col2.started_at,
        fact_en="Evening structural fact.",
    )
    db_session.commit()
    monkeypatch.setattr(get_backend(), "set_nx", MagicMock(side_effect=RateLimitUnavailable()))
    send_mock = MagicMock(return_value=True)
    monkeypatch.setattr(news_flash, "send_news_flash", send_mock)
    logging.getLogger("app.services.news_flash").disabled = False
    with caplog.at_level(logging.ERROR, logger="app.services.news_flash"):
        news_flash.evaluate_and_send_news_flash(
            db_session, user.id, col2.id, now=datetime(2026, 12, 29, 21, 0, tzinfo=ET)
        )
    send_mock.assert_not_called()


def test_retry_suppresses_when_cadence_changed_to_daily_within_two_hours(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Point 2 & 9: weekly user fails at 16:15 ET Tue, changes to daily; retry at 16:20 sends nothing."""
    user = _seed_flash_user(db_session, cadence="weekly")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    db_session.commit()

    run_day = date(2026, 12, 29)  # Tuesday
    t_first = datetime(2026, 12, 29, 16, 15, tzinfo=ET)
    t_retry = datetime(2026, 12, 29, 16, 20, tzinfo=ET)
    _, col = _create_round(db_session, slot="post_close", run_date=run_day, started_at=t_first)
    _, link = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Microsoft announces structural shift",
        published_at=t_first - timedelta(minutes=10),
        assessed_at=col.started_at,
        fact_en="Microsoft announced a structural shift.",
    )
    db_session.commit()

    retry_mock = MagicMock()
    monkeypatch.setattr(notification_tasks.send_news_flash_retry_task, "apply_async", retry_mock)
    monkeypatch.setattr(news_flash, "send_news_flash", lambda *a, **kw: False)

    news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=t_first)
    retry_mock.assert_called_once()

    # User switches cadence to daily before the retry fires at 16:20 ET
    user.report_cadence = "daily"
    db_session.commit()

    retry_send = MagicMock(return_value=True)
    monkeypatch.setattr(news_flash, "send_news_flash", retry_send)
    logging.getLogger("app.services.news_flash").disabled = False
    with caplog.at_level(logging.INFO, logger="app.services.news_flash"):
        news_flash.retry_news_flash(db_session, user.id, col.id, [link.id], now=t_retry)

    retry_send.assert_not_called()
    assert any("reason=briefing_soon" in r.message for r in caplog.records)

    # Empty link_ids logs suppression reason
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.services.news_flash"):
        news_flash.retry_news_flash(db_session, user.id, col.id, [], now=t_retry)
    assert any("reason=no_link_ids" in r.message for r in caplog.records)


def test_watch_tier_with_missing_shares_sends_nothing(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point 3: watch_tier with missing shares (None) is not watching and sends nothing."""
    user = _seed_flash_user(db_session, cadence="weekly")
    _add_holding(
        db_session,
        user.id,
        name="Beta",
        ticker="BETA",
        shares=None,
        watch_tier="watch",
    )
    db_session.commit()

    run_day = date(2026, 12, 29)
    started = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col = _create_round(db_session, slot="midday", run_date=run_day, started_at=started)
    _add_structural_link(
        db_session,
        identifier="BETA",
        title="Beta structural news",
        published_at=started - timedelta(minutes=10),
        assessed_at=col.started_at,
        fact_en="Beta signed a long-term agreement.",
    )
    db_session.commit()

    send_mock = MagicMock(return_value=True)
    monkeypatch.setattr(news_flash, "send_news_flash", send_mock)
    news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=started)
    send_mock.assert_not_called()
