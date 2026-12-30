"""Acceptance and regression tests for issue #970 (PR 1: Key Changes & 4x/day intel slots)."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import httpx
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.core.timezones import ET
from app.models.intel import InstrumentProfile, IntelCollectionRun, IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.paid_intel import IntelArticle, IntelArticleLink
from app.models.report import Report
from app.services import headline_cleaning as hc
from app.services import instrument_news_capture as cap
from app.services import report_generator as rg
from app.services.email_sender import send_report_email
from app.services.headline_cleaning import CleaningConfig
from app.services.instrument_news_sources import CollectedItem
from app.services.instrument_universe import UniverseEntry
from app.services.intel_records import link_instrument, store_headline
from app.services.news_fetcher import NewsItem
from app.services.report_context import ReportContext
from app.tasks import API_QUIET_BEAT_ENTRIES, celery_app
from app.tasks import intel_tasks as task
from app.tests.conftest import seed_user

NOW = datetime(2026, 12, 30, 16, 15, tzinfo=ET)


def _http_response(payload: dict[str, object], cost: float = 0.001) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps(payload)}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "cost": cost},
    }
    return resp


def _lead(
    idx: int,
    title: str = "Nvidia launches new chip",
    summary: str | None = "Nvidia announced a major supply deal with TSMC.",
    kind: str = "article",
    published_at: datetime | None = None,
) -> CollectedItem:
    return CollectedItem(
        title=title,
        published_at=published_at or (NOW - timedelta(hours=1 + idx)),
        url=f"https://example.com/news/{idx}",
        summary=summary,
        kind=kind,
    )


# ---------------------------------------------------------------------------
# Acceptance 1: Assessment inside existing two-stage classification
# ---------------------------------------------------------------------------


def test_acceptance_01_assessment_two_stage_rules() -> None:
    items = [
        _lead(0, "Nvidia signs 5-year supply deal with TSMC", "Contract secures 2nm capacity."),
        _lead(1, "Nvidia updates driver software", "Minor bug fixes in driver."),
        _lead(
            2, "Nvidia faces formal antitrust probe", "Regulators opened a formal investigation."
        ),
    ]
    calls: list[dict[str, object]] = []

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        body = kwargs["json"]
        assert isinstance(body, dict)
        calls.append(body)
        if len(calls) == 1:
            # Screen stage: item 0 material, item 1 routine, item 2 material
            return _http_response(
                {
                    "labels": [
                        {"id": 0, "label": "keep", "impact": "material"},
                        {"id": 1, "label": "keep", "impact": "routine"},
                        {"id": 2, "label": "keep", "impact": "material"},
                    ]
                }
            )
        # Review stage:
        # item 0: structural + valid span -> structural
        # item 1: structural, but screen was routine -> downgraded to material
        # item 2: structural, but evidence span NOT in supplied text -> downgraded to material
        return _http_response(
            {
                "labels": [
                    {
                        "id": 0,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "contract",
                        "evidence": "5-year supply deal with TSMC",
                        "fact_en": "Nvidia signed a 5-year supply deal with TSMC.",
                        "fact_zh": "英伟达与台积电签署五年供应协议。",
                    },
                    {
                        "id": 1,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "competition",
                        "evidence": "updates driver software",
                        "fact_en": "Nvidia updated its driver software.",
                        "fact_zh": "英伟达更新了驱动软件。",
                    },
                    {
                        "id": 2,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "legal",
                        "evidence": "span not present anywhere in input",
                        "fact_en": "Nvidia faces a formal antitrust probe.",
                        "fact_zh": "英伟达面临正式反垄断调查。",
                    },
                ]
            }
        )

    with patch("app.services.headline_cleaning.httpx.post", side_effect=fake_post):
        labels, _cost, error = hc.classify_headlines(items, "NVDA", ["Nvidia"])

    assert error is None
    assert len(calls) == 2  # same screen + review call count
    assert labels == {0: "keep", 1: "keep", 2: "keep"}
    assessments = getattr(labels, "assessments", None)
    assert isinstance(assessments, dict)
    assert assessments[0]["impact"] == "structural"
    assert assessments[0]["kind"] == "contract"
    assert assessments[0]["evidence"] == "5-year supply deal with TSMC"
    assert assessments[0]["fact_en"]
    assert assessments[0]["fact_zh"]
    # Screen routine -> capped at material, no structural-only fields
    assert assessments[1] == {"impact": "material"}
    # Span not in supplied text -> capped at material, no structural-only fields
    assert assessments[2] == {"impact": "material"}


def test_acceptance_01_screen_failed_caps_at_material() -> None:
    items = [
        _lead(0, "Nvidia signs 5-year supply deal with TSMC", "Contract secures 2nm capacity.")
    ]
    attempt = 0

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        nonlocal attempt
        attempt += 1
        if attempt <= 2:
            raise httpx.ReadTimeout("screen timeout")
        return _http_response(
            {
                "labels": [
                    {
                        "id": 0,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "contract",
                        "evidence": "5-year supply deal with TSMC",
                        "fact_en": "Nvidia signed a 5-year supply deal with TSMC.",
                        "fact_zh": "英伟达与台积电签署五年供应协议。",
                    }
                ]
            }
        )

    with patch("app.services.headline_cleaning.httpx.post", side_effect=fake_post):
        labels, _cost, _error = hc.classify_headlines(items, "NVDA", ["Nvidia"])

    assert labels == {0: "keep"}
    assessments = getattr(labels, "assessments", None)
    assert isinstance(assessments, dict)
    assert assessments[0] == {"impact": "material"}


# ---------------------------------------------------------------------------
# Acceptance 2: Assessment-only inputs (A-share filing, US 8-K, stored RSS)
# ---------------------------------------------------------------------------


def test_acceptance_02_assessment_only_inputs(db_session: Session) -> None:
    cfg = CleaningConfig([], [], 0.8, 48)
    prev_collected = NOW - timedelta(hours=6)

    # 1) A-share announcement labelled promo -> stored with null label + assessment
    ashare_entry = UniverseEntry("600519.SS", "600519.SS", "A-Share")
    db_session.add(
        InstrumentProfile(
            identifier="600519.SS",
            market="A-Share",
            name_en="Kweichow Moutai",
            name_zh="贵州茅台",
            aliases=["贵州茅台", "600519"],
            news_collected_at=prev_collected,
        )
    )
    # 2) US 8-K + stored RSS link created after previous news_collected_at
    us_entry = UniverseEntry("NVDA", "NVDA", "US")
    db_session.add(
        InstrumentProfile(
            identifier="NVDA",
            market="US",
            name_en="Nvidia",
            aliases=["Nvidia", "NVDA"],
            news_collected_at=prev_collected,
        )
    )
    rss_item = NewsItem(
        url_hash="rss_hash_001",
        title="Nvidia wins sovereign AI order",
        url="",
        source="",
        published_at=NOW - timedelta(hours=2),
        summary="Nvidia secured a multi-year sovereign AI order.",
    )
    rss_nid, _ = store_headline(db_session, rss_item, "pool", "article", None)
    link_instrument(db_session, rss_nid, "NVDA")
    rss_link_row = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == rss_nid, NewsInstrument.identifier == "NVDA"
        )
    )
    assert rss_link_row is not None
    rss_link_row.created_at = NOW - timedelta(minutes=10)
    db_session.flush()

    a_filing_promo = CollectedItem(
        title="贵州茅台促销活动说明公告",
        published_at=NOW - timedelta(hours=2),
        url="https://eastmoney.example/ann/1",
        summary=None,
        kind="filing",
        filing_form="announcement",
    )
    a_filing_keep = CollectedItem(
        title="贵州茅台关于重大产能扩建的公告",
        published_at=NOW - timedelta(hours=1),
        url="https://eastmoney.example/ann/2",
        summary=None,
        kind="filing",
        filing_form="announcement",
    )
    us_8k = CollectedItem(
        title="Nvidia Form 8-K Item 5.02",
        published_at=NOW - timedelta(hours=1),
        url="https://sec.example/8k/1",
        summary="Executive officer change",
        kind="filing",
        filing_form="8-K",
    )

    seen_batches: list[tuple[list[str], list[str] | None]] = []

    def fake_classify(
        items: list[CollectedItem],
        ticker: str,
        aliases: list[str],
        recent_titles: list[str] | None = None,
        stats: dict[str, float] | None = None,
    ) -> tuple[dict[int, str], float, str | None]:
        seen_batches.append(
            ([x.title for x in items], list(recent_titles) if recent_titles else None)
        )
        label_map = hc.LabelMap()
        for i, item in enumerate(items):
            if "促销" in item.title:
                # Final label is promo -> no assessment emitted (#970 point 1).
                label_map[i] = "promo"
            else:
                label_map[i] = "keep"
                label_map.assessments[i] = {"impact": "material"}
        return label_map, 0.001, None

    with (
        patch.object(cap, "sources_for") as mock_sources,
        patch.object(cap, "classify_headlines", side_effect=fake_classify),
    ):
        mock_sources.return_value = [("eastmoney", lambda: [a_filing_promo, a_filing_keep])]
        cap.collect_instrument_news(db_session, ashare_entry, NOW, cfg)

        mock_sources.return_value = [("sec", lambda: [us_8k])]
        us_result = cap.collect_instrument_news(db_session, us_entry, NOW, cfg)

    # Promo A-share filing stored with null label AND null assessment
    a_promo_news = db_session.scalar(
        select(News).where(
            News.kind == "filing", News.record["title"].astext == a_filing_promo.title
        )
    )
    assert a_promo_news is not None and a_promo_news.intel_label is None
    a_promo_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == a_promo_news.id, NewsInstrument.identifier == "600519.SS"
        )
    )
    assert a_promo_link is not None and a_promo_link.assessment is None

    # Keep A-share filing stored with null label AND material assessment
    a_keep_news = db_session.scalar(
        select(News).where(
            News.kind == "filing", News.record["title"].astext == a_filing_keep.title
        )
    )
    assert a_keep_news is not None and a_keep_news.intel_label is None
    a_keep_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == a_keep_news.id, NewsInstrument.identifier == "600519.SS"
        )
    )
    assert a_keep_link is not None and a_keep_link.assessment is not None
    assert a_keep_link.assessment["impact"] == "material"
    assert "assessed_at" in a_keep_link.assessment

    # US 8-K was NOT sent to classifier; RSS item WAS sent and absent from EXISTING
    us_batch_titles, us_existing = seen_batches[1]
    assert us_8k.title not in us_batch_titles
    assert rss_item.title in us_batch_titles
    assert us_existing is None or rss_item.title not in us_existing

    # RSS item kept null label, got assessment on existing link, did not enter leads
    db_session.refresh(db_session.get(News, rss_nid))
    rss_news = db_session.get(News, rss_nid)
    assert rss_news is not None and rss_news.intel_label is None
    rss_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == rss_nid, NewsInstrument.identifier == "NVDA"
        )
    )
    assert rss_link is not None
    assert rss_link.assessment is not None
    assert rss_link.assessment["impact"] == "material"
    assert all(lead.title != rss_item.title for lead in us_result.leads)

    # Next round: RSS item is NOT sent again
    seen_batches.clear()
    with (
        patch.object(cap, "sources_for", return_value=[]),
        patch.object(cap, "classify_headlines", side_effect=fake_classify),
    ):
        cap.collect_instrument_news(db_session, us_entry, NOW + timedelta(hours=3), cfg)
    assert seen_batches == []


# ---------------------------------------------------------------------------
# Acceptance 8: Migration round-trip + email_sections behavior
# ---------------------------------------------------------------------------


def test_acceptance_08_migration_and_email_sections_backfill(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "k96700000001")
    engine = create_engine(get_settings().database_url)
    u_all = uuid.uuid4()
    u_macro = uuid.uuid4()
    u_empty = uuid.uuid4()
    try:
        with engine.begin() as conn:
            for uid, email, sections in (
                (
                    u_all,
                    "all970@example.com",
                    ["portfolio", "macro", "calendar", "holdings", "exposure"],
                ),
                (u_macro, "macro970@example.com", ["macro"]),
                (u_empty, "empty970@example.com", []),
            ):
                conn.execute(
                    text(
                        "INSERT INTO users (id, auth_provider, email, status, locale, "
                        "base_currency, report_cadence, email_sections) "
                        "VALUES (:id, 'supabase', :email, 'active', 'en', 'USD', 'daily', :sections)"
                    ),
                    {"id": uid, "email": email, "sections": sections},
                )

        command.upgrade(alembic_cfg, "head")
        with engine.begin() as conn:
            rows = {
                row[0]: list(row[1])
                for row in conn.execute(
                    text("SELECT id, email_sections FROM users WHERE id = ANY(:ids)"),
                    {"ids": [u_all, u_macro, u_empty]},
                )
            }
        assert rows[u_all] == [
            "key_changes",
            "portfolio",
            "macro",
            "calendar",
            "holdings",
            "exposure",
        ]
        assert rows[u_macro] == ["key_changes", "macro"]
        assert rows[u_empty] == []

        # Downgrade and upgrade again
        command.downgrade(alembic_cfg, "k96700000001")
        with engine.begin() as conn:
            rows_down = {
                row[0]: list(row[1])
                for row in conn.execute(
                    text("SELECT id, email_sections FROM users WHERE id = ANY(:ids)"),
                    {"ids": [u_all, u_macro, u_empty]},
                )
            }
        assert rows_down[u_all] == ["portfolio", "macro", "calendar", "holdings", "exposure"]
        assert rows_down[u_macro] == ["macro"]
        assert rows_down[u_empty] == []

        command.upgrade(alembic_cfg, "head")
    finally:
        engine.dispose()


def test_acceptance_08_deselect_key_changes_email_vs_web(db_session: Session) -> None:
    uid = uuid.uuid4()
    user = seed_user(db_session, uid, email="sec970@example.com")
    user.email_verified_at = NOW
    user.email_sections = ["portfolio", "macro", "calendar", "holdings", "exposure"]
    report_md = (
        "# Portfonia Holdings Briefing — 2026-12-30 17:00 ET\n\n"
        "> **Data window** — test\n\n"
        "## §0 Key Changes\n\n"
        "**1.** Major development.\n\n"
        "## §1 Portfolio Snapshot\n\n"
        "Snapshot body.\n\n"
        "---\n\n"
        "## Notes & Disclaimer\n\nDisclaimer."
    )
    report = Report(
        user_id=uid,
        report_date=date(2026, 12, 30),
        report_type="incremental",
        session_node="daily_close",
        status="success",
        report_md=report_md,
    )
    db_session.add(report)
    db_session.flush()

    sent_payloads: list[dict[str, object]] = []

    def fake_post(self: object, url: str, **kwargs: object) -> MagicMock:
        sent_payloads.append(kwargs["json"])  # type: ignore[arg-type]
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json.return_value = {"id": "resend-970"}
        return resp

    with patch("app.services.email_sender.httpx.Client.post", fake_post):
        ok = send_report_email(report, db_session)

    assert ok is True
    assert len(sent_payloads) == 1
    assert "§0 Key Changes" not in str(sent_payloads[0]["text"])
    assert "§1 Portfolio Snapshot" in str(sent_payloads[0]["text"])
    # Web report keeps §0 Key Changes untouched
    assert "## §0 Key Changes" in (report.report_md or "")


# ---------------------------------------------------------------------------
# Acceptance 10: Midday and evening rounds + article impact ordering + idempotency
# ---------------------------------------------------------------------------


def test_acceptance_10_midday_evening_slots_and_article_ordering(db_session: Session) -> None:
    # Beat schedule and quiet entries
    for slot, hour, minute in [("midday", 13, 0), ("evening", 21, 0)]:
        entry_name = f"intel-slot-{slot}"
        assert entry_name in celery_app.conf.beat_schedule
        assert API_QUIET_BEAT_ENTRIES[entry_name] is True
        sched = celery_app.conf.beat_schedule[entry_name]["schedule"]
        assert sched._orig_hour == hour
        assert sched._orig_minute == minute

    # Run midday and evening with mocked collection/deepening, verify budget, deepening cfg, and 2nd trigger already_run
    expected_budget = get_settings().INTEL_COLLECT_BUDGET_POST_CLOSE_S
    for slot, hour in [("midday", 13), ("evening", 21)]:
        slot_now = datetime(2026, 12, 30, hour, 0, tzinfo=ET)
        deepen_finished: list[str] = []
        seen_deepen_cfgs: list[object] = []

        class FakeDeepen:
            def __init__(
                self,
                session: object,
                slot_run: object,
                cfg: object,
                *args: object,
                _cfgs: list[object] = seen_deepen_cfgs,
                **kwargs: object,
            ) -> None:
                _cfgs.append(cfg)
                self.pool_items: list[object] = []
                self.theme_counts: dict[str, int] = {}
                self.theme_counts_development: dict[str, int] = {}
                self.errors: list[str] = []

            def collected(self, identifier: str, items: list[object]) -> None:
                pass

            def finish(
                self,
                *args: object,
                _out: list[str] = deepen_finished,
                _slot: str = slot,
                **kwargs: object,
            ) -> None:
                _out.append(_slot)

            def details(self) -> dict[str, object]:
                return {}

            def close(self) -> None:
                pass

        fake_coll = MagicMock(status="ok", errors=[])

        with (
            patch.object(task, "now_et", return_value=slot_now),
            patch.object(task, "today_et", return_value=slot_now.date()),
            patch.object(task, "SessionLocal", return_value=db_session),
            patch.object(task, "intel_universe", return_value=[]),
            patch.object(task, "resolve_profiles", return_value=[]),
            patch.object(task, "capture_news", return_value=MagicMock(items=[])),
            patch.object(task, "collect_slot_news", return_value=fake_coll) as mock_collect,
            patch.object(task, "DeepenRun", FakeDeepen),
            patch.object(task, "build_batch_report", return_value=("subj", "body", "INFO")),
            patch.object(task, "send_ops_alert", return_value=True),
        ):
            res1 = task.intel_slot_task(slot)
            res2 = task.intel_slot_task(slot)

        assert res1 == {"status": "ok"}
        assert res2 == {"status": "already_run"}
        assert deepen_finished == [slot]
        assert mock_collect.call_args.args[3] == expected_budget
        assert len(seen_deepen_cfgs) == 1
        from app.services.intel_deepen_config import load_intel_deepen_config

        assert seen_deepen_cfgs[0] == load_intel_deepen_config()

    # Accepted evening article with structural link appears ahead of two newer routine articles
    evening_slot = db_session.scalar(
        select(IntelSlotRun).where(
            IntelSlotRun.slot == "evening", IntelSlotRun.run_date == date(2026, 12, 30)
        )
    )
    assert evening_slot is not None
    evening_slot.started_at = datetime(2026, 12, 30, 21, 0, tzinfo=ET)
    db_session.flush()

    def _add_article(idx: int, title: str, fetched_at: datetime, impact: str | None) -> None:
        news_item = NewsItem(f"art_hash_{idx}", title, "", "", fetched_at, None)
        nid, _ = store_headline(db_session, news_item, "instrument", "article", "keep")
        link_instrument(
            db_session,
            nid,
            "NVDA",
            assessment={"impact": impact, "assessed_at": fetched_at.isoformat()}
            if impact
            else None,
        )
        art = IntelArticle(
            slot_run_id=evening_slot.id,
            provider="tavily",
            url_key=f"url_key_{idx}",
            news_id=nid,
            status="accepted",
            record={
                "v": 1,
                "kind": "article_body",
                "title": title,
                "published_at": fetched_at.isoformat(),
                "fetched_at": fetched_at.isoformat(),
                "body": "Body text " * 40,
            },
            body_chars=400,
            fetched_at=fetched_at,
        )
        db_session.add(art)
        db_session.flush()
        db_session.add(
            IntelArticleLink(article_id=art.id, identifier="NVDA", theme=None, role="mover")
        )

    base_t = datetime(2026, 12, 30, 21, 5, tzinfo=ET)
    _add_article(1, "Older structural evening story", base_t, "structural")
    _add_article(2, "Newer routine story 1", base_t + timedelta(minutes=5), "routine")
    _add_article(3, "Newer routine story 2", base_t + timedelta(minutes=10), "routine")
    db_session.flush()

    ctx = ReportContext(
        portfolio_summary={
            "total_base": 100000.0,
            "holdings": [
                {
                    "name": "Nvidia",
                    "ticker": "NVDA",
                    "asset_type": "stock",
                    "market_value_base": 100000.0,
                }
            ],
        },
        macro_signals={"hits": []},
    )
    loaded = rg._load_report_articles(
        db_session,
        ctx,
        datetime(2026, 12, 30, 17, 0, tzinfo=ET),
        datetime(2026, 12, 31, 17, 0, tzinfo=ET),
    )
    titles = [a["title"] for a in loaded]
    assert len(titles) == 2  # cap of 2 per holding
    assert titles[0] == "Older structural evening story"
    assert titles[1] == "Newer routine story 2"


# ---------------------------------------------------------------------------
# Acceptance 3: Impact ordering before 6-headline cap
# ---------------------------------------------------------------------------


def test_acceptance_03_structural_older_headline_beats_seven_newer_routine(
    db_session: Session,
) -> None:
    uid = uuid.uuid4()
    seed_user(db_session, uid, email="acc3@example.com")
    start = NOW - timedelta(hours=24)
    end = NOW

    # 1 older structural headline
    old_item = NewsItem(
        "hash_struct",
        "Nvidia signs 10-year foundry agreement",
        "",
        "",
        NOW - timedelta(hours=10),
        None,
    )
    old_nid, _ = store_headline(db_session, old_item, "instrument", "article", "keep")
    link_instrument(
        db_session,
        old_nid,
        "NVDA",
        assessment={"impact": "structural", "assessed_at": NOW.isoformat()},
    )
    # 7 newer routine headlines
    for i in range(7):
        it = NewsItem(
            f"hash_r_{i}",
            f"Nvidia routine mention number {i}",
            "",
            "",
            NOW - timedelta(hours=1, minutes=i),
            None,
        )
        nid, _ = store_headline(db_session, it, "instrument", "article", "keep")
        link_instrument(
            db_session,
            nid,
            "NVDA",
            assessment={"impact": "routine", "assessed_at": NOW.isoformat()},
        )
    db_session.flush()

    from app.services.window_data import load_instrument_news_by_identifier

    linked = load_instrument_news_by_identifier(db_session, start, end, uid, ["NVDA"])
    merged, _ = rg._merge_holding_news([], linked, ["NVDA"])
    titles = [item.title for item in merged["NVDA"]]
    assert len(titles) == 6
    assert titles[0] == "Nvidia signs 10-year foundry agreement"


# ---------------------------------------------------------------------------
# Acceptance 4: Cross-holding dedup, direct vs indirect, combined weight
# ---------------------------------------------------------------------------


def test_acceptance_04_one_development_combined_weight_and_watched() -> None:
    from app.services import key_changes as kc

    portfolio = {
        "total_base": 100_000.0,
        "holdings": [
            {
                "name": "IssuerCo",
                "ticker": "ISS",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 12_000.0,
                "broker": "A",
            },
            {
                "name": "SupplierOne",
                "ticker": "SUP1",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 5_000.0,
                "broker": "A",
            },
            {
                "name": "SupplierOne",
                "ticker": "SUP1",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 4_000.0,
                "broker": "B",
            },
            {
                "name": "SupplierTwo",
                "ticker": "SUP2",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 0.0,
                "watch_tier": "watch",
                "watch_only": True,
                "broker": "A",
            },
        ],
    }
    holding_news = {
        "ISS": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "IssuerCo expands 2nm orders",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            },
            {
                "ref": "H2",
                "impact": "material",
                "title": "IssuerCo raises foundry order volume",
                "url_hash": "u2",
                "published_at": (NOW - timedelta(hours=1)).isoformat(),
            },
        ],
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [
            {"identifier": "ISS", "relation": None, "related_to": None},
            {"identifier": "SUP1", "relation": "supplier", "related_to": "IssuerCo"},
        ],
        "H2": [
            {"identifier": "ISS", "relation": None, "related_to": None},
            {"identifier": "SUP2", "relation": "supplier", "related_to": "IssuerCo"},
        ],
    }
    raw_body = (
        "## §2 Macro Events\n\nBody.\n\n## §3 Holdings Context\n\nBody.\n\n## §4 Exposure & Price Data\n\nBody.\n"
        "<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1", "H2"],
                        "text": "IssuerCo expanded 2nm foundry orders.",
                        "watch": "Whether quarterly wafer shipments rise next quarter.",
                        "follows": None,
                        "resolved": False,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    visible, items = kc.extract_key_changes_sidecar(raw_body, holding_news, [])
    assert "KEY_CHANGES" not in visible
    assert len(items) == 1
    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={"watch": 0.05, "focus": 0.10, "critical": 0.15},
    )
    assert "## §0 Key Changes" in section
    assert section.count("**1.**") == 1
    assert "**2.**" not in section
    assert "IssuerCo (ISS) 12.0%" in section
    assert "SupplierOne (SUP1) 9.0%, through supplier IssuerCo" in section
    assert "SupplierTwo (SUP2) watching, through supplier IssuerCo" in section
    assert "Combined weight: 21.0%." in section
    assert section.count("IssuerCo (ISS)") == 1
    assert section.count("SupplierOne (SUP1)") == 1
    assert section.count("SupplierTwo (SUP2)") == 1


# ---------------------------------------------------------------------------
# Acceptance 5: Top 3 ordering + all 4 watches enter open_questions_out
# ---------------------------------------------------------------------------


def test_acceptance_05_top_three_order_and_all_four_watches_tracked() -> None:
    from app.services import key_changes as kc

    portfolio = {
        "total_base": 100_000.0,
        "holdings": [
            {
                "name": "Alpha",
                "ticker": "AAA",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 10_000.0,
            },
            {
                "name": "Beta",
                "ticker": "BBB",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 30_000.0,
            },
            {
                "name": "Gamma",
                "ticker": "CCC",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 20_000.0,
            },
            {
                "name": "Delta",
                "ticker": "DDD",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 20_000.0,
            },
        ],
    }
    holding_news = {
        "AAA": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "A struct",
                "url_hash": "u1",
                "published_at": (NOW - timedelta(hours=5)).isoformat(),
            }
        ],
        "BBB": [
            {
                "ref": "H2",
                "impact": "material",
                "title": "B mat",
                "url_hash": "u2",
                "published_at": (NOW - timedelta(hours=4)).isoformat(),
            }
        ],
        "CCC": [
            {
                "ref": "H3",
                "impact": "material",
                "title": "C mat old",
                "url_hash": "u3",
                "published_at": (NOW - timedelta(hours=3)).isoformat(),
            }
        ],
        "DDD": [
            {
                "ref": "H4",
                "impact": "material",
                "title": "D mat new",
                "url_hash": "u4",
                "published_at": (NOW - timedelta(hours=1)).isoformat(),
            }
        ],
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [{"identifier": "AAA", "relation": None, "related_to": None}],
        "H2": [{"identifier": "BBB", "relation": None, "related_to": None}],
        "H3": [{"identifier": "CCC", "relation": None, "related_to": None}],
        "H4": [{"identifier": "DDD", "relation": None, "related_to": None}],
    }
    raw_items = [
        {
            "headlines": ["H3"],
            "text": "Gamma news.",
            "watch": "Watch Gamma",
            "follows": None,
            "resolved": False,
        },
        {
            "headlines": ["H4"],
            "text": "Delta news.",
            "watch": "Watch Delta",
            "follows": None,
            "resolved": False,
        },
        {
            "headlines": ["H2"],
            "text": "Beta news.",
            "watch": "Watch Beta",
            "follows": None,
            "resolved": False,
        },
        {
            "headlines": ["H1"],
            "text": "Alpha news.",
            "watch": "Watch Alpha",
            "follows": None,
            "resolved": False,
        },
    ]
    raw_body = "Body\n<!--KEY_CHANGES\n" + json.dumps({"items": raw_items}) + "\nKEY_CHANGES-->"
    _, items = kc.extract_key_changes_sidecar(raw_body, holding_news, [])
    assert len(items) == 4

    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={},
    )
    # Order: H1 (structural) -> H2 (material, 30%) -> H4 (material, 20%, newer than H3)
    assert "**1.** Alpha news." in section
    assert "**2.** Beta news." in section
    assert "**3.** Delta news." in section
    assert "Gamma news." not in section

    oq_out = kc.update_open_questions([], items, headline_links, NOW.isoformat())
    assert len(oq_out) == 4
    assert {q["question"] for q in oq_out} == {
        "Watch Alpha",
        "Watch Beta",
        "Watch Gamma",
        "Watch Delta",
    }


# ---------------------------------------------------------------------------
# Acceptance 6: Open questions lifecycle
# ---------------------------------------------------------------------------


def test_acceptance_06_open_questions_lifecycle(db_session: Session) -> None:
    from app.services import key_changes as kc

    uid = uuid.uuid4()
    seed_user(db_session, uid, email="acc6@example.com")

    # Report without new keys gives empty input
    old_report = Report(
        user_id=uid,
        report_date=date(2026, 12, 1),
        report_type="incremental",
        session_node="daily_close",
        status="success",
        period_start=NOW - timedelta(days=30),
        period_end=NOW - timedelta(days=29),
        report_inputs={"portfolio_summary": {}},
    )
    db_session.add(old_report)
    db_session.flush()
    assert kc.load_open_questions_in(db_session, uid, NOW, None, {"NVDA"}) == []

    # Persist Report 1 through _finish_report opening a question, then read it back as T1 for Report 2
    r1_end = NOW - timedelta(days=2)
    portfolio_nvda = {
        "base_currency": "USD",
        "fx_rates_as_of": {},
        "total_base": 100.0,
        "by_market": {"US": 100.0},
        "by_currency": {"USD": 100.0},
        "by_asset_class": {"STOCK": 100.0},
        "concentration": {},
        "stale_tickers": [],
        "stale_priced_tickers": [],
        "holdings": [
            {
                "name": "Nvidia",
                "ticker": "NVDA",
                "currency": "USD",
                "asset_type": "stock",
                "asset_class": "STOCK",
                "market": "US",
                "broker": "A",
                "market_value": 100.0,
                "market_value_base": 100.0,
                "position": 0,
                "capture_supported": True,
            }
        ],
    }
    holding_news_r1 = {
        "NVDA": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "Draft export rules published",
                "url_hash": "u_r1",
                "published_at": r1_end.isoformat(),
            }
        ]
    }
    headline_links_r1: dict[str, list[dict[str, str | None]]] = {
        "H1": [{"identifier": "NVDA", "relation": None, "related_to": None}]
    }
    r1 = Report(
        user_id=uid,
        report_date=date(2026, 12, 28),
        report_type="incremental",
        session_node="daily_close",
        status="in_progress",
        period_start=r1_end - timedelta(days=1),
        period_end=r1_end,
    )
    db_session.add(r1)
    db_session.flush()
    ctx1 = ReportContext(
        portfolio_summary=portfolio_nvda,
        holding_news=holding_news_r1,
        headline_links=headline_links_r1,
        open_questions_in=[
            {
                "identifiers": ["NVDA"],
                "question": "Stale 31-day question",
                "fact": "Old fact.",
                "opened_at": (NOW - timedelta(days=35)).isoformat(),
                "updated_at": (NOW - timedelta(days=31)).isoformat(),
            }
        ],
        instrument_coverage_complete=True,
        has_material_headlines=True,
        period_start=(r1_end - timedelta(days=1)).isoformat(),
        period_end=r1_end.isoformat(),
    )
    raw_body_r1 = (
        "## §2 Macro Events\n\nQuiet.\n\n## §3 Holdings Context\n\nQuiet.\n\n## §4 Exposure & Price Data\n\nQuiet.\n"
        "<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": "Draft export rules published.",
                        "watch": "Will export rules take effect?",
                        "follows": None,
                        "resolved": False,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    rg._finish_report(db_session, r1, ctx1, uid, date(2026, 12, 28), "en", raw_body_r1, [])
    assert r1.status == "success"

    # Read back for Report 2: stale 31-day question dropped, new question offered as T1
    oq_in = kc.load_open_questions_in(db_session, uid, NOW, None, {"NVDA"})
    assert len(oq_in) == 1
    assert oq_in[0]["question"] == "Will export rules take effect?"
    prompt_block = kc.render_open_questions_block(oq_in)
    assert "T1" in prompt_block
    assert "Will export rules take effect?" in prompt_block

    # Persist Report 2 resolving T1 through _finish_report -> shows outcome once, Report 3 input is empty
    holding_news = {
        "NVDA": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "Export rules finalized",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            }
        ]
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [{"identifier": "NVDA", "relation": None, "related_to": None}]
    }
    r2 = Report(
        user_id=uid,
        report_date=date(2026, 12, 30),
        report_type="incremental",
        session_node="daily_close",
        status="in_progress",
        period_start=r1_end,
        period_end=NOW,
    )
    db_session.add(r2)
    db_session.flush()
    ctx2 = ReportContext(
        portfolio_summary=portfolio_nvda,
        holding_news=holding_news,
        headline_links=headline_links,
        open_questions_in=oq_in,
        instrument_coverage_complete=True,
        has_material_headlines=True,
        period_start=r1_end.isoformat(),
        period_end=NOW.isoformat(),
    )
    raw_body = (
        "## §2 Macro Events\n\nQuiet.\n\n## §3 Holdings Context\n\nQuiet.\n\n## §4 Exposure & Price Data\n\nQuiet.\n"
        "<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": "The final export rules took effect.",
                        "watch": None,
                        "follows": "T1",
                        "resolved": True,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    rg._finish_report(db_session, r2, ctx2, uid, date(2026, 12, 30), "en", raw_body, [])
    assert r2.status == "success"
    assert r2.report_md is not None
    assert (
        r2.report_md.count(
            "**1.** Resolved. Earlier question: Will export rules take effect? "
            "The final export rules took effect."
        )
        == 1
    )
    assert r2.report_md.count("The final export rules took effect.") == 1
    assert kc.load_open_questions_in(db_session, uid, NOW + timedelta(days=1), None, {"NVDA"}) == []

    # Sixth entry displaces least recently updated
    five = [
        {
            "identifiers": ["NVDA"],
            "question": f"Q{i}",
            "fact": f"F{i}",
            "opened_at": (NOW - timedelta(days=10 - i)).isoformat(),
            "updated_at": (NOW - timedelta(days=10 - i)).isoformat(),
        }
        for i in range(5)
    ]
    raw_new = (
        "Body\n<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": "Sixth development.",
                        "watch": "Q6",
                        "follows": None,
                        "resolved": False,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    _, new_items = kc.extract_key_changes_sidecar(raw_new, holding_news, five)
    after_six = kc.update_open_questions(five, new_items, headline_links, NOW.isoformat())
    assert len(after_six) == 5
    questions = {q["question"] for q in after_six}
    assert "Q0" not in questions  # least recently updated displaced
    assert "Q6" in questions


# ---------------------------------------------------------------------------
# Acceptance 7: Coverage completeness, quiet / incomplete / malformed record
# ---------------------------------------------------------------------------


def test_acceptance_07_coverage_and_malformed_record(db_session: Session) -> None:
    from app.services import key_changes as kc

    start = NOW - timedelta(hours=72)
    end = NOW

    # Instrument runs ok within 48h rule + one RSS run partial -> complete
    db_session.add_all(
        [
            IntelCollectionRun(
                kind="instrument",
                started_at=start + timedelta(hours=12),
                status="ok",
                stats={},
                errors=[],
            ),
            IntelCollectionRun(
                kind="instrument",
                started_at=start + timedelta(hours=48),
                status="ok",
                stats={},
                errors=[],
            ),
            IntelCollectionRun(
                kind="rss",
                started_at=start + timedelta(hours=24),
                status="partial",
                stats={},
                errors=["rss err"],
            ),
        ]
    )
    db_session.flush()
    assert kc.is_instrument_coverage_complete(db_session, start, end) is True

    portfolio = {
        "total_base": 100.0,
        "holdings": [
            {
                "name": "Nvidia",
                "ticker": "NVDA",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 100.0,
            }
        ],
    }
    quiet_section = kc.render_key_changes_section(
        items=[],
        holding_news={
            "NVDA": [
                {
                    "ref": "H1",
                    "impact": "routine",
                    "title": "Routine",
                    "url_hash": "u1",
                    "published_at": NOW.isoformat(),
                }
            ]
        },
        headline_links={},
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={},
    )
    assert kc._QUIET_LINE in quiet_section

    # Exact 49-hour gap -> incomplete
    gap_end = start + timedelta(hours=97)  # 48h -> 97h is 49h > 48h
    assert kc.is_instrument_coverage_complete(db_session, start, gap_end) is False
    incomplete_section = kc.render_key_changes_section(
        items=[],
        holding_news={},
        headline_links={},
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=False,
        tier_weights={},
    )
    assert kc._INCOMPLETE_LINE in incomplete_section

    # Material headline + malformed record -> report succeeds with neither statement
    uid = uuid.uuid4()
    seed_user(db_session, uid, email="acc7@example.com")
    mat_news = {
        "NVDA": [
            {
                "ref": "H1",
                "impact": "material",
                "title": "Earnings",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            }
        ]
    }
    report_mal = Report(
        user_id=uid,
        report_date=date(2026, 12, 30),
        report_type="incremental",
        session_node="daily_close",
        status="in_progress",
        period_start=start,
        period_end=end,
    )
    db_session.add(report_mal)
    db_session.flush()
    ctx_mal = ReportContext(
        portfolio_summary={
            "base_currency": "USD",
            "fx_rates_as_of": {},
            "total_base": 100.0,
            "by_market": {"US": 100.0},
            "by_currency": {"USD": 100.0},
            "by_asset_class": {"STOCK": 100.0},
            "concentration": {},
            "stale_tickers": [],
            "stale_priced_tickers": [],
            "holdings": [
                {
                    "name": "Nvidia",
                    "ticker": "NVDA",
                    "currency": "USD",
                    "asset_type": "stock",
                    "asset_class": "STOCK",
                    "market": "US",
                    "broker": "A",
                    "market_value": 100.0,
                    "market_value_base": 100.0,
                    "position": 0,
                    "capture_supported": True,
                }
            ],
        },
        holding_news=mat_news,
        headline_links={"H1": [{"identifier": "NVDA", "relation": None, "related_to": None}]},
        instrument_coverage_complete=True,
        has_material_headlines=True,
        period_start=start.isoformat(),
        period_end=end.isoformat(),
    )
    mal_body = (
        "## §2 Macro Events\n\nQuiet.\n\n## §3 Holdings Context\n\nQuiet.\n\n"
        "## §4 Exposure & Price Data\n\nQuiet.\n<!--KEY_CHANGES\n{bad json\nKEY_CHANGES-->"
    )
    rg._finish_report(db_session, report_mal, ctx_mal, uid, date(2026, 12, 30), "en", mal_body, [])
    assert report_mal.status == "success"
    assert report_mal.report_md is not None
    assert kc._QUIET_LINE not in report_mal.report_md
    assert kc._INCOMPLETE_LINE not in report_mal.report_md
    assert "## §0 Key Changes" not in report_mal.report_md


# ---------------------------------------------------------------------------
# Acceptance 9: Forbidden phrase in Key Changes sets needs_review
# ---------------------------------------------------------------------------


def test_acceptance_09_forbidden_phrase_in_key_changes_triggers_needs_review(
    db_session: Session,
) -> None:
    uid = uuid.uuid4()
    seed_user(db_session, uid, email="acc9@example.com")
    portfolio = {
        "base_currency": "USD",
        "fx_rates_as_of": {},
        "total_base": 100_000.0,
        "by_market": {"US": 100_000.0},
        "by_currency": {"USD": 100_000.0},
        "by_asset_class": {"STOCK": 100_000.0},
        "concentration": {},
        "stale_tickers": [],
        "stale_priced_tickers": [],
        "holdings": [
            {
                "name": "Microsoft",
                "ticker": "MSFT",
                "currency": "USD",
                "asset_type": "stock",
                "asset_class": "STOCK",
                "market": "US",
                "broker": "A",
                "market_value": 100_000.0,
                "market_value_base": 100_000.0,
                "position": 0,
                "capture_supported": True,
            }
        ],
    }
    report = Report(
        user_id=uid,
        report_date=date(2026, 12, 30),
        report_type="incremental",
        session_node="daily_close",
        status="in_progress",
        period_start=NOW - timedelta(days=1),
        period_end=NOW,
    )
    db_session.add(report)
    db_session.flush()
    ctx = ReportContext(
        portfolio_summary=portfolio,
        holding_news={
            "MSFT": [
                {
                    "ref": "H1",
                    "impact": "structural",
                    "title": "Microsoft earnings",
                    "url_hash": "u1",
                    "published_at": NOW.isoformat(),
                }
            ]
        },
        headline_links={"H1": [{"identifier": "MSFT", "relation": None, "related_to": None}]},
        instrument_coverage_complete=True,
        has_material_headlines=True,
        period_start=(NOW - timedelta(days=1)).isoformat(),
        period_end=NOW.isoformat(),
    )
    bad_body = (
        "## §2 Macro Events\n\nQuiet.\n\n## §3 Holdings Context\n\nQuiet.\n\n"
        "## §4 Exposure & Price Data\n\nQuiet.\n<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": "You should buy Microsoft immediately after earnings.",
                        "watch": None,
                        "follows": None,
                        "resolved": False,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    rg._finish_report(db_session, report, ctx, uid, date(2026, 12, 30), "en", bad_body, [])
    db_session.refresh(report)
    assert report.status == "needs_review"
    assert report.report_md is not None and "## §0 Key Changes" in report.report_md


# ---------------------------------------------------------------------------
# Correction round 1 focused tests (points 1-11)
# ---------------------------------------------------------------------------


def test_point_01_assessment_only_for_final_keep() -> None:
    items = [
        _lead(0, "Nvidia signs 5-year supply deal with TSMC", "Contract secures 2nm capacity."),
        _lead(1, "Broad market recap mentions Nvidia", "Nvidia mentioned among 10 stocks."),
        _lead(2, "Top 5 AI stocks to buy including Nvidia", "Stock pick listicle."),
    ]
    calls = 0

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _http_response(
                {
                    "labels": [
                        {"id": 0, "label": "keep", "impact": "material"},
                        {
                            "id": 1,
                            "label": "mention",
                            "impact": "structural",
                            "kind": "contract",
                            "evidence": "Broad market recap mentions Nvidia",
                            "fact_en": "Broad market recap mentioned Nvidia.",
                            "fact_zh": "市场综述提及英伟达。",
                        },
                        {
                            "id": 2,
                            "label": "promo",
                            "impact": "structural",
                            "kind": "outlook",
                            "evidence": "Top 5 AI stocks",
                            "fact_en": "Promo listicle.",
                            "fact_zh": "推广文章。",
                        },
                    ]
                }
            )
        return _http_response(
            {
                "labels": [
                    {
                        "id": 0,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "contract",
                        "evidence": "5-year supply deal with TSMC",
                        "fact_en": "Nvidia signed a 5-year supply deal with TSMC.",
                        "fact_zh": "英伟达与台积电签署五年供应协议。",
                    },
                    {
                        "id": 1,
                        "label": "mention",
                        "impact": "structural",
                        "kind": "contract",
                        "evidence": "Broad market recap mentions Nvidia",
                        "fact_en": "Broad market recap mentioned Nvidia.",
                        "fact_zh": "市场综述提及英伟达。",
                    },
                ]
            }
        )

    with patch("app.services.headline_cleaning.httpx.post", side_effect=fake_post):
        labels, _cost, error = hc.classify_headlines(items, "NVDA", ["Nvidia"])

    assert error is None
    assert labels == {0: "keep", 1: "mention", 2: "promo"}
    assert isinstance(labels, hc.LabelMap)
    assert 0 in labels.assessments and labels.assessments[0]["impact"] == "structural"
    assert 1 not in labels.assessments
    assert 2 not in labels.assessments


def test_point_01_and_11_collect_persists_label_and_assessment(db_session: Session) -> None:
    cfg = CleaningConfig([], [], 0.8, 48)
    entry = UniverseEntry("NVDA", "NVDA", "US")
    db_session.add(
        InstrumentProfile(
            identifier="NVDA", market="US", name_en="Nvidia", aliases=["Nvidia", "NVDA"]
        )
    )
    db_session.flush()
    art = _lead(0, "Nvidia signs 5-year supply deal with TSMC", "Contract secures 2nm capacity.")
    calls = 0

    def fake_post(url: str, **kwargs: object) -> MagicMock:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _http_response({"labels": [{"id": 0, "label": "keep", "impact": "material"}]})
        return _http_response(
            {
                "labels": [
                    {
                        "id": 0,
                        "label": "keep",
                        "impact": "structural",
                        "kind": "contract",
                        "evidence": "5-year supply deal with TSMC",
                        "fact_en": "Nvidia signed a 5-year supply deal with TSMC.",
                        "fact_zh": "英伟达与台积电签署五年供应协议。",
                    }
                ]
            }
        )

    with (
        patch.object(cap, "sources_for", return_value=[("finnhub", lambda: [art])]),
        patch.object(cap, "classify_headlines", hc.classify_headlines),
        patch("app.services.headline_cleaning.httpx.post", side_effect=fake_post),
    ):
        cap.collect_instrument_news(db_session, entry, NOW, cfg)

    row = db_session.scalar(select(News).where(News.record["title"].astext == art.title))
    assert row is not None and row.intel_label == "keep"
    link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == row.id, NewsInstrument.identifier == "NVDA"
        )
    )
    assert link is not None and link.assessment is not None
    assert link.assessment["impact"] == "structural"
    assert link.assessment["kind"] == "contract"


def test_point_02_separate_assessment_only_call(db_session: Session) -> None:
    cfg = CleaningConfig([], [], 0.8, 48)
    prev_collected = NOW - timedelta(hours=6)
    entry = UniverseEntry("0700.HK", "0700.HK", "HK")
    db_session.add(
        InstrumentProfile(
            identifier="0700.HK",
            market="HK",
            name_en="Tencent",
            name_zh="腾讯",
            aliases=["Tencent", "腾讯"],
            news_collected_at=prev_collected,
        )
    )
    rss_item = NewsItem(
        "rss_pool_hk_1", "Tencent launches cloud region", "", "", NOW - timedelta(hours=2), None
    )
    rss_nid, _ = store_headline(db_session, rss_item, "pool", "article", None)
    link_instrument(db_session, rss_nid, "0700.HK")
    rss_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == rss_nid, NewsInstrument.identifier == "0700.HK"
        )
    )
    assert rss_link is not None
    rss_link.created_at = NOW - timedelta(minutes=10)
    db_session.flush()

    ordinary_art = CollectedItem(
        "Tencent reports quarterly earnings growth",
        NOW - timedelta(hours=1),
        "https://example.com/tencent-q",
        "Revenue rose 12%.",
    )
    hk_filing = CollectedItem(
        "Tencent board approves buyback plan",
        NOW - timedelta(minutes=30),
        "https://eastmoney.example/hk/1",
        None,
        kind="filing",
        filing_form="announcement",
    )
    seen_calls: list[tuple[list[str], list[str] | None]] = []

    def fake_classify(
        items: list[CollectedItem],
        ticker: str,
        aliases: list[str],
        recent_titles: list[str] | None = None,
        stats: dict[str, float] | None = None,
    ) -> tuple[hc.LabelMap, float, str | None]:
        seen_calls.append(
            ([x.title for x in items], list(recent_titles) if recent_titles else None)
        )
        lm = hc.LabelMap()
        for i in range(len(items)):
            lm[i] = "keep"
            lm.assessments[i] = {"impact": "material"}
        return lm, 0.001, None

    with (
        patch.object(
            cap,
            "sources_for",
            return_value=[("yahoo", lambda: [ordinary_art]), ("eastmoney", lambda: [hk_filing])],
        ),
        patch.object(cap, "classify_headlines", side_effect=fake_classify),
    ):
        cap.collect_instrument_news(db_session, entry, NOW, cfg)

    assert len(seen_calls) == 2
    # Call 1: ordinary article only, with stored RSS title present in EXISTING
    assert seen_calls[0][0] == [ordinary_art.title]
    assert seen_calls[0][1] is not None and rss_item.title in seen_calls[0][1]
    # Call 2: assessment-only (HK filing + RSS), ordinary kept title in EXISTING, RSS/filing titles excluded
    assert set(seen_calls[1][0]) == {hk_filing.title, rss_item.title}
    assert seen_calls[1][1] is not None
    assert ordinary_art.title in seen_calls[1][1]
    assert rss_item.title not in seen_calls[1][1]
    assert hk_filing.title not in seen_calls[1][1]


def test_point_03_rss_origin_pool_and_null_impact_sentinel(db_session: Session) -> None:
    cfg = CleaningConfig([], [], 0.8, 48)
    prev_collected = NOW - timedelta(hours=6)
    entry = UniverseEntry("AAPL", "AAPL", "US")
    db_session.add(
        InstrumentProfile(
            identifier="AAPL",
            market="US",
            name_en="Apple",
            aliases=["Apple", "AAPL"],
            news_collected_at=prev_collected,
        )
    )
    # Non-pool instrument row with null label must NOT enter RSS assessment-only
    inst_item = NewsItem(
        "inst_null_1", "Apple instrument null row", "", "", NOW - timedelta(hours=2), None
    )
    inst_nid, _ = store_headline(db_session, inst_item, "instrument", "article", None)
    link_instrument(db_session, inst_nid, "AAPL")
    inst_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == inst_nid, NewsInstrument.identifier == "AAPL"
        )
    )
    assert inst_link is not None
    inst_link.created_at = NOW - timedelta(minutes=15)

    # Pool RSS row with null label
    pool_item = NewsItem(
        "pool_null_1", "Apple pool mention row", "", "", NOW - timedelta(hours=2), None
    )
    pool_nid, _ = store_headline(db_session, pool_item, "pool", "article", None)
    link_instrument(db_session, pool_nid, "AAPL")
    pool_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == pool_nid, NewsInstrument.identifier == "AAPL"
        )
    )
    assert pool_link is not None
    pool_link.created_at = NOW - timedelta(minutes=10)
    db_session.flush()

    # Case A: failed call leaves pool_link.assessment as None
    with (
        patch.object(cap, "sources_for", return_value=[]),
        patch.object(
            cap, "classify_headlines", return_value=(hc.LabelMap(), 0.0, "classifier: ReadTimeout")
        ),
    ):
        cap.collect_instrument_news(db_session, entry, NOW, cfg)
    db_session.refresh(pool_link)
    db_session.refresh(inst_link)
    assert pool_link.assessment is None
    assert inst_link.assessment is None

    # Reset news_collected_at so pool_link is eligible again
    prof = db_session.get(InstrumentProfile, "AAPL")
    assert prof is not None
    prof.news_collected_at = prev_collected
    db_session.flush()

    # Case B: succeeded call with no valid assessment (e.g. mention) stores {"impact": None, "assessed_at": ...}
    seen_titles: list[str] = []

    def fake_ok(
        items: list[CollectedItem], *args: object, **kwargs: object
    ) -> tuple[hc.LabelMap, float, None]:
        seen_titles.extend(x.title for x in items)
        lm = hc.LabelMap({i: "mention" for i in range(len(items))})
        return lm, 0.001, None

    with (
        patch.object(cap, "sources_for", return_value=[]),
        patch.object(cap, "classify_headlines", side_effect=fake_ok),
    ):
        cap.collect_instrument_news(db_session, entry, NOW, cfg)

    assert seen_titles == [pool_item.title]  # inst_item excluded because origin != 'pool'
    db_session.refresh(pool_link)
    assert pool_link.assessment is not None
    assert pool_link.assessment["impact"] is None
    assert "assessed_at" in pool_link.assessment


def test_point_04_coverage_uses_pre_cap_material_flag() -> None:
    from app.services import key_changes as kc

    # Six holdings with routine headlines in holding_news (7th holding with material was capped out)
    holding_news = {
        f"S{i}": [
            {
                "ref": f"H{i}",
                "impact": "routine",
                "title": f"Routine {i}",
                "url_hash": f"u{i}",
                "published_at": NOW.isoformat(),
            }
        ]
        for i in range(1, 7)
    }
    portfolio = {
        "total_base": 70_000.0,
        "holdings": [
            {
                "name": f"Stock {i}",
                "ticker": f"S{i}",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 10_000.0,
            }
            for i in range(1, 8)
        ],
    }
    section = kc.render_key_changes_section(
        items=[],
        holding_news=holding_news,
        headline_links={},
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={},
        has_material_headlines=True,
    )
    assert section == ""


def test_point_05_shared_ref_uses_strongest_impact() -> None:
    from app.services import key_changes as kc

    holding_news = {
        "AAA": [
            {
                "ref": "H1",
                "impact": "routine",
                "title": "Shared headline",
                "url_hash": "u1",
                "published_at": (NOW - timedelta(hours=2)).isoformat(),
            },
        ],
        "BBB": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "Shared headline",
                "url_hash": "u1",
                "published_at": (NOW - timedelta(hours=2)).isoformat(),
            },
            {
                "ref": "H2",
                "impact": "material",
                "title": "Other headline",
                "url_hash": "u2",
                "published_at": NOW.isoformat(),
            },
        ],
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [
            {"identifier": "AAA", "relation": None, "related_to": None},
            {"identifier": "BBB", "relation": None, "related_to": None},
        ],
        "H2": [{"identifier": "BBB", "relation": None, "related_to": None}],
    }
    portfolio = {
        "total_base": 100_000.0,
        "holdings": [
            {
                "name": "Alpha",
                "ticker": "AAA",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 50_000.0,
            },
            {
                "name": "Beta",
                "ticker": "BBB",
                "asset_type": "stock",
                "market": "US",
                "market_value_base": 50_000.0,
            },
        ],
    }
    raw_body = (
        "Body\n<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H2"],
                        "text": "Material item.",
                        "watch": None,
                        "follows": None,
                        "resolved": False,
                    },
                    {
                        "headlines": ["H1"],
                        "text": "Shared structural item.",
                        "watch": None,
                        "follows": None,
                        "resolved": False,
                    },
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    _, items = kc.extract_key_changes_sidecar(raw_body, holding_news, [])
    assert len(items) == 2
    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={},
    )
    assert "**1.** Shared structural item." in section
    assert "**2.** Material item." in section


def test_point_06_and_07_watch_only_unpriced_and_removed_holding() -> None:
    from app.services import key_changes as kc
    from app.services.portfolio_calculator import Concentration, HoldingValue, PortfolioSnapshot
    from app.services.report_serializers import _serialize_portfolio

    snap = PortfolioSnapshot(
        base_currency="USD",
        fx_rates_as_of={},
        total_base=Decimal("100000"),
        by_market={"US": Decimal("100000")},
        by_currency={"USD": Decimal("100000")},
        by_asset_type={"stock": Decimal("100000")},
        by_asset_class={"STOCK": Decimal("100000")},
        concentration=Concentration(
            top_holding_name="HeldCo",
            top_holding_ratio=Decimal("1"),
            top_holding_asset_class="STOCK",
            top3_ratio=Decimal("1"),
            top_asset_class_name="STOCK",
            top_asset_class_ratio=Decimal("1"),
            single_holding_watch=False,
            single_holding_high=False,
            top3_watch=False,
            asset_class_watch=False,
            asset_class_high=False,
        ),
        stale_tickers=[],
        stale_priced_tickers=[],
        holdings=[
            HoldingValue(
                holding_id=uuid.uuid4(),
                name="HeldCo",
                ticker="HELD",
                fund_code=None,
                currency="USD",
                asset_type="stock",
                asset_class="STOCK",
                market="US",
                market_value=Decimal("100000"),
                market_value_base=Decimal("100000"),
                price_as_of=NOW,
                shares=Decimal("100"),
            ),
            HoldingValue(
                holding_id=uuid.uuid4(),
                name="WatchNoPrice",
                ticker="WNP",
                fund_code=None,
                currency="EUR",
                asset_type="stock",
                asset_class="STOCK",
                market="Europe",
                market_value=None,
                market_value_base=None,
                price_as_of=None,
                shares=Decimal("0"),
                watch_tier="watch",
            ),
        ],
    )
    portfolio = _serialize_portfolio(snap)
    holding_news = {
        "HELD": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "News",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            }
        ]
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [
            {"identifier": "HELD", "relation": None, "related_to": None},
            {"identifier": "WNP", "relation": "supplier", "related_to": "HeldCo"},
            {"identifier": "REMOVED", "relation": None, "related_to": None},
        ]
    }
    raw_body = (
        "Body\n<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": "Update.",
                        "watch": None,
                        "follows": None,
                        "resolved": False,
                    }
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    _, items = kc.extract_key_changes_sidecar(raw_body, holding_news, [])
    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={"watch": 0.05},
    )
    assert "HeldCo (HELD) 100.0%" in section
    assert "WatchNoPrice (WNP) watching, through supplier HeldCo" in section
    assert "unpriced" not in section
    assert "incomplete" not in section
    assert "REMOVED" not in section


def test_point_08_record_parsing_strict_unclosed_and_missing(caplog: object) -> None:
    import logging

    from app.services import key_changes as kc
    from app.services.macro_coverage import extract_macro_sidecar

    holding_news = {
        "NVDA": [
            {
                "ref": "H1",
                "impact": "material",
                "title": "Title",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            }
        ]
    }
    oq_in = [
        {
            "identifiers": ["NVDA"],
            "question": "Q1",
            "fact": "F1",
            "opened_at": NOW.isoformat(),
            "updated_at": NOW.isoformat(),
        }
    ]

    # Strict resolved (only JSON true) and strict string text
    raw = (
        "Body\n<!--KEY_CHANGES\n"
        + json.dumps(
            {
                "items": [
                    {
                        "headlines": ["H1"],
                        "text": 12345,
                        "watch": None,
                        "follows": "T1",
                        "resolved": True,
                    },
                    {
                        "headlines": ["H1"],
                        "text": "Valid text.",
                        "watch": None,
                        "follows": "T1",
                        "resolved": "true",
                    },
                ]
            }
        )
        + "\nKEY_CHANGES-->"
    )
    _, items = kc.extract_key_changes_sidecar(raw, holding_news, oq_in)
    assert len(items) == 1
    assert items[0].text == "Valid text."
    assert items[0].resolved is False

    # Unclosed KEY_CHANGES before MACRO_COVERAGE must not lose MACRO_COVERAGE
    kc_logger = logging.getLogger("app.services.key_changes")
    kc_logger.disabled = False
    unclosed = (
        'Body text.\n<!--KEY_CHANGES\n{"items": [{"headlines": ["H1"], "text": "Cut off\n'
        '<!--MACRO_COVERAGE\n{"items": [{"development_key": "fed-rates", "theme_keys": ["rates"], '
        '"coverage_mode": "NEW", "depth_tier": "anchor", "facts_covered": ["f"], '
        '"explanations_covered": ["e"], "open_questions": [], "observables": [], '
        '"affected_identifiers": [], "paragraph_excerpt": "p"}]}\nMACRO_COVERAGE-->'
    )
    with caplog.at_level(logging.WARNING, logger="app.services.key_changes"):  # type: ignore[attr-defined]
        stripped, unclosed_items = kc.extract_key_changes_sidecar(unclosed, holding_news, [])
    assert unclosed_items == []
    assert "KEY_CHANGES" not in stripped
    assert "<!--MACRO_COVERAGE" in stripped
    visible_after_macro, macro_items = extract_macro_sidecar(stripped)
    assert visible_after_macro == "Body text."
    assert len(macro_items) == 1 and macro_items[0].development_key == "fed-rates"

    # Missing record: warning depends on expect_record, not headline count (#970 round 2 point 2).
    caplog.clear()  # type: ignore[attr-defined]
    with caplog.at_level(logging.WARNING, logger="app.services.key_changes"):  # type: ignore[attr-defined]
        vis_expected, missing_items = kc.extract_key_changes_sidecar(
            "Plain body without record.", {}, [], expect_record=True
        )
    assert vis_expected == "Plain body without record."
    assert missing_items == []
    assert any("missing" in rec.message.lower() for rec in caplog.records)  # type: ignore[attr-defined]

    # Legacy inputs (expect_record=False) emit no warning even with headlines present.
    caplog.clear()  # type: ignore[attr-defined]
    with caplog.at_level(logging.WARNING, logger="app.services.key_changes"):  # type: ignore[attr-defined]
        vis_legacy, legacy_items = kc.extract_key_changes_sidecar(
            "Plain body without record.", holding_news, [], expect_record=False
        )
    assert vis_legacy == "Plain body without record."
    assert legacy_items == []
    assert not any("missing" in rec.message.lower() for rec in caplog.records)  # type: ignore[attr-defined]


def test_point_09_migration_downgrade_keeps_midday_evening_rows(alembic_cfg: Config) -> None:
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(get_settings().database_url)
    mid_id = uuid.uuid4()
    eve_id = uuid.uuid4()
    c_mid = uuid.uuid4()
    c_eve = uuid.uuid4()
    try:
        with engine.begin() as conn:
            for sid, cid, slot in ((mid_id, c_mid, "midday"), (eve_id, c_eve, "evening")):
                conn.execute(
                    text(
                        "INSERT INTO intel_slot_runs (id, slot, run_date, started_at, status, details) "
                        "VALUES (:id, :slot, '2026-12-30', now(), 'ok', '{}'::jsonb)"
                    ),
                    {"id": sid, "slot": slot},
                )
                conn.execute(
                    text(
                        "INSERT INTO intel_collection_runs (id, kind, slot_run_id, started_at, status, stats, errors) "
                        "VALUES (:cid, 'instrument', :sid, now(), 'ok', '{}'::jsonb, '[]'::jsonb)"
                    ),
                    {"cid": cid, "sid": sid},
                )
        command.downgrade(alembic_cfg, "k96700000001")
        with engine.begin() as conn:
            slots = list(
                conn.execute(
                    text("SELECT slot FROM intel_slot_runs WHERE id = ANY(:ids) ORDER BY slot"),
                    {"ids": [mid_id, eve_id]},
                ).scalars()
            )
            assert slots == ["evening", "midday"]
        command.upgrade(alembic_cfg, "head")
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM intel_collection_runs WHERE id = ANY(:ids)"),
                {"ids": [c_mid, c_eve]},
            )
            conn.execute(
                text("DELETE FROM intel_slot_runs WHERE id = ANY(:ids)"),
                {"ids": [mid_id, eve_id]},
            )
        engine.dispose()


def test_point_10_followup_preserves_open_question_identifiers() -> None:
    from app.services import key_changes as kc

    oq_in = [
        {
            "identifiers": ["NVDA"],
            "question": "Old question?",
            "fact": "Old fact.",
            "opened_at": (NOW - timedelta(days=2)).isoformat(),
            "updated_at": (NOW - timedelta(days=2)).isoformat(),
        }
    ]
    item = kc.KeyChangeItem(
        headlines=["H1"],
        text="Updated fact.",
        watch="Refined question?",
        follows="T1",
        resolved=False,
    )
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [
            {"identifier": "NVDA", "relation": None, "related_to": None},
            {"identifier": "TSM", "relation": "supplier", "related_to": "Nvidia"},
        ]
    }
    oq_out = kc.update_open_questions(oq_in, [item], headline_links, NOW.isoformat())
    assert len(oq_out) == 1
    assert oq_out[0]["identifiers"] == ["NVDA"]
    assert oq_out[0]["fact"] == "Updated fact."
    assert oq_out[0]["question"] == "Refined question?"
    assert oq_out[0]["updated_at"] == NOW.isoformat()


# ---------------------------------------------------------------------------
# Correction round 2 focused tests (points 1, 2, 5)
# ---------------------------------------------------------------------------


def test_round2_01_tiny_watched_position_honors_watch_only_false() -> None:
    from app.services import key_changes as kc
    from app.services.portfolio_calculator import Concentration, HoldingValue, PortfolioSnapshot
    from app.services.report_serializers import _serialize_portfolio

    # 0.001 shares at USD 1.00 rounds to 0.00 market_value_base, yet is a held position (watch_only=False).
    snap = PortfolioSnapshot(
        base_currency="USD",
        fx_rates_as_of={},
        total_base=Decimal("10000"),
        by_market={"US": Decimal("10000")},
        by_currency={"USD": Decimal("10000")},
        by_asset_type={"stock": Decimal("10000")},
        by_asset_class={"STOCK": Decimal("10000")},
        concentration=Concentration(
            top_holding_name="MainCo",
            top_holding_ratio=Decimal("1"),
            top_holding_asset_class="STOCK",
            top3_ratio=Decimal("1"),
            top_asset_class_name="STOCK",
            top_asset_class_ratio=Decimal("1"),
            single_holding_watch=False,
            single_holding_high=False,
            top3_watch=False,
            asset_class_watch=False,
            asset_class_high=False,
        ),
        stale_tickers=[],
        stale_priced_tickers=[],
        holdings=[
            HoldingValue(
                holding_id=uuid.uuid4(),
                name="MainCo",
                ticker="MAIN",
                fund_code=None,
                currency="USD",
                asset_type="stock",
                asset_class="STOCK",
                market="US",
                market_value=Decimal("10000.00"),
                market_value_base=Decimal("10000.00"),
                price_as_of=NOW,
                shares=Decimal("100"),
            ),
            HoldingValue(
                holding_id=uuid.uuid4(),
                name="TinyWatch",
                ticker="TINY",
                fund_code=None,
                currency="USD",
                asset_type="stock",
                asset_class="STOCK",
                market="US",
                market_value=Decimal("0.00"),
                market_value_base=Decimal("0.00"),
                price_as_of=NOW,
                shares=Decimal("0.001"),
                watch_tier="watch",
            ),
        ],
    )
    portfolio = _serialize_portfolio(snap)
    assert portfolio["holdings"][1]["watch_only"] is False

    # Also verify _is_watch_only_row without watch_only key never infers from rounded market_value_base
    assert kc._is_watch_only_row({"watch_tier": "watch", "market_value_base": 0.0}) is False
    assert (
        kc._is_watch_only_row({"watch_tier": "watch", "shares": 0.0, "market_value_base": 0.0})
        is True
    )

    holding_news = {
        "MAIN": [
            {
                "ref": "H1",
                "impact": "structural",
                "title": "Joint venture formed",
                "url_hash": "u1",
                "published_at": NOW.isoformat(),
            }
        ]
    }
    headline_links: dict[str, list[dict[str, str | None]]] = {
        "H1": [
            {"identifier": "MAIN", "relation": None, "related_to": None},
            {"identifier": "TINY", "relation": None, "related_to": None},
        ]
    }
    items = [
        kc.KeyChangeItem(
            headlines=["H1"],
            text="MainCo and TinyWatch formed a joint venture.",
            watch=None,
            follows=None,
            resolved=False,
        )
    ]
    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={"watch": 0.05},
    )
    assert "MainCo (MAIN) 100.0%" in section
    assert "TinyWatch (TINY) 0.0%" in section
    assert "watching" not in section
    assert "Combined weight: 100.0%." in section


def test_round2_05_generate_report_coverage_flag_seventh_holding_material(
    db_session: Session,
) -> None:
    from app.services import key_changes as kc
    from app.services.macro_detector import MacroSignals
    from app.services.portfolio_calculator import Concentration, HoldingValue, PortfolioSnapshot
    from app.services.price_anomaly_detector import PriceAnomaly

    uid = uuid.uuid4()
    seed_user(db_session, uid, email="r2p5@example.com")
    report_day = date(2026, 12, 30)

    # 6 anomalous holdings (S1..S6) + 7th non-anomalous holding (S7)
    holdings = [
        HoldingValue(
            holding_id=uuid.uuid4(),
            name=f"Stock {i}",
            ticker=f"S{i}",
            fund_code=None,
            currency="USD",
            asset_type="stock",
            asset_class="STOCK",
            market="US",
            market_value=Decimal("10000"),
            market_value_base=Decimal("10000"),
            price_as_of=NOW,
            shares=Decimal("100"),
        )
        for i in range(1, 8)
    ]
    snap = PortfolioSnapshot(
        base_currency="USD",
        fx_rates_as_of={},
        total_base=Decimal("70000"),
        by_market={"US": Decimal("70000")},
        by_currency={"USD": Decimal("70000")},
        by_asset_type={"stock": Decimal("70000")},
        by_asset_class={"STOCK": Decimal("70000")},
        concentration=Concentration(
            top_holding_name="Stock 1",
            top_holding_ratio=Decimal("0.14"),
            top_holding_asset_class="STOCK",
            top3_ratio=Decimal("0.43"),
            top_asset_class_name="STOCK",
            top_asset_class_ratio=Decimal("1.0"),
            single_holding_watch=False,
            single_holding_high=False,
            top3_watch=False,
            asset_class_watch=True,
            asset_class_high=True,
        ),
        stale_tickers=[],
        stale_priced_tickers=[],
        holdings=holdings,
    )
    anomalies = [
        PriceAnomaly(
            name=f"Stock {i}",
            identifier=f"S{i}",
            asset_type="stock",
            current_price=Decimal("108.0"),
            prev_price=Decimal("100.0"),
            pct_change=Decimal("0.08"),
            threshold=Decimal("0.03"),
        )
        for i in range(1, 7)
    ]
    linked_news: dict[str, list[NewsItem]] = {
        f"S{i}": [
            NewsItem(
                f"hash_s{i}",
                f"Stock {i} routine update",
                "",
                "",
                NOW - timedelta(hours=2),
                None,
                assessment={"impact": "routine", "assessed_at": NOW.isoformat()},
            )
        ]
        for i in range(1, 7)
    }
    linked_news["S7"] = [
        NewsItem(
            "hash_s7",
            "Stock 7 reports quarterly earnings beat",
            "",
            "",
            NOW - timedelta(hours=2),
            None,
            assessment={"impact": "material", "assessed_at": NOW.isoformat()},
        )
    ]
    pass2_body = (
        "## §2 Macro Events\n\nQuiet macro session.\n\n"
        "## §3 Holdings Context\n\nAnomalous moves noted across holdings.\n\n"
        "## §4 Exposure & Price Data\n\nBalanced equity exposure.\n\n"
        + ("Additional context for completeness. " * 60)
        + '\n<!--KEY_CHANGES\n{"items": []}\nKEY_CHANGES-->'
    )

    with (
        patch("app.services.report_generator.compute_portfolio", return_value=snap),
        patch("app.services.report_generator.load_news_window", return_value=[]),
        patch(
            "app.services.report_generator.detect_macro_signals",
            return_value=MacroSignals(hits=[], has_any_hit=False, total_matched_articles=0),
        ),
        patch(
            "app.services.report_generator.detect_window_anomalies",
            return_value=(anomalies, 1),
        ),
        patch(
            "app.services.report_generator.load_instrument_news_by_identifier",
            return_value=linked_news,
        ),
        patch(
            "app.services.report_generator.load_related_news_by_identifier",
            return_value={},
        ),
        patch("app.services.report_generator._openrouter_client", return_value=MagicMock()),
        patch("app.services.report_generator._call_llm", return_value=pass2_body),
    ):
        report = rg.generate_report(db_session, user_id=uid, report_date=report_day)

    assert report.status == "success"
    assert report.report_inputs is not None
    assert report.report_inputs["has_material_headlines"] is True
    assert "S7" not in report.report_inputs["holding_news"]
    assert report.report_md is not None
    assert kc._QUIET_LINE not in report.report_md
    assert kc._INCOMPLETE_LINE not in report.report_md
