"""Issue #995: News Flash event grouping and seven-day deduplication."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import database
from app.core.timezones import ET
from app.models.holding import Holding
from app.models.intel import IntelCollectionRun, IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.user import User
from app.services import news_flash
from app.services.email_sender import NewsFlashItem
from app.tasks import intel_tasks


def _seed_flash_user(
    db_session: Session,
    *,
    email: str | None = None,
    cadence: str = "weekly",
    subscription_type: str = "jade",
    news_flash_enabled: bool = True,
) -> User:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        auth_provider="supabase",
        auth_subject=f"sub-{uid}",
        email=email or f"flash-995-{uid}@example.com",
        status="active",
        locale="en",
        base_currency="USD",
        report_cadence=cadence,
        subscription_status="active",
        subscription_type=subscription_type,
        news_flash_enabled=news_flash_enabled,
        email_verified_at=datetime(2026, 12, 1, tzinfo=UTC),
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
    shares: Decimal = Decimal("10"),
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
    event: str | None = None,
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
    assessment: dict[str, object] = {
        "impact": "structural",
        "assessed_at": assessed_at_iso,
        "fact_en": fact_en,
        "fact_zh": fact_en,
    }
    if event is not None:
        assessment["event"] = event
    link = NewsInstrument(
        news_id=news_row.id,
        identifier=identifier,
        relation=relation,
        related_to=related_to,
        assessment=assessment,
    )
    db_session.add(link)
    db_session.flush()
    return news_row, link


class _OkDeepen:
    def __init__(self, *args: object, **kwargs: object) -> None:
        self.pool_items: list[object] = []
        self.theme_counts: dict[str, int] = {}
        self.theme_counts_development: dict[str, int] = {}
        self.errors: list[str] = []

    def collected(self, identifier: str, items: object) -> None:
        pass

    def finish(self, *args: object, **kwargs: object) -> None:
        pass

    def close(self) -> None:
        pass

    def details(self) -> dict[str, object]:
        return {}


def test_01_known_event_same_user_instrument_suppressed(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Acceptance 1: known event for the same user's instrument sends no email and logs reason."""
    user = _seed_flash_user(db_session)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")

    t1 = datetime(2026, 12, 28, 13, 0, tzinfo=ET)
    t2 = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col1 = _create_round(db_session, slot="midday", run_date=t1.date(), started_at=t1)
    _, col2 = _create_round(db_session, slot="midday", run_date=t2.date(), started_at=t2)

    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Microsoft signs 10-year cloud pact",
        published_at=t1 - timedelta(minutes=15),
        assessed_at=col1.started_at,
        fact_en="Microsoft signed a 10-year cloud pact.",
        event="ev-cloud-pact",
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Report reiterates Microsoft decade-long cloud deal",
        published_at=t2 - timedelta(minutes=15),
        assessed_at=col2.started_at,
        fact_en="Microsoft entered a decade-long cloud agreement.",
    )
    db_session.commit()

    monkeypatch.setattr(
        news_flash,
        "openrouter_json",
        lambda *a, **kw: ({"labels": [{"id": 0, "same_as": "e0"}]}, 0.0),
    )
    news_flash.assign_events(db_session, col2.id, t2)

    send_mock = MagicMock(return_value=True)
    monkeypatch.setattr(news_flash, "send_news_flash", send_mock)
    logging.getLogger("app.services.news_flash").disabled = False
    with caplog.at_level(logging.INFO, logger="app.services.news_flash"):
        news_flash.evaluate_and_send_news_flash(db_session, user.id, col2.id, now=t2)

    send_mock.assert_not_called()
    assert any("reason=already_reported" in r.message for r in caplog.records)


