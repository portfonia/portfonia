"""Read-only daily-return correlation groups for today's holdings (issue #863)."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezones import today_et
from app.models.benchmark_price import BenchmarkPrice
from app.models.jade_price import JadePricePoint, JadePriceSeries
from app.schemas.jade import CorrelationGroup, CorrelationMember, JadeCorrelationOut
from app.services.jade_replay import own_key, price_on, ratio
from app.services.jade_replay_config import (
    CARRY_DAYS,
    CORRELATION_RETURNS,
    CORRELATION_THRESHOLD,
)
from app.services.portfolio_calculator import HoldingValue, compute_portfolio
from app.services.user_scope import report_currency_for


@dataclass
class _Instrument:
    key: str
    symbol: str
    name: str
    value: Decimal
    book_index: int


def _is_instrument(h: HoldingValue) -> bool:
    return (
        h.pricing_mode == "auto"
        and bool(h.ticker or h.fund_code)
        and h.asset_type not in ("cash", "wmf")
        and h.asset_class != "CASH_EQUIV"
    )


def cluster_correlations(
    corr: NDArray[np.float64], threshold: float = CORRELATION_THRESHOLD
) -> list[list[int]]:
    """Complete-linkage grouping: join pairs whose lowest inter-group correlation > threshold."""
    n = int(corr.shape[0])
    groups: list[list[int]] = [[i] for i in range(n)]
    while len(groups) > 1:
        best_pair: tuple[int, int] | None = None
        best_min = threshold
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                lowest = min(float(corr[i, j]) for i in groups[a] for j in groups[b])
                if lowest > best_min:
                    best_min = lowest
                    best_pair = (a, b)
        if best_pair is None:
            break
        a, b = best_pair
        groups[a] = groups[a] + groups[b]
        del groups[b]
    return [g for g in groups if len(g) >= 2]


def compute_correlation(session: Session, user_id: UUID) -> JadeCorrelationOut:
    today = today_et()
    days = list(
        reversed(
            list(
                session.scalars(
                    select(BenchmarkPrice.price_date)
                    .where(
                        BenchmarkPrice.index_code == "sp500",
                        BenchmarkPrice.price_date <= today,
                    )
                    .order_by(BenchmarkPrice.price_date.desc())
                    .limit(CORRELATION_RETURNS + 1)
                )
            )
        )
    )
    window_start = days[0] if days else today
    window_end = days[-1] if days else today
    threshold_str = f"{CORRELATION_THRESHOLD:.2f}"

    base_currency = report_currency_for(session, user_id, "USD")
    holdings = compute_portfolio(session, user_id, base_currency).holdings
    positive = [h for h in holdings if h.market_value_base is not None and h.market_value_base > 0]
    if not positive:
        return JadeCorrelationOut(
            status="no_holdings",
            window_start=window_start,
            window_end=window_end,
            return_count=CORRELATION_RETURNS,
            threshold=threshold_str,
            included_count=0,
            groups=[],
            not_included=[],
        )

    total = sum(
        (h.market_value_base for h in positive if h.market_value_base is not None), Decimal(0)
    )
    instruments_by_key: dict[str, _Instrument] = {}
    for idx, h in enumerate(positive):
        if not _is_instrument(h):
            continue
        assert h.market_value_base is not None
        key = own_key(h)
        if key in instruments_by_key:
            instruments_by_key[key].value += h.market_value_base
        else:
            instruments_by_key[key] = _Instrument(
                key=key,
                symbol=key.split(":", 1)[1],
                name=h.name,
                value=h.market_value_base,
                book_index=idx,
            )

    instruments = list(instruments_by_key.values())
    keys = list(instruments_by_key.keys())

    cached = (
        {
            s.series_key: s
            for s in session.scalars(
                select(JadePriceSeries).where(JadePriceSeries.series_key.in_(keys))
            )
        }
        if keys
        else {}
    )

    prices: dict[str, dict[date, Decimal]] = {k: {} for k in keys}
    if keys and days:
        start_load = window_start - timedelta(days=CARRY_DAYS)
        for key, day, close in session.execute(
            select(JadePricePoint.series_key, JadePricePoint.trade_date, JadePricePoint.close)
            .where(
                JadePricePoint.series_key.in_(keys),
                JadePricePoint.trade_date.between(start_load, window_end),
            )
            .order_by(JadePricePoint.trade_date)
        ).all():
            prices[key][day] = close

    included: list[tuple[_Instrument, list[float]]] = []
    included_keys: set[str] = set()
    has_unattempted = False

    for inst in instruments:
        series_row = cached.get(inst.key)
        if series_row is None or series_row.last_attempt_on is None:
            has_unattempted = True
            continue
        if series_row.unusable_reason is not None:
            continue
        if len(days) < CORRELATION_RETURNS + 1:
            continue
        pts = [price_on(prices[inst.key], d) for d in days]
        if any(p is None or p <= 0 for p in pts):
            continue
        floats = [float(p) for p in pts if p is not None]
        returns = [floats[i] / floats[i - 1] - 1.0 for i in range(1, len(floats))]
        if all(r == returns[0] for r in returns):
            continue
        included.append((inst, returns))
        included_keys.add(inst.key)

    not_included: list[str] = []
    seen_not_included: set[str] = set()
    for h in positive:
        if _is_instrument(h) and own_key(h) in included_keys:
            continue
        if h.name not in seen_not_included:
            seen_not_included.add(h.name)
            not_included.append(h.name)

    if len(included) < 2:
        return JadeCorrelationOut(
            status="pending" if has_unattempted else "insufficient",
            window_start=window_start,
            window_end=window_end,
            return_count=CORRELATION_RETURNS,
            threshold=threshold_str,
            included_count=len(included),
            groups=[],
            not_included=not_included,
        )

    matrix = np.array([rets for _, rets in included], dtype=np.float64)
    corr = cast(NDArray[np.float64], np.atleast_2d(np.corrcoef(matrix)))
    clusters = cluster_correlations(corr, CORRELATION_THRESHOLD)

    grouped: list[tuple[Decimal, int, CorrelationGroup]] = []
    for cluster in clusters:
        members_inst = sorted(
            (included[i][0] for i in cluster),
            key=lambda inst: (-inst.value, inst.book_index),
        )
        group_value = sum((inst.value for inst in members_inst), Decimal(0))
        first_book = min(inst.book_index for inst in members_inst)
        grouped.append(
            (
                group_value,
                first_book,
                CorrelationGroup(
                    share=ratio(group_value / total),
                    members=[
                        CorrelationMember(
                            name=inst.name,
                            symbol=inst.symbol,
                            share=ratio(inst.value / total),
                        )
                        for inst in members_inst
                    ],
                ),
            )
        )
    grouped.sort(key=lambda item: (-item[0], item[1]))

    return JadeCorrelationOut(
        status="ok",
        window_start=window_start,
        window_end=window_end,
        return_count=CORRELATION_RETURNS,
        threshold=threshold_str,
        included_count=len(included),
        groups=[g for _, _, g in grouped],
        not_included=not_included,
    )
