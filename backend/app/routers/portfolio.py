from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.core.rate_limit import (
    check_portfolio_overview_cooldown,
    rate_limit_snapshot_export,
    release_portfolio_overview_cooldown,
)
from app.models.user import User
from app.schemas.portfolio import (
    AllocationOut,
    AllocationPointOut,
    BenchmarkPointOut,
    BenchmarkSeriesOut,
    ConcentrationOut,
    HoldingValueOut,
    MonthlyPerformanceOut,
    MonthlyPerformancePointOut,
    PerformanceHeaderOut,
    PerformanceMetaOut,
    PerformancePointOut,
    PortfolioPerformanceResponse,
    PortfolioRiskResponse,
    PortfolioSeriesOut,
    PortfolioSummaryResponse,
    RiskBenchmarkSeriesOut,
    RiskBetaOut,
    RiskDeviationOut,
    RiskLabelOut,
    RiskVolSeriesOut,
    SendOverviewResponse,
    SnapshotExportOut,
)
from app.schemas.technical import TechnicalSeriesOut, TechnicalTableOut
from app.services import subscription, user_activity
from app.services.portfolio_calculator import compute_portfolio
from app.services.portfolio_export import (
    ExportFormat,
    portfolio_export_filename,
    render_portfolio_export_md,
    render_portfolio_export_xlsx,
)
from app.services.portfolio_performance import compute_portfolio_performance
from app.services.portfolio_risk import compute_portfolio_risk
from app.services.portfolio_snapshot_export import export_snapshot_range
from app.services.technical_position import technical_series, technical_table
from app.services.user_directory import recipient_email_with_purpose
from app.services.user_scope import report_currency_for
from app.tasks.notification_tasks import send_portfolio_overview_email_task

router = APIRouter()
logger = logging.getLogger(__name__)

# Mirrors app/schemas/holdings.py's VALID_CURRENCIES (15 entries) — kept as an
# explicit Literal, not built dynamically from the frozenset, so mypy --strict
# can still verify it; a drift test in test_portfolio_router.py pins the two
# together (issue #320: widened from a 3-value Literal that predated
# issue #204's FX-pair coverage of the full VALID_CURRENCIES set).
BaseCurrency = Literal[
    "USD",
    "CNY",
    "CNH",
    "HKD",
    "GBP",
    "EUR",
    "JPY",
    "SGD",
    "AUD",
    "CAD",
    "CHF",
    "KRW",
    "TWD",
    "MOP",
    "NZD",
]


MonthlyRangeKey = Literal["6M", "1Y", "3Y"]
RangeKey = Literal["1M", "6M", "YTD", "1Y", "5Y", "ALL"]
BenchmarkCode = Literal["sp500", "dow30", "nasdaq", "csi300"]


def _risk_vol_out(series: object) -> RiskVolSeriesOut:
    result = RiskVolSeriesOut.model_validate(series, from_attributes=True)
    precision = Decimal("0.0001")
    if result.current is not None:
        result.current = result.current.quantize(precision)
    for point in result.points:
        point.vol = point.vol.quantize(precision)
    return result


def _snapshot_export_access(
    principal: Principal = Depends(current_principal),
    session: Session = Depends(get_session),
) -> None:
    # Dependencies run before query validation so all gated-in requests count.
    user = session.get(User, principal.user_id)
    if user is None or not subscription.is_advanced(user):
        raise HTTPException(status_code=403, detail="subscription_required")
    rate_limit_snapshot_export(user_id=str(principal.user_id))


@router.get(
    "/snapshots",
    response_model=SnapshotExportOut,
    dependencies=[Depends(_snapshot_export_access)],
    summary="Export your complete daily holding snapshots (advanced subscriptions)",
)
def export_snapshots(
    start: Annotated[date, Query(description="Inclusive start ET calendar date (YYYY-MM-DD).")],
    end: Annotated[
        date,
        Query(
            description="Inclusive end ET calendar date; no future dates or ranges over 30 days."
        ),
    ],
    principal: Principal = Depends(current_principal),
    session: Session = Depends(get_session),
) -> SnapshotExportOut:
    return export_snapshot_range(session, principal.user_id, start, end)