def test_02_known_event_other_instrument_still_sent(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 2: event recorded earlier only for another instrument is still sent."""
    user = _seed_flash_user(db_session)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")

    t1 = datetime(2026, 12, 28, 13, 0, tzinfo=ET)
    t2 = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col1 = _create_round(db_session, slot="midday", run_date=t1.date(), started_at=t1)
    _, col2 = _create_round(db_session, slot="midday", run_date=t2.date(), started_at=t2)

    _add_structural_link(
        db_session,
        identifier="NVDA",
        title="Export rule hits chipmakers",
        published_at=t1 - timedelta(minutes=15),
        assessed_at=col1.started_at,
        fact_en="New export rule restricts advanced chip shipments.",
        event="ev-export-rule",
    )
    _, msft_link = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Export rule reaches Microsoft cloud hardware",
        published_at=t2 - timedelta(minutes=15),
        assessed_at=col2.started_at,
        fact_en="New export rule affects Microsoft cloud hardware supply.",
    )
    db_session.commit()

    monkeypatch.setattr(
        news_flash,
        "openrouter_json",
        lambda *a, **kw: ({"labels": [{"id": 0, "same_as": "e0"}]}, 0.0),
    )
    news_flash.assign_events(db_session, col2.id, t2)
    db_session.expire_all()
    refreshed = db_session.get(NewsInstrument, msft_link.id)
    assert refreshed is not None and refreshed.assessment is not None
    assert refreshed.assessment["event"] == "ev-export-rule"

    sent: list[list[NewsFlashItem]] = []

    def fake_send(email: str, *, items: list[NewsFlashItem], **kw: object) -> bool:
        sent.append(items)
        return True

    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)
    news_flash.evaluate_and_send_news_flash(db_session, user.id, col2.id, now=t2)

    assert len(sent) == 1
    assert len(sent[0]) == 1
    assert [ref.identifier for ref in sent[0][0].instruments] == ["MSFT"]


def test_03_same_round_same_event_grouped_newest_headline_and_deduped_instruments(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 3: two articles of one round with same event -> one item, newest headline, deduped instruments with direct winning."""
    user = _seed_flash_user(db_session)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT", shares=Decimal("10"))
    _add_holding(
        db_session,
        user.id,
        name="Beta Corp",
        ticker="BETA",
        shares=Decimal("0"),
        watch_tier="watch",
    )

    t1 = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col = _create_round(db_session, slot="midday", run_date=t1.date(), started_at=t1)

    older_pub = datetime(2026, 12, 29, 12, 0, tzinfo=ET)
    newer_pub = datetime(2026, 12, 29, 12, 30, tzinfo=ET)

    n_old, _ = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Older joint-venture headline",
        published_at=older_pub,
        assessed_at=col.started_at,
        fact_en="Older joint-venture fact.",
    )
    _add_structural_link(
        db_session,
        identifier="BETA",
        title="Older joint-venture headline",
        published_at=older_pub,
        assessed_at=col.started_at,
        fact_en="Older joint-venture fact.",
        relation="supplier",
        related_to="Microsoft",
        news_row=n_old,
    )
    n_new, _ = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Newer joint-venture headline",
        published_at=newer_pub,
        assessed_at=col.started_at,
        fact_en="Newer joint-venture fact.",
        relation="competitor",
        related_to="Beta",
    )
    _add_structural_link(
        db_session,
        identifier="BETA",
        title="Newer joint-venture headline",
        published_at=newer_pub,
        assessed_at=col.started_at,
        fact_en="Newer joint-venture fact.",
        news_row=n_new,
    )
    db_session.commit()

    monkeypatch.setattr(
        news_flash,
        "openrouter_json",
        lambda *a, **kw: (
            {"labels": [{"id": 0, "same_as": None}, {"id": 1, "same_as": 0}]},
            0.0,
        ),
    )
    news_flash.assign_events(db_session, col.id, t1)

    sent: list[list[NewsFlashItem]] = []

    def fake_send(email: str, *, items: list[NewsFlashItem], **kw: object) -> bool:
        sent.append(items)
        return True

    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)
    news_flash.evaluate_and_send_news_flash(db_session, user.id, col.id, now=t1)

    assert len(sent) == 1
    assert len(sent[0]) == 1
    item = sent[0][0]
    assert item.headline == "Newer joint-venture headline"
    assert item.fact == "Newer joint-venture fact."
    assert item.published_et == "2026-12-29 12:30"
    assert [(r.identifier, r.held, r.relation) for r in item.instruments] == [
        ("MSFT", True, None),
        ("BETA", False, None),
    ]


