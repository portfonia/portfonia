"""Acceptance and regression tests for issue #970 (PR 1: Key Changes & 4x/day intel slots)."""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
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

    a_filing = CollectedItem(
        title="贵州茅台关于重大产能扩建的公告",
        published_at=NOW - timedelta(hours=1),
        url="https://eastmoney.example/ann/1",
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
            if "贵州茅台" in item.title:
                label_map[i] = "promo"
                label_map.assessments[i] = {"impact": "material"}
            else:
                label_map[i] = "keep"
                label_map.assessments[i] = {"impact": "material"}
        return label_map, 0.001, None

    with (
        patch.object(cap, "sources_for") as mock_sources,
        patch.object(cap, "classify_headlines", side_effect=fake_classify),
    ):
        mock_sources.return_value = [("eastmoney", lambda: [a_filing])]
        cap.collect_instrument_news(db_session, ashare_entry, NOW, cfg)

        mock_sources.return_value = [("sec", lambda: [us_8k])]
        us_result = cap.collect_instrument_news(db_session, us_entry, NOW, cfg)

    # A-share filing stored with null label despite promo, with assessment
    a_news = db_session.scalar(
        select(News).where(News.kind == "filing", News.record["title"].astext == a_filing.title)
    )
    assert a_news is not None
    assert a_news.intel_label is None
    a_link = db_session.scalar(
        select(NewsInstrument).where(
            NewsInstrument.news_id == a_news.id, NewsInstrument.identifier == "600519.SS"
        )
    )
    assert a_link is not None
    assert a_link.assessment is not None
    assert a_link.assessment["impact"] == "material"
    assert "assessed_at" in a_link.assessment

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

    # Run midday and evening with mocked collection/deepening, verify deepening runs and 2nd trigger is already_run
    for slot, hour in [("midday", 13), ("evening", 21)]:
        slot_now = datetime(2026, 12, 30, hour, 0, tzinfo=ET)
        deepen_finished: list[str] = []

        class FakeDeepen:
            def __init__(self, *args: object, **kwargs: object) -> None:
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
            patch.object(task, "collect_slot_news", return_value=fake_coll),
            patch.object(task, "DeepenRun", FakeDeepen),
            patch.object(task, "build_batch_report", return_value=("subj", "body", "INFO")),
            patch.object(task, "send_ops_alert", return_value=True),
        ):
            res1 = task.intel_slot_task(slot)
            res2 = task.intel_slot_task(slot)

        assert res1 == {"status": "ok"}
        assert res2 == {"status": "already_run"}
        assert deepen_finished == [slot]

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

    # Report 1 opens a question -> offered as T1 in Report 2
    r1_end = NOW - timedelta(days=2)
    r1 = Report(
        user_id=uid,
        report_date=date(2026, 12, 28),
        report_type="incremental",
        session_node="daily_close",
        status="success",
        period_start=r1_end - timedelta(days=1),
        period_end=r1_end,
        report_inputs={
            "open_questions_out": [
                {
                    "identifiers": ["NVDA"],
                    "question": "Will export rules take effect?",
                    "fact": "Draft export rules published.",
                    "opened_at": r1_end.isoformat(),
                    "updated_at": r1_end.isoformat(),
                },
                {
                    "identifiers": ["NVDA"],
                    "question": "Stale 31-day question",
                    "fact": "Old fact.",
                    "opened_at": (NOW - timedelta(days=35)).isoformat(),
                    "updated_at": (NOW - timedelta(days=31)).isoformat(),
                },
            ]
        },
    )
    db_session.add(r1)
    db_session.flush()

    oq_in = kc.load_open_questions_in(db_session, uid, NOW, None, {"NVDA"})
    assert len(oq_in) == 1
    assert oq_in[0]["question"] == "Will export rules take effect?"
    prompt_block = kc.render_open_questions_block(oq_in)
    assert "T1" in prompt_block
    assert "Will export rules take effect?" in prompt_block

    # Resolving item shows outcome once and removes it from open_questions_out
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
    raw_body = (
        "Body\n<!--KEY_CHANGES\n"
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
    _, items = kc.extract_key_changes_sidecar(raw_body, holding_news, oq_in)
    section = kc.render_key_changes_section(
        items=items,
        holding_news=holding_news,
        headline_links=headline_links,
        portfolio={
            "total_base": 100.0,
            "holdings": [
                {
                    "name": "Nvidia",
                    "ticker": "NVDA",
                    "asset_type": "stock",
                    "market_value_base": 100.0,
                }
            ],
        },
        open_questions_in=oq_in,
        coverage_complete=True,
        tier_weights={},
    )
    assert (
        "**1.** Resolved. Earlier question: Will export rules take effect? The final export rules took effect."
        in section
    )
    oq_out = kc.update_open_questions(oq_in, items, headline_links, NOW.isoformat())
    assert oq_out == []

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
    assert (
        "No material change was found in the articles and announcements reviewed for your stocks."
        in quiet_section
    )

    # 49-hour gap -> incomplete
    gap_end = start + timedelta(hours=100)  # 48h -> 100h is 52h > 48h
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
    assert (
        "News collection was incomplete this period, so the absence of news here is not a conclusion."
        in incomplete_section
    )

    # Material headline + malformed record -> neither statement, empty section omitted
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
    visible, items = kc.extract_key_changes_sidecar(
        "Body\n<!--KEY_CHANGES\n{bad json\nKEY_CHANGES-->", mat_news, []
    )
    assert visible == "Body"
    assert items == []
    empty_section = kc.render_key_changes_section(
        items=items,
        holding_news=mat_news,
        headline_links={},
        portfolio=portfolio,
        open_questions_in=[],
        coverage_complete=True,
        tier_weights={},
    )
    assert empty_section == ""


# ---------------------------------------------------------------------------
# Acceptance 9: Forbidden phrase in Key Changes sets needs_review
# ---------------------------------------------------------------------------


def test_acceptance_09_forbidden_phrase_in_key_changes_triggers_needs_review() -> None:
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
    key_changes_md = (
        "## §0 Key Changes\n\n"
        "**1.** You should buy Microsoft immediately after earnings.\n\n"
        "Named: Microsoft (MSFT) 100.0%"
    )
    clean_body = "## §2 Macro Events\n\nQuiet.\n\n## §3 Holdings Context\n\nQuiet.\n\n## §4 Exposure & Price Data\n\nQuiet."
    full_md, violations, _ = rg._render_full_md(
        "2026-12-30",
        portfolio,
        [],
        clean_body,
        "en",
        (NOW - timedelta(days=1)).isoformat(),
        NOW.isoformat(),
        1,
        key_changes_section=key_changes_md,
    )
    assert "## §0 Key Changes" in full_md
    assert len(violations) > 0