@router.get("/risk", response_model=PortfolioRiskResponse)
def get_portfolio_risk(
    benchmarks: Annotated[list[BenchmarkCode] | None, Query()] = None,
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> PortfolioRiskResponse:
    currency = base_currency or report_currency_for(session, principal.user_id, "USD")
    result = compute_portfolio_risk(
        session, principal.user_id, list(dict.fromkeys(benchmarks or [])), currency
    )
    return PortfolioRiskResponse(
        base_currency=result.base_currency,
        portfolio_vol=_risk_vol_out(result.portfolio_vol),
        benchmark_vols=[
            RiskBenchmarkSeriesOut(**_risk_vol_out(series).model_dump(), code=code)
            for code, series in result.benchmark_vols
        ],
        beta=RiskBetaOut(
            status=result.beta.status,
            value=result.beta.value.quantize(Decimal("0.0001"))
            if result.beta.value is not None
            else None,
            sample_count=result.beta.sample_count,
        ),
        risk=RiskLabelOut.model_validate(result.risk, from_attributes=True),
        deviation=RiskDeviationOut.model_validate(result.deviation, from_attributes=True),
        manual_valuation_share=result.manual_valuation_share,
    )


def _export_locale(session: Session, user_id: UUID) -> str:
    """Same fallback as holdings.py's `_report_locale` (issue #319 pattern):
    `users.locale` when set to a recognized report language, else English.
    Deliberately re-derived here rather than imported — each export module
    keeps its own tiny locale helper (holdings_export.py /
    email_verification.py follow the same per-module convention)."""
    from app.models.user import User

    user = session.get(User, user_id)
    if user is None or user.locale not in ("en", "zh", "zh-Hant"):
        return "en"
    return user.locale


@router.get("/summary", response_model=PortfolioSummaryResponse)
def get_portfolio_summary(
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> PortfolioSummaryResponse:
    """`base_currency` omitted (issue #350 item 1): defaults to the caller's
    own persisted users.base_currency preference rather than a hardcoded
    "USD" — this is what seeds the frontend CurrencySwitcher's initial
    value on first page load (page.tsx calls this with no query param).
    An explicit ?base_currency= still overrides it for every subsequent
    in-page switch, unaffected by this change."""
    effective_currency = base_currency or report_currency_for(session, principal.user_id, "USD")
    snap = compute_portfolio(session, user_id=principal.user_id, base_currency=effective_currency)

    holdings_out = [
        HoldingValueOut(
            holding_id=hv.holding_id,
            name=hv.name,
            ticker=hv.ticker,
            fund_code=hv.fund_code,
            currency=hv.currency,
            asset_type=hv.asset_type,
            asset_class=hv.asset_class,
            market=hv.market,
            market_value=hv.market_value,
            market_value_base=hv.market_value_base,
            price_as_of=hv.price_as_of,
            pricing_mode=hv.pricing_mode,
            capture_supported=hv.capture_supported,
            broker=hv.broker,
            account=hv.account,
            portfolio=hv.portfolio,
            watch_tier=hv.watch_tier,
            avg_cost=hv.avg_cost,
            shares=hv.shares,
            notes=hv.notes,
            cost_basis_base=hv.cost_basis_base,
            unrealized_pnl_base=hv.unrealized_pnl_base,
            unrealized_pnl_pct=hv.unrealized_pnl_pct,
        )
        for hv in snap.holdings
    ]

    return PortfolioSummaryResponse(
        base_currency=snap.base_currency,
        fx_rates_as_of=snap.fx_rates_as_of,
        stale_fx_pairs=snap.stale_fx_pairs,
        total_base=snap.total_base,
        by_market=snap.by_market,
        by_currency=snap.by_currency,
        by_asset_type=snap.by_asset_type,
        by_asset_class=snap.by_asset_class,
        by_group=snap.by_group,
        by_broker=snap.by_broker,
        by_account=snap.by_account,
        total_cost_basis_base=snap.total_cost_basis_base,
        total_unrealized_pnl_base=snap.total_unrealized_pnl_base,
        total_unrealized_pnl_pct=snap.total_unrealized_pnl_pct,
        price_as_of_date=snap.price_as_of_date,
        concentration=ConcentrationOut.model_validate(snap.concentration),
        stale_tickers=snap.stale_tickers,
        holdings=holdings_out,
    )


@router.post("/send-overview", response_model=SendOverviewResponse)
def send_portfolio_overview(
    base_currency: Annotated[BaseCurrency, Query()] = "USD",
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SendOverviewResponse:
    """Explicit, user-clicked "Send holdings overview" (issue #202) — NOT a
    formal report: no `reports` row, no LLM call. `base_currency` mirrors
    whatever the /portfolio page has selected when the button is clicked, so
    the emailed total matches what's on screen. Returns 409 `no_email_recipient`
    before claiming the cooldown when the user has no active content recipient
    (#979).

    The 15-minute cooldown is claimed synchronously here (so the response is
    immediate either way) before the actual send is dispatched fire-and-
    forget — a broker blip after the claim must not turn a successful click
    into a 500, so `.delay()` failures are logged, not raised, same pattern
    as `_enqueue_confirm_capture` in routers/holdings.py. If the enqueue
    itself fails, the claim is released (review 5100733033 leftover): the
    send never happened, so the user must not be locked out of retrying for
    the full 15 minutes over a message that was never even queued.
    """
    if recipient_email_with_purpose(session, principal.user_id) is None:
        raise HTTPException(status_code=409, detail="no_email_recipient")
    user_id = str(principal.user_id)
    remaining = check_portfolio_overview_cooldown(user_id)
    if remaining is not None:
        return SendOverviewResponse(sent=False, retry_after_seconds=remaining)
    try:
        send_portfolio_overview_email_task.delay(user_id, base_currency)
    except Exception:
        logger.exception("send_portfolio_overview: user_id=%s failed to enqueue send", user_id)
        release_portfolio_overview_cooldown(user_id)
        return SendOverviewResponse(sent=False, retry_after_seconds=None)
    return SendOverviewResponse(sent=True)


@router.get("/export")
def export_portfolio(
    request: Request,
    format: Annotated[ExportFormat, Query()],
    base_currency: Annotated[BaseCurrency, Query()] = "USD",
    locale: str | None = Query(None),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    """Computed, priced snapshot export (issue #331) — distinct from
    GET /holdings/export (issue #92/#310), which exports declared, unpriced
    fields for re-import. Reuses `compute_portfolio()`, the same computation
    GET /portfolio/summary already runs; no `by_*` aggregate is ever
    serialized here, only the per-holding rows.

    `locale`, when given, takes precedence over `users.locale` — same
    precedence as GET /holdings/export (issue #319 item 9).
    """
    snap = compute_portfolio(session, user_id=principal.user_id, base_currency=base_currency)
    effective_locale = locale if locale is not None else _export_locale(session, principal.user_id)
    filename = portfolio_export_filename(format)
    if format == "xlsx":
        response = Response(
            content=render_portfolio_export_xlsx(snap, effective_locale),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    else:
        response = Response(
            content=render_portfolio_export_md(snap, effective_locale),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    user_activity.record(
        session, principal.user_id, "download", {"kind": "portfolio", "format": format}, request
    )
    try:
        session.commit()
    except Exception:
        logger.error("Account activity commit failed")
        session.rollback()
    return response


@router.get("/performance", response_model=PortfolioPerformanceResponse)
def get_portfolio_performance(
    range: Annotated[RangeKey, Query()] = "1Y",
    benchmarks: Annotated[list[BenchmarkCode] | None, Query()] = None,
    markets: Annotated[list[str] | None, Query()] = None,
    groups: Annotated[list[str] | None, Query()] = None,
    brokers: Annotated[list[str] | None, Query()] = None,
    accounts: Annotated[list[str] | None, Query()] = None,
    twr: Annotated[bool, Query()] = True,
    base_currency: Annotated[BaseCurrency | None, Query()] = None,
    monthly_benchmark: Annotated[BenchmarkCode, Query()] = "sp500",
    monthly_range: Annotated[MonthlyRangeKey, Query()] = "1Y",
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> PortfolioPerformanceResponse:
    """Issue #360 / #366 / #377 / #433 — portfolio series plus selected
    indexes, asset-class allocation history, and monthly performance.

    Portfolio points come from stored snapshots. Index points are valued
    at request time from `benchmark_prices` and historical FX with a
    10-calendar-day as-of bound (issue #377); the handler itself does not
    fetch market data or write rows. Filters are AND'd across dimensions
    (D8, issue #371): `groups`/`accounts` use current live labels via soft
    `holding_id` (cleared holdings fall back to that id's last snapshot
    tag); `markets`/`brokers` stay each day's snapshot denorm.

    `monthly_benchmark` (issue #433) is independent of the `benchmarks`
    multi-select: it drives only `monthly_performance`, always compares
    exactly one index, and defaults to `sp500`. Monthly portfolio returns
    use their own `monthly_range` window and full calendar months, independent
    of `range`, and are always approximate EOD TWR regardless of `twr`.
    """
    result = compute_portfolio_performance(
        session,
        principal.user_id,
        range_key=range,
        benchmark_codes=list(benchmarks) if benchmarks else [],
        markets=markets,
        groups=groups,
        brokers=brokers,
        accounts=accounts,
        twr=twr,
        base_currency=base_currency,
        monthly_benchmark=monthly_benchmark,
        monthly_range=monthly_range,
    )

    return PortfolioPerformanceResponse(
        portfolio=PortfolioSeriesOut(
            empty=result.portfolio.empty,
            start_date=result.portfolio.start_date,
            end_date=result.portfolio.end_date,
            tracking_start=result.portfolio.tracking_start,
            points=[
                PerformancePointOut(
                    date=p.point_date,
                    value_base=p.value_base,
                    return_pct_cumulative=p.return_pct_cumulative,
                    is_approximate=p.is_approximate,
                )
                for p in result.portfolio.points
            ],
            quality_flags=result.portfolio.quality_flags,
        ),
        benchmarks=[
            BenchmarkSeriesOut(
                index_code=b.index_code,
                name=b.name,
                start_date=b.start_date,
                points=[
                    BenchmarkPointOut(
                        date=p.point_date,
                        return_pct_cumulative=p.return_pct_cumulative,
                        price_as_of=p.price_as_of,
                        fx_as_of=p.fx_as_of,
                        carried=p.carried,
                        unavailable_reason=p.unavailable_reason,
                    )
                    for p in b.points
                ],
                comparable=b.comparable,
                displayable=b.displayable,
                normalization=b.normalization,
                anchor_date=b.anchor_date,
                display_start_date=b.display_start_date,
                display_end_date=b.display_end_date,
                comparison_start=b.comparison_start,
                comparison_end=b.comparison_end,
                comparison_status=b.comparison_status,
                comparison_return_pct=b.comparison_return_pct,
            )
            for b in result.benchmarks
        ],
        header=PerformanceHeaderOut(
            value_base=result.header.value_base,
            value_change_base=result.header.value_change_base,
            value_change_pct=result.header.value_change_pct,
            label=result.header.label,
        ),
        allocation=AllocationOut(
            asset_classes=result.allocation.asset_classes,
            points=[
                AllocationPointOut(
                    date=p.point_date,
                    weights=p.weights,
                    is_incomplete=p.is_incomplete,
                    excluded_holding_count=p.excluded_holding_count,
                )
                for p in result.allocation.points
            ],
        ),
        monthly_performance=MonthlyPerformanceOut(
            method=result.monthly_performance.method,
            benchmark_code=result.monthly_performance.benchmark_code,
            points=[
                MonthlyPerformancePointOut(
                    month=p.month,
                    start_date=p.start_date,
                    end_date=p.end_date,
                    portfolio_return_pct=p.portfolio_return_pct,
                    benchmark_return_pct=p.benchmark_return_pct,
                    partial_reason=p.partial_reason,
                    is_approximate=p.is_approximate,
                    benchmark_unavailable_reason=p.benchmark_unavailable_reason,
                )
                for p in result.monthly_performance.points
            ],
        ),
        meta=PerformanceMetaOut(**result.meta),
    )


@router.get("/technical", response_model=TechnicalTableOut)
def get_technical_table(
    date: Annotated[date | None, Query()] = None,
    principal: Principal = Depends(current_principal),
    session: Session = Depends(get_session),
) -> TechnicalTableOut:
    """Read dated technical metrics. Normal limits apply; no access notice is sent."""
    return technical_table(session, principal.user_id, date)


@router.get("/technical/series", response_model=TechnicalSeriesOut)
def get_technical_series(
    ticker: str,
    start: Annotated[date | None, Query()] = None,
    end: Annotated[date | None, Query()] = None,
    principal: Principal = Depends(current_principal),
    session: Session = Depends(get_session),
) -> TechnicalSeriesOut:
    """Read at most 92 inclusive ET calendar days. Normal limits apply; no access notice is sent."""
    return technical_series(session, principal.user_id, ticker, start, end)