def test_04_event_eight_days_earlier_sent_again(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 4: an event last seen eight days earlier is sent again."""
    user = _seed_flash_user(db_session)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")

    t_old = datetime(2026, 12, 21, 13, 0, tzinfo=ET)
    t_now = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col_old = _create_round(db_session, slot="midday", run_date=t_old.date(), started_at=t_old)
    _, col_now = _create_round(db_session, slot="midday", run_date=t_now.date(), started_at=t_now)

    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Eight days old development",
        published_at=t_old - timedelta(minutes=10),
        assessed_at=col_old.started_at,
        fact_en="Microsoft faced a regulatory inquiry.",
        event="ev-eight-days",
    )
    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Development resurfaces eight days later",
        published_at=t_now - timedelta(minutes=10),
        assessed_at=col_now.started_at,
        fact_en="Microsoft regulatory inquiry continues.",
        event="ev-eight-days",
    )
    db_session.commit()

    sent: list[list[NewsFlashItem]] = []

    def fake_send(email: str, *, items: list[NewsFlashItem], **kw: object) -> bool:
        sent.append(items)
        return True

    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)
    news_flash.evaluate_and_send_news_flash(db_session, user.id, col_now.id, now=t_now)

    assert len(sent) == 1
    assert sent[0][0].headline == "Development resurfaces eight days later"


def test_05_row_without_event_matched_by_news_id(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Acceptance 5: a row without event is matched through its news_id."""
    user = _seed_flash_user(db_session)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")

    t1 = datetime(2026, 12, 28, 13, 0, tzinfo=ET)
    t2 = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col1 = _create_round(db_session, slot="midday", run_date=t1.date(), started_at=t1)
    _, col2 = _create_round(db_session, slot="midday", run_date=t2.date(), started_at=t2)

    legacy_news, _ = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Legacy structural article without event key",
        published_at=t1 - timedelta(minutes=15),
        assessed_at=col1.started_at,
        fact_en="Legacy structural fact.",
        event=None,
    )
    _, link2 = _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Follow-up on legacy structural article",
        published_at=t2 - timedelta(minutes=15),
        assessed_at=col2.started_at,
        fact_en="Follow-up legacy structural fact.",
    )
    db_session.commit()

    monkeypatch.setattr(
        news_flash,
        "openrouter_json",
        lambda *a, **kw: ({"labels": [{"id": 0, "same_as": "e0"}]}, 0.0),
    )
    news_flash.assign_events(db_session, col2.id, t2)
    db_session.expire_all()
    refreshed = db_session.get(NewsInstrument, link2.id)
    assert refreshed is not None and refreshed.assessment is not None
    assert refreshed.assessment["event"] == str(legacy_news.id)

    send_mock = MagicMock(return_value=True)
    monkeypatch.setattr(news_flash, "send_news_flash", send_mock)
    logging.getLogger("app.services.news_flash").disabled = False
    with caplog.at_level(logging.INFO, logger="app.services.news_flash"):
        news_flash.evaluate_and_send_news_flash(db_session, user.id, col2.id, now=t2)

    send_mock.assert_not_called()
    assert any("reason=already_reported" in r.message for r in caplog.records)


