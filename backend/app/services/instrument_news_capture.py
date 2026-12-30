"""Bounded parallel instrument collection, with per-instrument classification."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.models.intel import InstrumentProfile, IntelCollectionRun, IntelSlotRun, NewsInstrument
from app.models.news import News
from app.services.headline_cleaning import (
    STAGE_STATS,
    CleaningConfig,
    block_reason,
    classify_headlines,
    classify_related,
    load_cleaning_config,
    tokens,
)
from app.services.instrument_news_sources import (
    CollectedItem,
    fetch_eastmoney_ann,
    fetch_finnhub,
    fetch_google_news,
    fetch_sec_8k,
    fetch_yahoo,
    reset_run_cache,
)
from app.services.instrument_profiles import match_instruments, resolve_profiles
from app.services.instrument_relations import Relation, load_relations
from app.services.instrument_universe import UniverseEntry, intel_universe
from app.services.intel_records import (
    headline_from_row,
    link_instrument,
    link_related,
    store_headline,
)
from app.services.news_fetcher import LATE_INGEST_WINDOW

logger = logging.getLogger(__name__)
MARKET_RANK = {
    "pre_open": ["Japan", "Korea", "HK", "A-Share", "US", "UK", "Europe"],
    "midday": ["US", "UK", "Europe", "HK", "A-Share", "Japan", "Korea"],
    "post_close": ["US", "UK", "Europe", "HK", "A-Share", "Japan", "Korea"],
    "evening": ["US", "HK", "A-Share", "Japan", "Korea", "UK", "Europe"],
}


@dataclass
class InstrumentResult:
    leads: list[CollectedItem] = field(default_factory=list)
    stats: dict[str, dict[str, int]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    cleaning: dict[str, int] = field(default_factory=dict)
    samples: dict[str, list[str]] = field(default_factory=dict)
    classifier: dict[str, float] = field(
        default_factory=lambda: {
            "batches": 0,
            "failed_batches": 0,
            "items": 0,
            "cost_usd": 0,
            **dict.fromkeys(STAGE_STATS, 0),
        }
    )


def source_stat() -> dict[str, int]:
    return dict.fromkeys(["calls", "items", "inserted", "linked", "errors", "skipped_no_name"], 0)


def error_text(source: str, exc: Exception) -> str:
    return f"{source}: {type(exc).__name__}" + (
        f" HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else ""
    )


def sources_for(
    entry: UniverseEntry, profile: InstrumentProfile | None, since: datetime, until: datetime
) -> list[tuple[str, Callable[[], list[CollectedItem]]]]:
    source = []
    en = profile.name_en if profile else None
    zh = profile.name_zh if profile else None
    if entry.market == "US":
        source.append(("finnhub", lambda: fetch_finnhub(entry.ticker, since, until)))
    if get_settings().INTEL_GOOGLE_NEWS_ENABLED and en and entry.market != "A-Share":
        source.append(("google_news", lambda: fetch_google_news(en, "en-US", since, until)))
    if get_settings().INTEL_GOOGLE_NEWS_ENABLED and zh and entry.market in ("HK", "A-Share"):
        source.append(
            (
                "google_news",
                lambda: fetch_google_news(
                    zh, "zh-HK" if entry.market == "HK" else "zh-CN", since, until
                ),
            )
        )
    if entry.market != "A-Share" and (entry.market == "US" or en):
        source.append(
            (
                "yahoo",
                lambda: fetch_yahoo(
                    entry.ticker if entry.market == "US" else en or "", entry.ticker, since, until
                ),
            )
        )
    if entry.market == "US":
        source.append(("sec", lambda: fetch_sec_8k(entry.ticker, since, until)))
    if entry.market in ("HK", "A-Share"):
        code = entry.ticker.split(".")[0].zfill(5 if entry.market == "HK" else 6)
        source.append(
            (
                "eastmoney",
                lambda: fetch_eastmoney_ann(
                    code, "H" if entry.market == "HK" else "A", since, until
                ),
            )
        )
    return source


def collect_instrument_news(
    session: Session,
    entry: UniverseEntry,
    now: datetime,
    config: CleaningConfig,
    *,
    relations: list[Relation] | None = None,
    unmatched: list[CollectedItem] | None = None,
) -> InstrumentResult:
    result = InstrumentResult()
    p = session.get(InstrumentProfile, entry.identifier)
    aliases = p.aliases if p else [entry.ticker.split(".")[0]]
    prev_collected_at = p.news_collected_at if p else None
    rows_with_relation = list(
        session.execute(
            select(News, NewsInstrument)
            .join(NewsInstrument, NewsInstrument.news_id == News.id)
            .where(
                NewsInstrument.identifier == entry.identifier,
                News.published_at >= now - LATE_INGEST_WINDOW - timedelta(hours=config.hours),
                News.published_at <= now,
            )
        )
    )
    # Related-company links (#681) never seed the direct chain's duplicate checks
    # or EXISTING context; they only deduplicate later related candidates.
    stored = [(row, link.created_at) for row, link in rows_with_relation if link.relation is None]
    rss_assess_links: list[tuple[NewsInstrument, CollectedItem]] = []
    for row, link in rows_with_relation:
        if (
            link.relation is None
            and link.assessment is None
            and row.origin == "pool"
            and row.kind == "article"
            and row.intel_label is None
            and row.published_at >= now - LATE_INGEST_WINDOW
            and (prev_collected_at is None or link.created_at > prev_collected_at)
        ):
            hl = headline_from_row(row)
            rss_assess_links.append(
                (
                    link,
                    CollectedItem(
                        title=hl.title,
                        published_at=hl.published_at,
                        url="",
                        summary=hl.summary,
                        kind="article",
                    ),
                )
            )
    related_stored = [
        (headline_from_row(row).title, link.created_at)
        for row, link in rows_with_relation
        if link.relation is not None
    ]
    related_earlier = [title for title, linked_at in related_stored if linked_at < now]
    related_previous = [title for title, linked_at in related_stored if linked_at >= now]
    related_candidates: list[tuple[CollectedItem, list[Relation]]] = []
    earlier = [headline_from_row(row).title for row, linked_at in stored if linked_at < now]
    previous = [headline_from_row(row).title for row, linked_at in stored if linked_at >= now]
    stored_recent = [
        headline_from_row(row).title
        for row, _ in sorted(
            [
                pair
                for pair in stored
                if pair[0].published_at >= now - timedelta(hours=config.hours)
            ],
            key=lambda pair: pair[0].published_at,
            reverse=True,
        )[:100]
    ]
    fetched: list[tuple[str, CollectedItem]] = []
    candidates: list[tuple[str, CollectedItem]] = []
    for name, fetch in sources_for(entry, p, now - LATE_INGEST_WINDOW, now):
        stat = result.stats.setdefault(name, source_stat())
        stat["calls"] += 1
        try:
            items = fetch()
        except Exception as exc:
            stat["errors"] += 1
            result.errors.append(error_text(name, exc))
            continue
        stat["items"] += len(items)
        for item in items:
            if item.kind != "filing" and not now - LATE_INGEST_WINDOW <= item.published_at <= now:
                result.cleaning["out_of_window"] = result.cleaning.get("out_of_window", 0) + 1
                continue
            fetched.append((name, item))
    for name, item in sorted(fetched, key=lambda pair: pair[1].published_at):
        reason = block_reason(item, aliases, previous, config, earlier=earlier)
        if reason == "unrelated_rule" and item.kind != "filing":
            text = item.title + " " + (item.summary or "")
            hits = [r for r in relations or [] if match_instruments(text, {r.name: r.aliases})]
            if hits:
                related_reason = block_reason(
                    item,
                    [*aliases, *(a for r in hits for a in r.aliases)],
                    [*previous, *related_previous],
                    config,
                    earlier=[*earlier, *related_earlier],
                )
                if related_reason:
                    key = "related_" + related_reason
                    result.cleaning[key] = result.cleaning.get(key, 0) + 1
                    sample = result.samples.setdefault(related_reason, [])
                    if len(sample) < 3:
                        sample.append(item.title)
                else:
                    related_candidates.append((item, hits))
                continue
            if unmatched is not None:
                unmatched.append(item)
        if reason:
            result.cleaning[reason] = result.cleaning.get(reason, 0) + 1
            sample = result.samples.setdefault(reason, [])
            if len(sample) < 3:
                sample.append(item.title)
            continue
        previous.append(item.title)
        candidates.append((name, item))
    if not p or not p.name_en:
        if get_settings().INTEL_GOOGLE_NEWS_ENABLED and entry.market != "A-Share":
            result.stats.setdefault("google_news", source_stat())["skipped_no_name"] += 1
        if entry.market not in ("US", "A-Share"):
            result.stats.setdefault("yahoo", source_stat())["skipped_no_name"] += 1
    if (
        get_settings().INTEL_GOOGLE_NEWS_ENABLED
        and entry.market == "A-Share"
        and (not p or not p.name_zh)
    ):
        result.stats.setdefault("google_news", source_stat())["skipped_no_name"] += 1
    labels: dict[int, str] = {}
    assessments: dict[int, dict[str, object]] = {}
    assessed_at_iso = now.astimezone(UTC).isoformat().replace("+00:00", "Z")

    def _stamp(raw: dict[str, object] | None) -> dict[str, object] | None:
        if raw is None:
            return None
        return {**raw, "assessed_at": assessed_at_iso}

    # 1) Ordinary direct article batches (unchanged items and EXISTING list).
    articles = [(i, item) for i, (_, item) in enumerate(candidates) if item.kind != "filing"]
    size = min(100, max(1, get_settings().INTEL_CLASSIFIER_BATCH))
    kept_titles: list[str] = []
    for start in range(0, len(articles), size):
        chunk = articles[start : start + size]
        batch, cost, failed = classify_headlines(
            [item for _, item in chunk],
            entry.ticker,
            aliases,
            # An empty EXISTING block makes the model return no labels at all (#653).
            recent_titles=(list(reversed(kept_titles)) + stored_recent)[:100] or None,
            stats=result.classifier,
        )
        batch_assessments: dict[int, dict[str, object]] = getattr(batch, "assessments", {})
        result.classifier["batches"] += 1
        result.classifier["items"] += len(chunk)
        result.classifier["cost_usd"] += cost
        result.classifier["failed_batches"] += int(failed is not None)
        if failed:
            result.errors.append(failed)
        for i, (orig_idx, item) in enumerate(chunk):
            if i in batch:
                labels[orig_idx] = batch[i]
            stamped = _stamp(batch_assessments.get(i))
            if stamped is not None:
                assessments[orig_idx] = stamped
            if batch.get(i) not in ("promo", "unrelated", "duplicate"):
                kept_titles.append(item.title)

    # 2) Separate assessment-only call(s) for HK/A-share filings and pool RSS links (#970).
    assess_only: list[tuple[str, int, CollectedItem]] = []
    for i, (_, item) in enumerate(candidates):
        if item.kind == "filing" and entry.market in ("HK", "A-Share"):
            assess_only.append(("filing_assess", i, item))
    for rss_idx, (_, rss_item) in enumerate(rss_assess_links):
        assess_only.append(("rss_assess", rss_idx, rss_item))

    if assess_only:
        assess_titles = {item.title for _, _, item in assess_only}
        assess_recent = [
            title
            for title in (list(reversed(kept_titles)) + stored_recent)
            if title not in assess_titles
        ][:100] or None
        for start in range(0, len(assess_only), size):
            assess_chunk = assess_only[start : start + size]
            batch, cost, failed = classify_headlines(
                [item for _, _, item in assess_chunk],
                entry.ticker,
                aliases,
                recent_titles=assess_recent,
                stats=result.classifier,
            )
            batch_assessments = getattr(batch, "assessments", {})
            result.classifier["batches"] += 1
            result.classifier["items"] += len(assess_chunk)
            result.classifier["cost_usd"] += cost
            result.classifier["failed_batches"] += int(failed is not None)
            if failed:
                result.errors.append(failed)
            for i, (kind_tag, orig_idx, _) in enumerate(assess_chunk):
                stamped = _stamp(batch_assessments.get(i))
                if kind_tag == "filing_assess":
                    if stamped is not None:
                        assessments[orig_idx] = stamped
                elif kind_tag == "rss_assess" and failed is None:
                    rss_assess_links[orig_idx][0].assessment = (
                        stamped
                        if stamped is not None
                        else {"impact": None, "assessed_at": assessed_at_iso}
                    )
    direct: list[tuple[str, CollectedItem, str | None, dict[str, object] | None]] = []
    for i, (name, item) in enumerate(candidates):
        label = labels.get(i)
        if item.kind != "filing" and label in ("promo", "unrelated", "duplicate"):
            llm_reason = label + "_llm"
            result.cleaning[llm_reason] = result.cleaning.get(llm_reason, 0) + 1
            sample = result.samples.setdefault(llm_reason, [])
            if len(sample) < 3:
                sample.append(item.title)
            continue
        direct.append((name, item, label if item.kind != "filing" else None, assessments.get(i)))
    # Every classifier call finishes before the first write, and direct and related
    # headlines are written in one URL-hash order: parallel workers that share
    # headlines then take row locks in the same order and cannot deadlock (#681).
    related = select_related(
        entry, aliases, related_candidates, related_previous, config, result, assessed_at_iso
    )
    writes: list[
        tuple[str, CollectedItem, str | None, Relation | None, dict[str, object] | None]
    ] = [
        *((name, item, label, None, assessment) for name, item, label, assessment in direct),
        *(("", item, "keep", relation, assessment) for item, relation, assessment in related),
    ]
    for name, item, label, relation, assessment in sorted(
        writes, key=lambda w: w[1].headline().url_hash
    ):
        if relation is not None:
            nid, _ = store_headline(session, item.headline(), "instrument", "article", "keep")
            link_related(
                session,
                nid,
                entry.identifier,
                relation.relation,
                relation.name,
                assessment=assessment,
            )
            result.cleaning["related_kept"] = result.cleaning.get("related_kept", 0) + 1
            continue
        if item.kind == "filing":
            result.cleaning["filings_stored"] = result.cleaning.get("filings_stored", 0) + 1
        elif label is None:
            result.cleaning["stored_null_label"] = result.cleaning.get("stored_null_label", 0) + 1
        result.cleaning["kept"] = result.cleaning.get("kept", 0) + 1
        nid, inserted = store_headline(
            session, item.headline(), "instrument", item.kind, label, filing_form=item.filing_form
        )
        result.stats[name]["inserted"] += int(inserted)
        result.stats[name]["linked"] += link_instrument(
            session, nid, entry.identifier, assessment=assessment
        )
        item.news_id = nid
        item.identifier = entry.identifier
        item.label = label
        result.leads.append(item)
    if p is None:
        p = InstrumentProfile(
            identifier=entry.identifier, market=entry.market, aliases=[entry.ticker]
        )
        session.add(p)
    p.news_collected_at = now
    p.updated_at = now
    session.flush()
    return result


def select_related(
    entry: UniverseEntry,
    aliases: list[str],
    candidates: list[tuple[CollectedItem, list[Relation]]],
    seen: list[str],
    config: CleaningConfig,
    result: InstrumentResult,
    assessed_at_iso: str = "",
) -> list[tuple[CollectedItem, Relation, dict[str, object] | None]]:
    """Classify headlines naming only a related entity and return those to store (#681).

    A failed or unlabelled batch keeps nothing: unlike direct headlines, these
    have passed no relevance check of their own. Near-duplicates are resolved
    among kept titles only, so a dropped title never blocks its rewording.
    """
    if not candidates:
        return []
    count = result.cleaning.get
    result.cleaning["related_candidates"] = count("related_candidates", 0) + len(candidates)
    size = min(100, max(1, get_settings().INTEL_CLASSIFIER_BATCH))
    kept: list[tuple[CollectedItem, Relation, dict[str, object] | None]] = []
    for start in range(0, len(candidates), size):
        chunk = candidates[start : start + size]
        labels, cost, failed = classify_related(
            [item for item, _ in chunk],
            entry.ticker,
            aliases,
            [hits for _, hits in chunk],
            stats=result.classifier,
        )
        batch_assessments: dict[int, dict[str, object]] = getattr(labels, "assessments", {})
        result.classifier["batches"] += 1
        result.classifier["items"] += len(chunk)
        result.classifier["cost_usd"] += cost
        result.classifier["failed_batches"] += int(failed is not None)
        if failed:
            result.errors.append(failed)
        for i, (item, hits) in enumerate(chunk):
            row = labels.get(i)
            if row is None:
                result.cleaning["related_dropped_failed"] = count("related_dropped_failed", 0) + 1
            elif row["label"] != "keep":
                result.cleaning["related_dropped_llm"] = count("related_dropped_llm", 0) + 1
            else:
                named = [r for r in hits if r.name.casefold() == row["entity"].casefold()]
                raw_assess = batch_assessments.get(i)
                stamped = (
                    {**raw_assess, "assessed_at": assessed_at_iso}
                    if raw_assess is not None and assessed_at_iso
                    else raw_assess
                )
                kept.append((item, (named or hits)[0], stamped))
    # Candidates arrive oldest first; a kept title that rewords an earlier kept or
    # stored related title is a duplicate.
    accepted: list[tuple[CollectedItem, Relation, dict[str, object] | None]] = []
    titles = [tokens(title) for title in seen]
    for item, relation, assessment in kept:
        current = tokens(item.title)
        if any(
            (current | other) and len(current & other) / len(current | other) >= config.threshold
            for other in titles
        ):
            result.cleaning["related_duplicate"] = count("related_duplicate", 0) + 1
            sample = result.samples.setdefault("duplicate", [])
            if len(sample) < 3:
                sample.append(item.title)
            continue
        titles.append(current)
        accepted.append((item, relation, assessment))
    accepted.sort(key=lambda pair: pair[0].published_at, reverse=True)
    overflow = len(accepted) - config.related_per_instrument
    if overflow > 0:
        result.cleaning["related_capped"] = count("related_capped", 0) + overflow
    return accepted[: config.related_per_instrument]


def create_instrument_run(
    session: Session, slot_run: IntelSlotRun, now: datetime
) -> IntelCollectionRun:
    run = IntelCollectionRun(
        kind="instrument",
        slot_run_id=slot_run.id,
        started_at=now,
        status="running",
        instruments_total=0,
        instruments_processed=0,
        stats={},
        errors=[],
    )
    session.add(run)
    session.flush()
    return run


def collect_slot_news(
    session: Session,
    slot_run: IntelSlotRun,
    now: datetime,
    time_budget_s: int,
    on_instrument_done: Callable[[str, list[CollectedItem]], None],
    *,
    collection_run: IntelCollectionRun | None = None,
    profile_errors: list[str] | None = None,
    priority: list[str] | None = None,
    unmatched: dict[str, list[CollectedItem]] | None = None,
) -> IntelCollectionRun:
    start = time.monotonic()
    run = (
        collection_run
        if collection_run is not None
        else create_instrument_run(session, slot_run, now)
    )
    entries = intel_universe(session)
    run.instruments_total = len(entries)
    errors = (
        resolve_profiles(session, entries, now=now)
        if profile_errors is None
        else list(profile_errors)
    )
    markets: dict[str, dict[str, int]] = {}
    for e in entries:
        markets.setdefault(e.market, {"total": 0, "processed": 0})["total"] += 1
    profiles = {p.identifier: p for p in session.scalars(select(InstrumentProfile))}
    ranks = MARKET_RANK[slot_run.slot]

    def order(entry: UniverseEntry) -> tuple[int, float, str]:
        profile = profiles.get(entry.identifier)
        collected = profile.news_collected_at if profile else None
        return (
            ranks.index(entry.market) if entry.market in ranks else len(ranks),
            collected.timestamp() if collected else float("-inf"),
            entry.identifier,
        )

    priority_ranks = {identifier: index for index, identifier in enumerate(priority or [])}
    entries.sort(
        key=lambda entry: (priority_ranks.get(entry.identifier, len(priority_ranks)), *order(entry))
    )
    stats: dict[str, object] = {"markets": markets}
    source_stats: dict[str, dict[str, int]] = {}
    cleaning: dict[str, int] = {}
    samples: dict[str, list[str]] = {}
    classifier: dict[str, float] = {}
    try:
        config = load_cleaning_config()
    except ValueError:
        run.status = "failed"
        run.errors = ["cleaning: ValueError"]
        run.stats = stats
        run.finished_at = datetime.now(UTC)
        session.commit()
        return run
    try:
        relations = load_relations()
    except (OSError, ValueError, yaml.YAMLError) as exc:
        # Collection continues with direct headlines only (#681).
        relations = {}
        errors.append(f"relations: {type(exc).__name__}")
    session.commit()
    reset_run_cache()
    processed = 0
    next_index = 0
    failed = False

    def job(entry: UniverseEntry) -> InstrumentResult:
        dropped: list[CollectedItem] | None = [] if unmatched is not None else None
        with SessionLocal() as worker:
            result = collect_instrument_news(
                worker,
                entry,
                now,
                config,
                relations=relations.get(entry.identifier, []),
                unmatched=dropped,
            )
            if unmatched is not None and dropped:
                unmatched[entry.identifier] = dropped
            worker.commit()
            on_instrument_done(entry.identifier, result.leads)
            return result

    pending: dict[Future[InstrumentResult], UniverseEntry] = {}
    with ThreadPoolExecutor(max_workers=get_settings().INTEL_COLLECT_WORKERS) as pool:
        while next_index < len(entries) or pending:
            while next_index < len(entries) and len(pending) < get_settings().INTEL_COLLECT_WORKERS:
                if time.monotonic() - start >= time_budget_s:
                    break
                entry = entries[next_index]
                pending[pool.submit(job, entry)] = entry
                next_index += 1
            if not pending:
                break
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                entry = pending.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    errors.append(error_text("collection", exc))
                    failed = True
                    continue
                processed += 1
                markets[entry.market]["processed"] += 1
                errors.extend(result.errors)
                for name, values in result.stats.items():
                    target = source_stats.setdefault(name, source_stat())
                    for key, value in values.items():
                        target[key] += value
                for key, value in result.cleaning.items():
                    cleaning[key] = cleaning.get(key, 0) + value
                for key, cost_value in result.classifier.items():
                    classifier[key] = classifier.get(key, 0) + cost_value
                for key, titles in result.samples.items():
                    samples[key] = (samples.get(key, []) + titles)[:3]
    if next_index < len(entries):
        unreached: dict[str, list[str]] = {}
        for e in entries[next_index:]:
            unreached.setdefault(e.market, []).append(e.identifier)
        stats["unreached"] = unreached
        logger.warning(
            "intel collection budget exhausted: slot=%s run_date=%s unreached=%d %s",
            slot_run.slot,
            slot_run.run_date,
            len(entries) - next_index,
            "; ".join(f"{market}: {','.join(ids)}" for market, ids in unreached.items()),
        )
    # An absent optional key produces one source error per run, not per instrument.
    if not get_settings().FINNHUB_API_KEY and "finnhub" in source_stats:
        source_stats["finnhub"]["errors"] = 1
        errors = [e for e in errors if not e.startswith("finnhub:")] + ["finnhub: key not set"]
    stats.update(source_stats)
    stats.update({"cleaning": cleaning, "cleaning_samples": samples, "classifier": classifier})
    run.stats = stats
    run.errors = list(dict.fromkeys(errors))[:50]
    run.instruments_processed = processed
    run.finished_at = datetime.now(UTC)
    run.status = "failed" if failed else "partial" if errors or next_index < len(entries) else "ok"
    session.commit()
    return run
