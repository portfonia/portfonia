"""Jade News Flash evaluation and delivery (#970)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compliance.output_scan import _scan_forbidden_output
from app.core.rate_limit import get_backend
from app.core.timezones import ET
from app.models.holding import Holding
from app.models.intel import IntelCollectionRun, IntelSlotRun, NewsInstrument
from app.models.news import News
from app.models.user import User
from app.services.email_sender import (
    NewsFlashInstrumentRef,
    NewsFlashItem,
    send_news_flash,
)
from app.services.instrument_symbols import InstrumentKey, intelligence_identifier
from app.services.markets import is_capture_supported
from app.services.subscription import is_jade
from app.services.user_directory import recipient_email_with_purpose
from app.services.zh_hant import to_traditional

logger = logging.getLogger(__name__)

_CLAIM_TTL_SECONDS = 2 * 24 * 3600
_BRIEFING_SUPPRESSION_WINDOW = timedelta(hours=2)


def _now_et() -> datetime:
    return datetime.now(ET)


def _briefing_due_soon(cadence: str, now: datetime) -> bool:
    if cadence == "none":
        return False
    from app.tasks import next_occurrence_for_cadence

    eval_now = now.astimezone(ET)
    next_briefing = next_occurrence_for_cadence(cadence, eval_now)
    return next_briefing - eval_now <= _BRIEFING_SUPPRESSION_WINDOW


def _user_instrument_map(session: Session, user_id: UUID) -> dict[str, tuple[str, bool]]:
    """Map intelligence_identifier -> (display_name, is_held) for held/watched stocks."""
    result: dict[str, tuple[str, bool]] = {}
    rows = session.scalars(
        select(Holding).where(
            Holding.user_id == user_id,
            Holding.ticker.is_not(None),
            Holding.pricing_mode == "auto",
            Holding.asset_type == "stock",
        )
    ).all()
    for h in rows:
        if not h.ticker or not is_capture_supported(h):
            continue
        is_held = h.shares is not None and h.shares > 0
        is_watching = h.watch_tier is not None and h.shares == 0
        if not is_held and not is_watching:
            continue
        ident = intelligence_identifier(InstrumentKey("ticker", h.ticker))
        existing = result.get(ident)
        if existing is None:
            result[ident] = (h.name or ident, is_held)
        else:
            prev_name, prev_held = existing
            result[ident] = (prev_name or h.name or ident, prev_held or is_held)
    return result


def _raw_fact(assessment: dict[str, object], locale: str) -> str | None:
    """Return the raw fact sentence before Traditional conversion, or None if empty."""
    if locale == "en":
        raw = str(assessment.get("fact_en") or "").strip()
        return raw or None
    raw_zh = str(assessment.get("fact_zh") or assessment.get("fact_en") or "").strip()
    return raw_zh or None


def _build_items(
    rows: list[tuple[NewsInstrument, News]],
    instrument_map: dict[str, tuple[str, bool]],
    locale: str,
) -> tuple[list[NewsFlashItem], list[UUID]]:
    """Filter links via compliance scan and group by news_id, newest first."""
    grouped: dict[UUID, list[tuple[NewsInstrument, News, str]]] = {}
    selected_link_ids: list[UUID] = []

    for link, news in rows:
        if link.identifier not in instrument_map:
            continue
        assessment = link.assessment or {}
        if assessment.get("impact") != "structural":
            continue
        title = str((news.record or {}).get("title") or "").strip()
        if not title or _scan_forbidden_output(title):
            continue
        raw_fact = _raw_fact(assessment, locale)
        if raw_fact is None or _scan_forbidden_output(raw_fact):
            continue
        if locale == "zh-Hant":
            delivery_fact = to_traditional(raw_fact)
            if _scan_forbidden_output(delivery_fact):
                continue
        else:
            delivery_fact = raw_fact
        grouped.setdefault(news.id, []).append((link, news, delivery_fact))
        selected_link_ids.append(link.id)

    items_with_sort: list[tuple[datetime, str, NewsFlashItem]] = []
    for news_id, entries in grouped.items():
        # Deterministic ordering within a news item: held before watching, direct before related.
        entries.sort(
            key=lambda e: (
                not instrument_map[e[0].identifier][1],
                e[0].relation is not None,
                e[0].identifier,
            )
        )
        _, news_row, primary_fact = entries[0]
        refs = tuple(
            NewsFlashInstrumentRef(
                name=instrument_map[link.identifier][0],
                identifier=link.identifier,
                held=instrument_map[link.identifier][1],
                relation=link.relation,
                related_to=link.related_to,
            )
            for link, _, _ in entries
        )
        published_et = news_row.published_at.astimezone(ET).strftime("%Y-%m-%d %H:%M")
        headline = str((news_row.record or {}).get("title") or "").strip()
        items_with_sort.append(
            (
                news_row.published_at,
                str(news_id),
                NewsFlashItem(
                    fact=primary_fact,
                    instruments=refs,
                    headline=headline,
                    published_et=published_et,
                ),
            )
        )

    items_with_sort.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [item for _, _, item in items_with_sort], selected_link_ids


def evaluate_and_send_news_flash(
    session: Session,
    user_id: UUID,
    collection_run_id: UUID,
    *,
    now: datetime | None = None,
) -> None:
    """Evaluate one user for one collection run and send at most one News Flash."""
    collection = session.get(IntelCollectionRun, collection_run_id)
    if collection is None or collection.slot_run_id is None:
        return
    slot_run = session.get(IntelSlotRun, collection.slot_run_id)
    if slot_run is None:
        return
    slot = slot_run.slot
    run_date = slot_run.run_date

    # 1. Recheck Jade, preference and verified recipient.
    user = session.get(User, user_id)
    if user is None or user.status != "active" or not is_jade(user):
        logger.info("news flash suppressed user_id=%s slot=%s reason=not_jade", user_id, slot)
        return
    if not user.news_flash_enabled:
        logger.info("news flash suppressed user_id=%s slot=%s reason=disabled", user_id, slot)
        return
    resolved = recipient_email_with_purpose(session, user_id)
    if resolved is None:
        logger.info(
            "news flash suppressed user_id=%s slot=%s reason=no_verified_recipient",
            user_id,
            slot,
        )
        return
    recipient_email = resolved[0]

    # 2. Load structural links whose assessed_at equals the collection run's started_at.
    instrument_map = _user_instrument_map(session, user_id)
    if not instrument_map:
        logger.info("news flash suppressed user_id=%s slot=%s reason=no_instruments", user_id, slot)
        return
    assessed_at_iso = collection.started_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    raw_rows = list(
        session.execute(
            select(NewsInstrument, News)
            .join(News, News.id == NewsInstrument.news_id)
            .where(
                NewsInstrument.identifier.in_(list(instrument_map.keys())),
                NewsInstrument.assessment.is_not(None),
                NewsInstrument.assessment["impact"].astext == "structural",
                NewsInstrument.assessment["assessed_at"].astext == assessed_at_iso,
            )
        ).all()
    )
    if not raw_rows:
        logger.info("news flash suppressed user_id=%s slot=%s reason=no_structural", user_id, slot)
        return

    # 3 & 4. Compliance scan and group by news_id, newest first.
    items, selected_link_ids = _build_items(
        [(link, news) for link, news in raw_rows], instrument_map, user.locale
    )

    # 5. Stop if nothing is left, or if next briefing is at most two hours away.
    if not items:
        logger.info("news flash suppressed user_id=%s slot=%s reason=filtered_scan", user_id, slot)
        return

    if _briefing_due_soon(user.report_cadence, now or _now_et()):
        logger.info(
            "news flash suppressed user_id=%s slot=%s reason=briefing_soon",
            user_id,
            slot,
        )
        return

    # 6. Claim Redis key for two days, then send one email.
    run_date_str = run_date.isoformat()
    claim_key = f"news-flash:{user_id}:{slot}:{run_date_str}"
    try:
        claimed = get_backend().set_nx(claim_key, _CLAIM_TTL_SECONDS)
    except Exception:
        logger.error("news flash suppressed user_id=%s slot=%s reason=redis_error", user_id, slot)
        return
    if not claimed:
        logger.info("news flash suppressed user_id=%s slot=%s reason=already_sent", user_id, slot)
        return

    idempotency_key = f"news-flash-{user_id}-{slot}-{run_date_str}"
    if send_news_flash(
        recipient_email,
        locale=user.locale,
        items=items,
        idempotency_key=idempotency_key,
    ):
        logger.info("news flash sent user_id=%s slot=%s items=%d", user_id, slot, len(items))
        return

    from app.tasks.notification_tasks import send_news_flash_retry_task

    try:
        send_news_flash_retry_task.apply_async(
            args=[str(user_id), str(collection_run_id), [str(lid) for lid in selected_link_ids]],
            countdown=300,
        )
    except Exception:
        logger.error("news flash retry enqueue failed user_id=%s slot=%s", user_id, slot)


def retry_news_flash(
    session: Session,
    user_id: UUID,
    collection_run_id: UUID,
    link_ids: list[UUID],
    *,
    now: datetime | None = None,
) -> None:
    """Single retry attempt for a failed News Flash delivery using the same idempotency key."""
    collection = session.get(IntelCollectionRun, collection_run_id)
    if collection is None or collection.slot_run_id is None:
        return
    slot_run = session.get(IntelSlotRun, collection.slot_run_id)
    if slot_run is None:
        return
    slot = slot_run.slot
    run_date_str = slot_run.run_date.isoformat()

    user = session.get(User, user_id)
    if user is None or user.status != "active" or not is_jade(user) or not user.news_flash_enabled:
        logger.info(
            "news flash retry suppressed user_id=%s slot=%s reason=ineligible", user_id, slot
        )
        return
    resolved = recipient_email_with_purpose(session, user_id)
    if resolved is None:
        logger.info(
            "news flash retry suppressed user_id=%s slot=%s reason=no_verified_recipient",
            user_id,
            slot,
        )
        return
    if not link_ids:
        logger.info(
            "news flash retry suppressed user_id=%s slot=%s reason=no_link_ids", user_id, slot
        )
        return
    instrument_map = _user_instrument_map(session, user_id)
    if not instrument_map:
        logger.info(
            "news flash retry suppressed user_id=%s slot=%s reason=no_instruments", user_id, slot
        )
        return

    raw_rows = list(
        session.execute(
            select(NewsInstrument, News)
            .join(News, News.id == NewsInstrument.news_id)
            .where(NewsInstrument.id.in_(link_ids))
        ).all()
    )
    items, _ = _build_items([(link, news) for link, news in raw_rows], instrument_map, user.locale)
    if not items:
        logger.info("news flash retry suppressed user_id=%s slot=%s reason=no_items", user_id, slot)
        return
    if _briefing_due_soon(user.report_cadence, now or _now_et()):
        logger.info(
            "news flash retry suppressed user_id=%s slot=%s reason=briefing_soon", user_id, slot
        )
        return

    idempotency_key = f"news-flash-{user_id}-{slot}-{run_date_str}"
    if send_news_flash(
        resolved[0],
        locale=user.locale,
        items=items,
        idempotency_key=idempotency_key,
    ):
        logger.info(
            "news flash sent on retry user_id=%s slot=%s items=%d",
            user_id,
            slot,
            len(items),
        )
    else:
        logger.error("news flash delivery failed after retry user_id=%s slot=%s", user_id, slot)