def test_06_same_as_chains_and_invalid_references(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 6: same_as chains resolve to one event; self/higher/unknown e<k> count as null."""
    t1 = datetime(2026, 12, 28, 13, 0, tzinfo=ET)
    t2 = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    _, col1 = _create_round(db_session, slot="midday", run_date=t1.date(), started_at=t1)
    _, col2 = _create_round(db_session, slot="midday", run_date=t2.date(), started_at=t2)

    _add_structural_link(
        db_session,
        identifier="MSFT",
        title="Existing development",
        published_at=t1 - timedelta(minutes=10),
        assessed_at=col1.started_at,
        fact_en="Existing development fact.",
        event="ev-existing",
    )

    created: list[tuple[News, NewsInstrument]] = []
    for i in range(6):
        created.append(
            _add_structural_link(
                db_session,
                identifier="MSFT",
                title=f"Article {i}",
                published_at=t2 - timedelta(minutes=60 - i * 5),
                assessed_at=col2.started_at,
                fact_en=f"Fact {i}.",
            )
        )
    db_session.commit()

    monkeypatch.setattr(
        news_flash,
        "openrouter_json",
        lambda *a, **kw: (
            {
                "labels": [
                    {"id": 0, "same_as": "e0"},
                    {"id": 1, "same_as": 0},
                    {"id": 2, "same_as": 1},
                    {"id": 3, "same_as": 3},
                    {"id": 4, "same_as": 5},
                    {"id": 5, "same_as": "e99"},
                ]
            },
            0.0,
        ),
    )
    news_flash.assign_events(db_session, col2.id, t2)
    db_session.expire_all()

    events = []
    for _, link in created:
        row = db_session.get(NewsInstrument, link.id)
        assert row is not None and row.assessment is not None
        events.append(row.assessment.get("event"))

    assert events[0] == "ev-existing"
    assert events[1] == "ev-existing"
    assert events[2] == "ev-existing"
    assert events[3] == str(created[3][0].id)
    assert events[4] == str(created[4][0].id)
    assert events[5] == str(created[5][0].id)


def test_07_assign_events_failure_or_exception_leaves_round_and_flash_working(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Acceptance 7: failed model call or exception in assign_events leaves round and Flash working."""
    user = _seed_flash_user(db_session, email="u7@example.com")
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")
    db_session.commit()

    now_mid = datetime(2026, 12, 29, 13, 0, tzinfo=ET)
    now_eve = datetime(2026, 12, 29, 21, 0, tzinfo=ET)
    created_link_ids: list[uuid.UUID] = []

    def fake_collect(
        session: Session,
        run: object,
        run_now: datetime,
        budget: object,
        on_done: object,
        **kwargs: Any,
    ) -> IntelCollectionRun:
        collection: IntelCollectionRun = kwargs["collection_run"]
        _, l1 = _add_structural_link(
            session,
            identifier="MSFT",
            title=f"First article {run_now.hour}",
            published_at=run_now - timedelta(minutes=20),
            assessed_at=collection.started_at,
            fact_en=f"First fact {run_now.hour}.",
        )
        _, l2 = _add_structural_link(
            session,
            identifier="MSFT",
            title=f"Second article {run_now.hour}",
            published_at=run_now - timedelta(minutes=10),
            assessed_at=collection.started_at,
            fact_en=f"Second fact {run_now.hour}.",
        )
        created_link_ids.extend([l1.id, l2.id])
        collection.status = "ok"
        session.commit()
        return collection

    sent: list[list[NewsFlashItem]] = []

    def fake_send(email: str, *, items: list[NewsFlashItem], **kw: object) -> bool:
        sent.append(items)
        return True

    monkeypatch.setattr(intel_tasks, "SessionLocal", database.SessionLocal)
    monkeypatch.setattr(intel_tasks, "resolve_profiles", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "compute_signals", lambda *a, **kw: {})
    monkeypatch.setattr(intel_tasks, "select_units", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "DeepenRun", _OkDeepen)
    monkeypatch.setattr(intel_tasks, "capture_news", lambda *a, **kw: MagicMock(items=[]))
    monkeypatch.setattr(intel_tasks, "collect_slot_news", fake_collect)
    monkeypatch.setattr(intel_tasks, "build_batch_report", lambda *a, **kw: ("s", "b", "INFO"))
    monkeypatch.setattr(intel_tasks, "send_ops_alert", lambda *a, **kw: True)
    monkeypatch.setattr(news_flash, "send_news_flash", fake_send)

    # Part A: openrouter_json fails inside assign_events
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now_mid)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now_mid.date())
    failing_or = MagicMock(side_effect=httpx.ConnectError("network down"))
    monkeypatch.setattr(news_flash, "openrouter_json", failing_or)
    res_a = intel_tasks.intel_slot_task("midday")
    assert res_a == {"status": "ok"}
    failing_or.assert_called_once()
    assert len(sent) == 1
    assert len(sent[0]) == 2
    db_session.expire_all()
    for lid in created_link_ids:
        link = db_session.get(NewsInstrument, lid)
        assert link is not None and link.assessment is not None
        assert "event" not in link.assessment

    # Part B: assign_events itself raises an unexpected exception
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now_eve)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now_eve.date())
    monkeypatch.setattr(
        intel_tasks,
        "assign_events",
        MagicMock(side_effect=RuntimeError("secret-assign-error")),
    )
    logging.getLogger("app.tasks.intel_tasks").disabled = False
    with caplog.at_level(logging.ERROR, logger="app.tasks.intel_tasks"):
        res_b = intel_tasks.intel_slot_task("evening")
    assert res_b == {"status": "ok"}
    assert len(sent) == 2
    assert len(sent[1]) == 2
    assert any("RuntimeError" in r.message for r in caplog.records)
    assert all(
        "secret-assign-error" not in r.message and r.exc_info is None for r in caplog.records
    )


