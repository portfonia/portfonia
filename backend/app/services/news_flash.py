"""Jade News Flash evaluation and delivery (#970)."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import cast, select
from sqlalchemy.dialects.postgresql import TIMESTAMP
from sqlalchemy.orm import Session

from app.compliance.output_scan import _scan_forbidden_output
from app.core.config import get_settings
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
from app.services.headline_cleaning import CLASSIFIER_ERRORS, openrouter_json
from app.services.instrument_symbols import InstrumentKey, intelligence_identifier
from app.services.markets import is_capture_supported
from app.services.subscription import is_jade
from app.services.user_directory import recipient_email_with_purpose
from app.services.zh_hant import to_traditional

logger = logging.getLogger(__name__)

_CLAIM_TTL_SECONDS = 2 * 24 * 3600
_BRIEFING_SUPPRESSION_WINDOW = timedelta(hours=2)
_EVENT_DEDUP_WINDOW = timedelta(days=7)

_EVENT_GROUP_PROMPT = (
    "You group financial news by underlying development. EXISTING lists developments already reported. "
    'For each numbered item set "same_as" to the id of an EXISTING entry ("e0", "e1", ...) or of a lower-numbered item '
    "that concerns the same underlying development, even if the wording, the figures, the source or the company it is told about differ. "
    "Otherwise set it to null.\n"
    "A new stage is a different development: proposed, passed, in force; investigation, charge, recall; reported, announced, completed, cancelled. "
    "A reversal is also different. Two separate deals, rulings or products of the same company are different.\n"
    'Output ONLY JSON: {"labels": [{"id": int, "same_as": "e<k>" | int | null}]}'
)


def _link_event(link: NewsInstrument) -> str:
    assessment = link.assessment or {}
    raw = assessment.get("event")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return str(link.news_id)


def assign_events(session: Session, collection_run_id: UUID, now: datetime) -> None:
    """Assign one event key per underlying development to this round's structural links (#995)."""
    collection = session.get(IntelCollectionRun, collection_run_id)
    if collection is None:
        return

    assessed_at_ts = cast(
        NewsInstrument.assessment["assessed_at"].astext,
        TIMESTAMP(timezone=True),
    )
    new_rows = list(
        session.execute(
            select(NewsInstrument, News)
            .join(News, News.id == NewsInstrument.news_id)
            .where(
                NewsInstrument.assessment.is_not(None),
                NewsInstrument.assessment["impact"].astext == "structural",
                NewsInstrument.assessment["assessed_at"].astext.is_not(None),
                assessed_at_ts == collection.started_at,
            )
        ).all()
    )
    if not new_rows:
        return

    links_by_news_id: dict[UUID, list[NewsInstrument]] = {}
    news_by_id: dict[UUID, News] = {}
    fact_by_news_id: dict[UUID, str] = {}
    for link, news in sorted(new_rows, key=lambda r: str(r[0].id)):
        links_by_news_id.setdefault(news.id, []).append(link)
        news_by_id[news.id] = news
        if news.id not in fact_by_news_id:
            fact_en = str((link.assessment or {}).get("fact_en") or "").strip()
            if fact_en:
                fact_by_news_id[news.id] = fact_en

    cutoff = now.astimezone(UTC) - _EVENT_DEDUP_WINDOW
    known_rows = list(
        session.execute(
            select(NewsInstrument, assessed_at_ts.label("assessed_ts")).where(
                NewsInstrument.assessment.is_not(None),
                NewsInstrument.assessment["impact"].astext == "structural",
                NewsInstrument.assessment["assessed_at"].astext.is_not(None),
                assessed_at_ts < collection.started_at,
                assessed_at_ts >= cutoff,
            )
        ).all()
    )
    known_rows.sort(key=lambda r: (r[1], str(r[0].id)), reverse=True)

    known_event_by_news_id: dict[UUID, str] = {}
    existing_events: list[tuple[str, str]] = []
    seen_events: set[str] = set()
    for link, _ in known_rows:
        ev = _link_event(link)
        if link.news_id not in known_event_by_news_id:
            known_event_by_news_id[link.news_id] = ev
        if ev not in seen_events:
            seen_events.add(ev)
            fact_en = str((link.assessment or {}).get("fact_en") or "").strip()
            existing_events.append((ev, fact_en))

    ordered_news_ids = sorted(
        news_by_id.keys(),
        key=lambda nid: (news_by_id[nid].published_at, str(nid)),
    )
    assigned: dict[UUID, str] = {}
    remaining: list[tuple[UUID, str, str]] = []
    for nid in ordered_news_ids:
        if nid in known_event_by_news_id:
            assigned[nid] = known_event_by_news_id[nid]
        else:
            title = str((news_by_id[nid].record or {}).get("title") or "").strip()
            remaining.append((nid, title, fact_by_news_id.get(nid, "")))

    if len(remaining) > 1 or (len(remaining) == 1 and existing_events):
        lines: list[str] = []
        if existing_events:
            lines.append("EXISTING:")
            for i, (_, fact_en) in enumerate(existing_events):
                lines.append(f"e{i}\t{fact_en}")
        for i, (_, title, fact_en) in enumerate(remaining):
            lines.append(f"{i}\t{title}\t{fact_en}")
        content = "\n".join(lines)
        try:
            data, _ = openrouter_json(
                _EVENT_GROUP_PROMPT,
                content,
                model=get_settings().INTEL_CLASSIFIER_MODEL,
                required="labels",
                purpose="intel_classifier",
            )
        except CLASSIFIER_ERRORS as exc:
            logger.warning("news flash event grouping failed: %s", type(exc).__name__)
            return

        same_as_map: dict[int, str | int] = {}
        labels_raw = data.get("labels")
        if isinstance(labels_raw, list):
            for row in labels_raw:
                if not isinstance(row, dict):
                    continue
                idx = row.get("id")
                if type(idx) is not int or not 0 <= idx < len(remaining):
                    continue
                ref = row.get("same_as")
                if (type(ref) is int and 0 <= ref < idx) or (
                    isinstance(ref, str)
                    and re.fullmatch(r"e[0-9]+", ref)
                    and int(ref[1:]) < len(existing_events)
                ):
                    same_as_map[idx] = ref

        resolved: list[str] = []
        for i, (nid, _, _) in enumerate(remaining):
            ref = same_as_map.get(i)
            if isinstance(ref, str):
                ev = existing_events[int(ref[1:])][0]
            elif isinstance(ref, int):
                ev = resolved[ref]
            else:
                ev = str(nid)
            resolved.append(ev)
            assigned[nid] = ev
    elif len(remaining) == 1:
        nid = remaining[0][0]
        assigned[nid] = str(nid)

    for nid, ev in assigned.items():
        for link in links_by_news_id[nid]:
            link.assessment = {**(link.assessment or {}), "event": ev}
    session.commit()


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
    """Filter links via compliance scan and group by event, newest first."""
    grouped: dict[str, list[tuple[NewsInstrument, News, str]]] = {}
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
        grouped.setdefault(_link_event(link), []).append((link, news, delivery_fact))
        selected_link_ids.append(link.id)

    items_with_sort: list[tuple[datetime, str, NewsFlashItem]] = []
    for event_key, entries in grouped.items():
        # Newest article provides headline, publication time, and fact.
        by_newest = sorted(
            entries,
            key=lambda e: (
                -e[1].published_at.timestamp(),
                not instrument_map[e[0].identifier][1],
                e[0].relation is not None,
                e[0].identifier,
                str(e[1].id),
            ),
        )
        _, news_row, primary_fact = by_newest[0]

        # Every affected instrument once; a direct link wins over a related one.
        by_identifier: dict[str, tuple[NewsInstrument, News]] = {}
        for link, news, _ in entries:
            prev = by_identifier.get(link.identifier)
            if prev is None:
                by_identifier[link.identifier] = (link, news)
                continue
            prev_link, prev_news = prev
            cand_key = (link.relation is not None, -news.published_at.timestamp(), str(link.id))
            prev_key = (
                prev_link.relation is not None,
                -prev_news.published_at.timestamp(),
                str(prev_link.id),
            )
            if cand_key < prev_key:
                by_identifier[link.identifier] = (link, news)

        deduped_links = sorted(
            (link for link, _ in by_identifier.values()),
            key=lambda link: (
                not instrument_map[link.identifier][1],
                link.relation is not None,
                link.identifier,
            ),
        )
        refs = tuple(
            NewsFlashInstrumentRef(
                name=instrument_map[link.identifier][0],
                identifier=link.identifier,
                held=instrument_map[link.identifier][1],
                relation=link.relation,
                related_to=link.related_to,
            )
            for link in deduped_links
        )
        published_et = news_row.published_at.astimezone(ET).strftime("%Y-%m-%d %H:%M")
        headline = str((news_row.record or {}).get("title") or "").strip()
        items_with_sort.append(
            (
                news_row.published_at,
                event_key,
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
    assessed_at_ts = cast(
        NewsInstrument.assessment["assessed_at"].astext,
        TIMESTAMP(timezone=True),
    )
    raw_rows = list(
        session.execute(
            select(NewsInstrument, News)
            .join(News, News.id == NewsInstrument.news_id)
            .where(
                NewsInstrument.identifier.in_(list(instrument_map.keys())),
                NewsInstrument.assessment.is_not(None),
                NewsInstrument.assessment["impact"].astext == "structural",
                NewsInstrument.assessment["assessed_at"].astext.is_not(None),
                assessed_at_ts == collection.started_at,
            )
        ).all()
    )
    if not raw_rows:
        logger.info("news flash suppressed user_id=%s slot=%s reason=no_structural", user_id, slot)
        return

    # Drop links whose event was already seen for this user's instruments in the past 7 days.
    cutoff = collection.started_at.astimezone(UTC) - _EVENT_DEDUP_WINDOW
    prior_links = session.scalars(
        select(NewsInstrument).where(
            NewsInstrument.identifier.in_(list(instrument_map.keys())),
            NewsInstrument.assessment.is_not(None),
            NewsInstrument.assessment["impact"].astext == "structural",
            NewsInstrument.assessment["assessed_at"].astext.is_not(None),
            assessed_at_ts < collection.started_at,
            assessed_at_ts >= cutoff,
        )
    ).all()
    prior_events = {_link_event(link) for link in prior_links}
    filtered_rows = [
        (link, news) for link, news in raw_rows if _link_event(link) not in prior_events
    ]
    if not filtered_rows:
        logger.info(
            "news flash suppressed user_id=%s slot=%s reason=already_reported",
            user_id,
            slot,
        )
        return

    # 3 & 4. Compliance scan and group by event, newest first.
    items, selected_link_ids = _build_items(filtered_rows, instrument_map, user.locale)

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
