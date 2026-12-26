"""Acceptance tests for issue #953 PR B: briefing section filtering and JSON output."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezones import ET
from app.models.report import Report
from app.services.portfolio_calculator import Concentration, HoldingValue, PortfolioSnapshot
from app.services.price_anomaly_detector import ConstituentMove, PriceAnomaly
from app.services.report_sections import _build_footer
from app.services.report_serializers import _serialize_anomalies, _serialize_portfolio
from app.tests.conftest import TEST_USER_ID, seed_user
from app.tests.test_agent_api import bearer, create

REPORTS = "/agent/v1/reports"
NOW = datetime(2026, 12, 24, 17, 10, tzinfo=ET)
DAY = NOW.date()
ACCEPTED_KEYS = {"portfolio", "macro", "calendar", "holdings", "exposure"}


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.api_tokens.now_et", lambda: NOW)
    monkeypatch.setattr("app.core.timezones.today_et", lambda: DAY)


@pytest.fixture
def token(app_client: TestClient, db_session: Session) -> dict[str, object]:
    user = seed_user(db_session, TEST_USER_ID)
    user.subscription_status = "inactive"
    user.subscription_type = None
    db_session.flush()
    return create(app_client)


def _sample_portfolio() -> dict[str, object]:
    valued = HoldingValue(
        holding_id=uuid.uuid4(),
        name="Example Co",
        ticker="EXMP",
        fund_code=None,
        currency="USD",
        asset_type="stock",
        asset_class="STOCK",
        market="US",
        broker="IBKR",
        market_value=Decimal("10000"),
        market_value_base=Decimal("10000"),
        price_as_of=NOW,
        watch_tier="focus",
    )
    unvalued = HoldingValue(
        holding_id=uuid.uuid4(),
        name="Unvalued Fund",
        ticker=None,
        fund_code="000001",
        currency="CNY",
        asset_type="fund",
        asset_class="FUND",
        market="A-Share",
        broker="CMB",
        market_value=None,
        market_value_base=None,
        price_as_of=None,
        watch_tier=None,
    )
    snap = PortfolioSnapshot(
        base_currency="USD",
        fx_rates_as_of={"CNY": DAY},
        holdings=[valued, unvalued],
        total_base=Decimal("10000"),
        by_currency={"USD": Decimal("10000")},
        by_asset_type={"stock": Decimal("10000")},
        by_market={"US": Decimal("10000")},
        by_asset_class={"STOCK": Decimal("10000")},
        concentration=Concentration(
            top_holding_name="Example Co",
            top_holding_ratio=Decimal("1.0"),
            top_holding_asset_class="STOCK",
            top3_ratio=Decimal("1.0"),
            top_asset_class_name="STOCK",
            top_asset_class_ratio=Decimal("1.0"),
            single_holding_watch=True,
            single_holding_high=True,
            top3_watch=True,
            asset_class_watch=True,
            asset_class_high=True,
        ),
        stale_tickers=["OLD"],
    )
    return _serialize_portfolio(snap)


def _sample_anomalies() -> list[dict[str, object]]:
    return _serialize_anomalies(
        [
            PriceAnomaly(
                name="Example Co",
                identifier="EXMP",
                asset_type="STOCK",
                current_price=Decimal("110"),
                prev_price=Decimal("100"),
                pct_change=Decimal("0.10"),
                threshold=Decimal("0.05"),
                trigger="single_day",
                market="US",
                baseline_date=DAY - timedelta(days=1),
                latest_date=DAY,
                window_net_pct=Decimal("0.10"),
                d3_pct=Decimal("0.08"),
                d5_pct=Decimal("0.12"),
                max_day_pct=Decimal("0.10"),
                max_day_date=DAY,
                prev_close=Decimal("100"),
                day_open=Decimal("101"),
                day_high=Decimal("111"),
                day_low=Decimal("100"),
                day_close=Decimal("110"),
                after_hours=Decimal("110.5"),
                theme="tech",
                theme_label_zh="科技",
                theme_label_en="Tech",
                constituents=[
                    ConstituentMove(
                        name="Example Co",
                        identifier="EXMP",
                        pct_change=Decimal("0.10"),
                        current_value=Decimal("10000"),
                    )
                ],
            )
        ]
    )


def _sample_inputs() -> dict[str, object]:
    return {
        "portfolio_summary": _sample_portfolio(),
        "price_anomalies": _sample_anomalies(),
        "forward_events": [
            {
                "event_type": "macro",
                "name": "Example FOMC release",
                "ticker": None,
                "scheduled_date": (DAY + timedelta(days=4)).isoformat(),
            },
            {
                "event_type": "earnings",
                "name": "Unheld Co earnings",
                "ticker": "NOPE",
                "scheduled_date": (DAY + timedelta(days=5)).isoformat(),
            },
        ],
        "leverage_links": {},
        "pass2_prompt": "internal prompt must never leak",
    }


def _build_md(portfolio: dict[str, object], *, include_calendar: bool = True) -> str:
    parts = [
        "# Portfonia Holdings Briefing\n\nDate: 2026-12-24",
        "## §1 Portfolio Snapshot\n\nTotal USD 10,000.",
        "## §2 Macro Events\n\nMacro narrative.",
    ]
    if include_calendar:
        parts.append("## §2.5 Forward Calendar\n\nCalendar table.")
    parts += [
        "## §3 Holdings Context\n\nHoldings narrative.",
        "## §4 Risk & Exposure\n\nExposure details.",
    ]
    return "\n\n".join(parts) + "\n" + _build_footer(portfolio, "en")


def _seed_report(
    session: Session,
    *,
    report_md: str | None,
    report_inputs: dict[str, object] | None,
) -> Report:
    row = Report(
        user_id=TEST_USER_ID,
        report_date=DAY,
        report_type="incremental",
        session_node="daily_close",
        status="success",
        report_md=report_md,
        period_start=NOW - timedelta(days=1),
        period_end=NOW,
        generated_at=NOW,
        created_at=NOW,
        report_inputs=report_inputs,
    )
    session.add(row)
    session.commit()
    return row


def _params(**extra: str) -> dict[str, str]:
    return {"start": DAY.isoformat(), "end": DAY.isoformat(), **extra}


def test_953_8_without_params_returns_existing_keys_and_stored_text(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    inputs = _sample_inputs()
    md = _build_md(inputs["portfolio_summary"])  # type: ignore[arg-type]
    _seed_report(db_session, report_md=md, report_inputs=inputs)

    resp = app_client.get(REPORTS, params=_params(), headers=bearer(token))
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert set(item) == {
        "id",
        "report_date",
        "type",
        "status",
        "period_start",
        "period_end",
        "generated_at",
        "report_md",
    }
    assert item["report_md"] == md


def test_953_9_sections_filter_preserves_briefing_order_preamble_and_footer(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    inputs = _sample_inputs()
    preamble = "# Portfonia Holdings Briefing\n\nDate: 2026-12-24\n\n"
    s1 = "## §1 Portfolio Snapshot\n\nTotal USD 10,000.\n\n"
    s2 = "## §2 Macro Events\n\nMacro narrative.\n\n"
    s25 = "## §2.5 Forward Calendar\n\nCalendar table.\n\n"
    s3 = "## §3 Holdings Context\n\nHoldings narrative.\n\n"
    s4 = "## §4 Risk & Exposure\n\nExposure details.\n"
    footer = _build_footer(inputs["portfolio_summary"], "en")  # type: ignore[arg-type]
    md = preamble + s1 + s2 + s25 + s3 + s4 + footer
    _seed_report(db_session, report_md=md, report_inputs=inputs)

    resp = app_client.get(
        REPORTS, params=_params(sections="holdings,macro,macro"), headers=bearer(token)
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["report_md"] == preamble + s2 + s3 + footer.lstrip("\n")

    all_resp = app_client.get(
        REPORTS,
        params=_params(sections="portfolio,macro,calendar,holdings,exposure"),
        headers=bearer(token),
    )
    assert all_resp.status_code == 200, all_resp.text
    assert all_resp.json()["items"][0]["report_md"] == md


def test_953_10_h3_headings_and_2_5_do_not_collide_with_2(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    inputs = _sample_inputs()
    footer = _build_footer(inputs["portfolio_summary"], "en")  # type: ignore[arg-type]
    md = (
        "# Briefing\n\n"
        "### §2 Macro\n\nMacro body.\n\n"
        "### §2.5 Calendar\n\nCalendar body.\n\n"
        "### §4 Exposure\n\nExposure body.\n"
        f"{footer}"
    )
    _seed_report(db_session, report_md=md, report_inputs=inputs)

    resp = app_client.get(
        REPORTS, params=_params(sections="macro,exposure", format="json"), headers=bearer(token)
    )
    assert resp.status_code == 200, resp.text
    sections = resp.json()["items"][0]["sections"]
    assert [s["key"] for s in sections] == ["macro", "exposure"]
    assert sections[0]["title"] == "Macro"
    assert sections[0]["markdown"] == "Macro body."
    assert sections[1]["title"] == "Exposure"
    assert sections[1]["markdown"] == "Exposure body."


def test_953_11_json_shape_data_fields_null_weight_and_no_unlisted_keys(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    inputs = _sample_inputs()
    md = _build_md(inputs["portfolio_summary"])  # type: ignore[arg-type]
    _seed_report(db_session, report_md=md, report_inputs=inputs)

    resp = app_client.get(REPORTS, params=_params(format="json"), headers=bearer(token))
    assert resp.status_code == 200, resp.text
    item = resp.json()["items"][0]
    assert set(item) == {
        "id",
        "report_date",
        "type",
        "status",
        "period_start",
        "period_end",
        "generated_at",
        "preamble",
        "sections",
        "disclaimer",
    }
    assert "report_md" not in item
    assert item["preamble"].startswith("# Portfonia Holdings Briefing")
    assert "Disclaimer" in item["disclaimer"]

    assert [s["key"] for s in item["sections"]] == [
        "portfolio",
        "macro",
        "calendar",
        "holdings",
        "exposure",
    ]
    assert set(item["sections"][0]) == {"key", "title", "markdown", "data"}
    by_key = {s["key"]: s for s in item["sections"]}
    assert by_key["macro"]["data"] is None
    assert by_key["holdings"]["data"] is None

    portfolio = by_key["portfolio"]["data"]
    assert set(portfolio) == {
        "base_currency",
        "total_value",
        "fx_rates_as_of",
        "by_market",
        "by_currency",
        "by_asset_class",
        "holdings",
    }
    assert portfolio["total_value"] == 10000.0
    assert len(portfolio["holdings"]) == 2
    valued_row, unvalued_row = portfolio["holdings"]
    assert set(valued_row) == {
        "name",
        "ticker",
        "fund_code",
        "market",
        "broker",
        "asset_type",
        "asset_class",
        "currency",
        "value",
        "value_base",
        "weight",
        "price_as_of",
        "watch_tier",
    }
    assert valued_row["weight"] == pytest.approx(1.0)
    assert unvalued_row["weight"] is None

    cal = by_key["calendar"]["data"]
    assert set(cal) == {"events"}
    assert len(cal["events"]) == 1  # unheld earnings filtered out by _reader_events
    ev = cal["events"][0]
    assert set(ev) == {"date", "type", "name", "ticker", "exposed_holdings"}
    assert ev["type"] == "macro"
    assert ev["ticker"] is None
    assert ev["exposed_holdings"] == ["Example Co"]

    exp = by_key["exposure"]["data"]
    assert set(exp) == {"base_currency", "concentration", "by_currency", "price_moves"}
    assert set(exp["concentration"]) == {
        "top_holding_name",
        "top_holding_ratio",
        "top_holding_asset_class",
        "top3_ratio",
        "top_asset_class_name",
        "top_asset_class_ratio",
        "single_holding_watch",
        "single_holding_high",
        "top3_watch",
        "asset_class_watch",
        "asset_class_high",
    }
    assert len(exp["price_moves"]) == 1
    pm = exp["price_moves"][0]
    assert set(pm) == {
        "name",
        "identifier",
        "market",
        "theme",
        "window_net_pct",
        "d3_pct",
        "d5_pct",
        "max_day_pct",
        "max_day_date",
        "prev_close",
        "day_open",
        "day_high",
        "day_low",
        "day_close",
        "after_hours",
        "trigger",
        "constituents",
    }
    assert set(pm["constituents"][0]) == {"name", "identifier", "pct_change"}


@pytest.mark.parametrize("bad_sections", ["", " ", "macro,", "macro,bogus", "unknown"])
def test_953_12_blank_or_unknown_section_returns_422(
    bad_sections: str, app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    resp = app_client.get(REPORTS, params=_params(sections=bad_sections), headers=bearer(token))
    assert resp.status_code == 422, resp.text
    detail = str(resp.json()["detail"])
    for key in ACCEPTED_KEYS:
        assert key in detail


def test_953_13_missing_calendar_section_omitted_in_both_formats(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    inputs = _sample_inputs()
    inputs["forward_events"] = []
    md = _build_md(inputs["portfolio_summary"], include_calendar=False)  # type: ignore[arg-type]
    _seed_report(db_session, report_md=md, report_inputs=inputs)

    md_resp = app_client.get(
        REPORTS, params=_params(sections="macro,calendar"), headers=bearer(token)
    )
    assert md_resp.status_code == 200, md_resp.text
    out_md = md_resp.json()["items"][0]["report_md"]
    assert "## §2 Macro Events" in out_md
    assert "§2.5" not in out_md

    json_resp = app_client.get(
        REPORTS, params=_params(sections="macro,calendar", format="json"), headers=bearer(token)
    )
    assert json_resp.status_code == 200, json_resp.text
    keys = [s["key"] for s in json_resp.json()["items"][0]["sections"]]
    assert keys == ["macro"]


def test_953_openapi_describes_portfolio_holding_row_fields(app_client: TestClient) -> None:
    resp = app_client.get("/agent/openapi.json")
    assert resp.status_code == 200, resp.text
    schemas = resp.json()["components"]["schemas"]
    holding_props = set(schemas["AgentReportPortfolioHoldingOut"]["properties"])
    assert holding_props == {
        "name",
        "ticker",
        "fund_code",
        "market",
        "broker",
        "asset_type",
        "asset_class",
        "currency",
        "value",
        "value_base",
        "weight",
        "price_as_of",
        "watch_tier",
    }


def test_953_empty_report_inputs_returns_200_json(
    app_client: TestClient, db_session: Session, token: dict[str, object]
) -> None:
    md = _build_md({})
    _seed_report(db_session, report_md=md, report_inputs={})

    resp = app_client.get(REPORTS, params=_params(format="json"), headers=bearer(token))
    assert resp.status_code == 200, resp.text
    by_key = {s["key"]: s["data"] for s in resp.json()["items"][0]["sections"]}
    assert by_key["portfolio"]["holdings"] == []
    assert by_key["calendar"]["events"] == []
    assert by_key["exposure"]["price_moves"] == []
    assert by_key["exposure"]["concentration"] is None
    assert by_key["macro"] is None
    assert by_key["holdings"] is None