def test_08_no_opted_in_user_makes_no_call(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Acceptance 8: no opted-in user means no event-grouping model call."""
    user = _seed_flash_user(db_session, email="u8@example.com", news_flash_enabled=False)
    _add_holding(db_session, user.id, name="Microsoft", ticker="MSFT")
    db_session.commit()

    now = datetime(2026, 12, 29, 13, 0, tzinfo=ET)

    def fake_collect(
        session: Session,
        run: object,
        run_now: datetime,
        budget: object,
        on_done: object,
        **kwargs: Any,
    ) -> IntelCollectionRun:
        collection: IntelCollectionRun = kwargs["collection_run"]
        _add_structural_link(
            session,
            identifier="MSFT",
            title="Article A",
            published_at=run_now - timedelta(minutes=20),
            assessed_at=collection.started_at,
            fact_en="Fact A.",
        )
        _add_structural_link(
            session,
            identifier="MSFT",
            title="Article B",
            published_at=run_now - timedelta(minutes=10),
            assessed_at=collection.started_at,
            fact_en="Fact B.",
        )
        collection.status = "ok"
        session.commit()
        return collection

    or_mock = MagicMock(side_effect=AssertionError("openrouter_json must not be called"))
    monkeypatch.setattr(intel_tasks, "SessionLocal", database.SessionLocal)
    monkeypatch.setattr(intel_tasks, "now_et", lambda: now)
    monkeypatch.setattr(intel_tasks, "today_et", lambda: now.date())
    monkeypatch.setattr(intel_tasks, "resolve_profiles", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "compute_signals", lambda *a, **kw: {})
    monkeypatch.setattr(intel_tasks, "select_units", lambda *a, **kw: [])
    monkeypatch.setattr(intel_tasks, "DeepenRun", _OkDeepen)
    monkeypatch.setattr(intel_tasks, "capture_news", lambda *a, **kw: MagicMock(items=[]))
    monkeypatch.setattr(intel_tasks, "collect_slot_news", fake_collect)
    monkeypatch.setattr(intel_tasks, "build_batch_report", lambda *a, **kw: ("s", "b", "INFO"))
    monkeypatch.setattr(intel_tasks, "send_ops_alert", lambda *a, **kw: True)
    monkeypatch.setattr(news_flash, "openrouter_json", or_mock, raising=False)

    res = intel_tasks.intel_slot_task("midday")
    assert res == {"status": "ok"}
    or_mock.assert_not_called()
    links = db_session.scalars(select(NewsInstrument)).all()
    assert len(links) == 2
    assert all("event" not in (link.assessment or {}) for link in links)
