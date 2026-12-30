"""Key Changes section and cross-report open questions continuity (#970)."""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.intel import IntelCollectionRun
from app.models.report import Report
from app.services.headline_cleaning import impact_rank
from app.services.news_fetcher import LATE_INGEST_WINDOW
from app.services.portfolio_weights import _holding_identifier as _identifier

logger = logging.getLogger(__name__)

_SIDECAR_START = "<!--KEY_CHANGES"
_SIDECAR_END = "KEY_CHANGES-->"
_MACRO_START = "<!--MACRO_COVERAGE"
_SIDECAR_RE = re.compile(re.escape(_SIDECAR_START) + r"(.*?)" + re.escape(_SIDECAR_END), re.DOTALL)
_UNCLOSED_RE = re.compile(
    re.escape(_SIDECAR_START) + r".*?(?=" + re.escape(_MACRO_START) + r"|\Z)", re.DOTALL
)
_MAX_SIDECAR_ITEMS = 6
_MAX_DISPLAY_ITEMS = 3
_MAX_OPEN_QUESTIONS = 5
_OPEN_QUESTION_TTL = timedelta(days=30)

_QUIET_LINE = (
    "No material change was found in the articles and announcements reviewed for your stocks."
)
_INCOMPLETE_LINE = (
    "News collection was incomplete this period, so the absence of news here is not a conclusion."
)
_SCOPE_NON_STOCK = "ETFs, funds and unsupported instruments are not reviewed."
_SCOPE_ASHARE = "For A-share holdings only exchange announcements are reviewed."


@dataclass(frozen=True)
class KeyChangeItem:
    headlines: list[str]
    text: str
    watch: str | None
    follows: str | None
    resolved: bool


def load_open_questions_in(
    session: Session,
    user_id: uuid.UUID,
    period_end: datetime,
    exclude_report_id: uuid.UUID | None,
    active_identifiers: set[str],
) -> list[dict[str, Any]]:
    """Read open_questions_out from this user's latest earlier success report."""
    stmt = (
        select(Report)
        .where(
            Report.user_id == user_id,
            Report.status == "success",
            Report.period_end.is_not(None),
            Report.period_end < period_end,
        )
        .order_by(Report.period_end.desc(), Report.created_at.desc())
        .limit(1)
    )
    if exclude_report_id is not None:
        stmt = stmt.where(Report.id != exclude_report_id)
    prev = session.scalar(stmt)
    if prev is None or not isinstance(prev.report_inputs, dict):
        return []
    raw_list = prev.report_inputs.get("open_questions_out")
    if not isinstance(raw_list, list):
        return []
    kept: list[dict[str, Any]] = []
    for entry in raw_list:
        if not isinstance(entry, dict):
            continue
        identifiers = entry.get("identifiers")
        question = entry.get("question")
        fact = entry.get("fact")
        opened_at = entry.get("opened_at")
        updated_at = entry.get("updated_at")
        if (
            not isinstance(identifiers, list)
            or not isinstance(question, str)
            or not question.strip()
            or not isinstance(fact, str)
            or not isinstance(opened_at, str)
            or not isinstance(updated_at, str)
        ):
            continue
        id_strs = [str(x) for x in identifiers if isinstance(x, str) and x]
        if not (set(id_strs) & active_identifiers):
            continue
        try:
            updated_dt = datetime.fromisoformat(updated_at)
        except ValueError:
            continue
        if period_end - updated_dt > _OPEN_QUESTION_TTL:
            continue
        kept.append(
            {
                "identifiers": id_strs,
                "question": question.strip(),
                "fact": fact.strip(),
                "opened_at": opened_at,
                "updated_at": updated_at,
            }
        )
        if len(kept) >= _MAX_OPEN_QUESTIONS:
            break
    return kept


def render_open_questions_block(open_questions: list[dict[str, Any]]) -> str:
    """Render OPEN QUESTIONS FROM EARLIER BRIEFINGS prompt block, or '' when empty."""
    if not open_questions:
        return ""
    lines = ["", "=== OPEN QUESTIONS FROM EARLIER BRIEFINGS ==="]
    for idx, entry in enumerate(open_questions[:_MAX_OPEN_QUESTIONS], start=1):
        instruments = ", ".join(entry.get("identifiers") or [])
        updated_date = str(entry.get("updated_at") or "")[:10]
        lines.append(
            f"T{idx} ({instruments}): {entry.get('question', '')} "
            f"| Last known ({updated_date}): {entry.get('fact', '')}"
        )
    return "\n".join(lines)


def build_key_changes_sidecar_instruction() -> str:
    """Instruction appended directly before the macro coverage record."""
    return (
        "\n\nKEY CHANGES RECORD (required, machine-readable, never shown to the reader): "
        "directly before the MACRO COVERAGE RECORD, append one block in this exact form:\n"
        f"{_SIDECAR_START}\n"
        '{"items": [{"headlines": ["H3", "H7"], "text": "...", "watch": "..." | null, '
        '"follows": "T1" | null, "resolved": false}]}\n'
        f"{_SIDECAR_END}\n"
        "Emit one item per distinct development from HOLDING-RELEVANT NEWS, grouping "
        "differently worded headlines about the same development. At most six items, "
        "highest impact first. `text` is one or two sentences stating what changed and, "
        "for related-company headlines, the stated relation, without assuming an effect. "
        "`watch` is one observable fact that would settle an open point, or null. "
        "`follows` is a T1-T5 id only when the item bears on that earlier question, else null. "
        "`resolved` is true only when a cited headline states the outcome of that question. "
        'Emit {"items": []} if no material or structural holding development occurred.'
    )


def _headline_index(
    holding_news: Mapping[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Index headlines by ref, retaining the strongest impact across all occurrences (#970)."""
    index: dict[str, dict[str, Any]] = {}
    for items in holding_news.values():
        for item in items:
            ref = item.get("ref")
            if not isinstance(ref, str) or not ref:
                continue
            existing = index.get(ref)
            if existing is None or impact_rank({"impact": item.get("impact")}) < impact_rank(
                {"impact": existing.get("impact")}
            ):
                index[ref] = item
    return index


def extract_key_changes_sidecar(
    raw_body: str,
    holding_news: Mapping[str, list[dict[str, Any]]],
    open_questions_in: list[dict[str, Any]],
) -> tuple[str, list[KeyChangeItem]]:
    """Strip KEY_CHANGES blocks (including unclosed ones) and validate the first block's items."""
    matches = list(_SIDECAR_RE.finditer(raw_body))
    if not matches:
        if _SIDECAR_START in raw_body:
            logger.warning("key changes sidecar: unclosed record stripped — no items recorded")
            visible = _UNCLOSED_RE.sub("", raw_body).rstrip()
            return visible, []
        if any(holding_news.values()):
            logger.warning("key changes sidecar: missing record — no items recorded")
        return raw_body, []
    visible = _SIDECAR_RE.sub("", raw_body)
    if _SIDECAR_START in visible:
        logger.warning("key changes sidecar: trailing unclosed record stripped")
        visible = _UNCLOSED_RE.sub("", visible)
    visible = visible.rstrip()
    payload = matches[0].group(1).strip()
    if payload.startswith("```"):
        payload = "\n".join(
            ln for ln in payload.splitlines() if not ln.strip().startswith("```")
        ).strip()
    try:
        parsed = json.loads(payload)
    except Exception:
        logger.warning("key changes sidecar: could not parse JSON — no items recorded")
        return visible, []
    raw_items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(raw_items, list):
        logger.warning("key changes sidecar: missing items list — no items recorded")
        return visible, []

    ref_map = _headline_index(holding_news)
    valid_q_ids = {f"T{i}" for i in range(1, len(open_questions_in) + 1)}
    claimed_refs: set[str] = set()
    validated: list[KeyChangeItem] = []

    for raw in raw_items[:_MAX_SIDECAR_ITEMS]:
        if not isinstance(raw, dict):
            continue
        raw_refs = raw.get("headlines")
        if not isinstance(raw_refs, list):
            continue
        refs = list(dict.fromkeys(r for r in raw_refs if isinstance(r, str) and r in ref_map))
        if not refs:
            continue
        if not any(ref_map[r].get("impact") in ("material", "structural") for r in refs):
            continue
        if any(r in claimed_refs for r in refs):
            continue
        raw_text = raw.get("text")
        if not isinstance(raw_text, str) or not raw_text.strip():
            continue
        text = raw_text.strip()
        raw_watch = raw.get("watch")
        watch = str(raw_watch).strip() if isinstance(raw_watch, str) and raw_watch.strip() else None
        raw_follows = raw.get("follows")
        follows = (
            raw_follows if isinstance(raw_follows, str) and raw_follows in valid_q_ids else None
        )
        resolved = raw.get("resolved") is True if follows is not None else False
        claimed_refs.update(refs)
        validated.append(
            KeyChangeItem(
                headlines=refs,
                text=text,
                watch=watch,
                follows=follows,
                resolved=resolved,
            )
        )
    return visible, validated


def _item_links(
    item: KeyChangeItem,
    headline_links: Mapping[str, list[dict[str, str | None]]],
) -> dict[str, tuple[str | None, str | None]]:
    """Union of headline_links across cited refs; direct link wins over indirect per identifier."""
    merged: dict[str, tuple[str | None, str | None]] = {}
    for ref in item.headlines:
        for link in headline_links.get(ref, []):
            ident = link.get("identifier")
            if not isinstance(ident, str) or not ident:
                continue
            rel = link.get("relation")
            rel_to = link.get("related_to")
            if ident not in merged:
                merged[ident] = (rel, rel_to)
            elif rel is None:
                merged[ident] = (None, None)
    return merged


def update_open_questions(
    open_questions_in: list[dict[str, Any]],
    validated_items: list[KeyChangeItem],
    headline_links: Mapping[str, list[dict[str, str | None]]],
    period_end_iso: str,
) -> list[dict[str, Any]]:
    """Compute open_questions_out from open_questions_in and ALL validated items."""
    by_tag: dict[str, dict[str, Any]] = {
        f"T{i}": dict(entry) for i, entry in enumerate(open_questions_in, start=1)
    }
    removed: set[str] = set()
    opened: list[dict[str, Any]] = []

    for item in validated_items:
        item_ids = list(_item_links(item, headline_links).keys())
        if item.follows is not None and item.follows in by_tag:
            if item.resolved:
                removed.add(item.follows)
            else:
                existing = by_tag[item.follows]
                existing["fact"] = item.text
                existing["updated_at"] = period_end_iso
                if item.watch:
                    existing["question"] = item.watch
        elif item.watch:
            opened.append(
                {
                    "identifiers": item_ids,
                    "question": item.watch,
                    "fact": item.text,
                    "opened_at": period_end_iso,
                    "updated_at": period_end_iso,
                }
            )

    survivors = [entry for tag, entry in by_tag.items() if tag not in removed] + opened
    if len(survivors) > _MAX_OPEN_QUESTIONS:
        # Keep the five most recently updated; break ties keeping newer additions.
        indexed = list(enumerate(survivors))
        indexed.sort(key=lambda pair: (str(pair[1].get("updated_at") or ""), pair[0]), reverse=True)
        keep_indices = {idx for idx, _ in indexed[:_MAX_OPEN_QUESTIONS]}
        survivors = [entry for idx, entry in enumerate(survivors) if idx in keep_indices]
    return survivors


def is_instrument_coverage_complete(
    session: Session, period_start: datetime, period_end: datetime
) -> bool:
    """True when ok instrument runs cover [period_start, period_end] with <= 48h gaps."""
    runs = list(
        session.scalars(
            select(IntelCollectionRun.started_at)
            .where(
                IntelCollectionRun.kind == "instrument",
                IntelCollectionRun.status == "ok",
                IntelCollectionRun.started_at >= period_start,
                IntelCollectionRun.started_at <= period_end,
            )
            .order_by(IntelCollectionRun.started_at.asc())
        )
    )
    if not runs:
        return False
    if runs[0] - period_start > LATE_INGEST_WINDOW:
        return False
    for prev_ts, cur_ts in pairwise(runs):
        if cur_ts - prev_ts > LATE_INGEST_WINDOW:
            return False
    return period_end - runs[-1] <= LATE_INGEST_WINDOW


def _is_watch_only_row(h: Mapping[str, Any]) -> bool:
    if h.get("watch_only") is True:
        return True
    if not h.get("watch_tier"):
        return False
    shares = h.get("shares")
    if shares is not None:
        return float(shares) == 0.0
    mv_base = h.get("market_value_base")
    return mv_base is not None and float(mv_base) == 0.0


def _portfolio_lookup(
    portfolio: Mapping[str, Any], tier_weights: Mapping[str, float]
) -> tuple[float, dict[str, dict[str, Any]]]:
    total = float(portfolio.get("total_base") or 0.0)
    by_id: dict[str, dict[str, Any]] = {}
    for h in portfolio.get("holdings") or []:
        ident = _identifier(h)
        if not ident:
            continue
        rec = by_id.setdefault(
            ident,
            {
                "name": str(h.get("name") or ident),
                "held_value": 0.0,
                "has_held": False,
                "has_unpriced": False,
                "best_tier_weight": 0.0,
                "has_watch_only_row": False,
            },
        )
        tier = h.get("watch_tier")
        if tier:
            tw = tier_weights.get(str(tier))
            if tw is not None:
                rec["best_tier_weight"] = max(rec["best_tier_weight"], float(tw))
        if _is_watch_only_row(h):
            rec["has_watch_only_row"] = True
            continue
        mv_base = h.get("market_value_base")
        if mv_base is None:
            rec["has_unpriced"] = True
        else:
            rec["has_held"] = True
            rec["held_value"] += float(mv_base)
    for rec in by_id.values():
        real_w = rec["held_value"] / total if total > 0 and rec["held_value"] > 0 else 0.0
        rec["real_weight"] = real_w
        rec["effective_weight"] = max(real_w, rec["best_tier_weight"])
        rec["is_watch_only"] = (
            rec["has_watch_only_row"] and not rec["has_held"] and not rec["has_unpriced"]
        )
    return total, by_id


def _pub_ts(item: dict[str, Any]) -> float:
    raw = item.get("published_at")
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw).timestamp()
        except ValueError:
            return 0.0
    return 0.0


def render_key_changes_section(
    *,
    items: list[KeyChangeItem],
    holding_news: Mapping[str, list[dict[str, Any]]],
    headline_links: Mapping[str, list[dict[str, str | None]]],
    portfolio: Mapping[str, Any],
    open_questions_in: list[dict[str, Any]],
    coverage_complete: bool,
    tier_weights: Mapping[str, float],
    has_material_headlines: bool | None = None,
) -> str:
    """Build the English ## §0 Key Changes section, or '' if empty."""
    ref_map = _headline_index(holding_news)
    total, pf_by_id = _portfolio_lookup(portfolio, tier_weights)
    q_by_tag = {f"T{i}": entry for i, entry in enumerate(open_questions_in, start=1)}

    def sort_key(item: KeyChangeItem) -> tuple[int, float, float]:
        best_impact = min(impact_rank({"impact": ref_map[r].get("impact")}) for r in item.headlines)
        links = _item_links(item, headline_links)
        best_eff = max(
            (pf_by_id[ident]["effective_weight"] for ident in links if ident in pf_by_id),
            default=0.0,
        )
        newest = max((_pub_ts(ref_map[r]) for r in item.headlines), default=0.0)
        return (best_impact, -best_eff, -newest)

    ordered = sorted(items, key=sort_key)[:_MAX_DISPLAY_ITEMS]
    paragraphs: list[str] = []

    for idx, item in enumerate(ordered, start=1):
        prefix = f"**{idx}.** "
        if item.follows and item.follows in q_by_tag:
            q_text = str(q_by_tag[item.follows].get("question") or "").strip()
            if item.resolved:
                prefix += f"Resolved. Earlier question: {q_text} "
            else:
                prefix += f"Earlier question: {q_text} "
        paragraphs.append(prefix + item.text)

        links = {
            ident: rel_info
            for ident, rel_info in _item_links(item, headline_links).items()
            if ident in pf_by_id
        }
        if links:
            # Order: direct before indirect, then real_weight desc, then identifier.
            sorted_ids = sorted(
                links.items(),
                key=lambda pair: (
                    0 if pair[1][0] is None else 1,
                    -pf_by_id[pair[0]]["real_weight"],
                    pair[0],
                ),
            )
            named_parts: list[str] = []
            held_count = 0
            combined_value = 0.0
            any_unpriced = False
            for ident, (rel, rel_to) in sorted_ids:
                info = pf_by_id[ident]
                name = info["name"]
                suffix = f", through {rel} {rel_to}" if rel and rel_to else ""
                if info["is_watch_only"]:
                    named_parts.append(f"{name} ({ident}) watching{suffix}")
                elif info["has_unpriced"] and not info["has_held"]:
                    any_unpriced = True
                    held_count += 1
                    named_parts.append(f"{name} ({ident}) unpriced{suffix}")
                else:
                    if info["has_unpriced"]:
                        any_unpriced = True
                    held_count += 1
                    combined_value += info["held_value"]
                    named_parts.append(f"{name} ({ident}) {info['real_weight'] * 100:.1f}%{suffix}")
            named_line = "Named: " + "; ".join(named_parts)
            if held_count >= 2:
                pct = (combined_value / total * 100.0) if total > 0 else 0.0
                if any_unpriced:
                    named_line += f". Combined weight: {pct:.1f}% (incomplete)."
                else:
                    named_line += f". Combined weight: {pct:.1f}%."
            paragraphs.append(named_line)

        if item.watch:
            paragraphs.append(f"To watch: {item.watch}")

    followed_tags = {item.follows for item in items if item.follows is not None}
    still_open = [
        str(entry.get("question") or "").strip()
        for i, entry in enumerate(open_questions_in, start=1)
        if f"T{i}" not in followed_tags and str(entry.get("question") or "").strip()
    ]
    if still_open:
        paragraphs.append("Still open: " + "; ".join(still_open))

    if has_material_headlines is None:
        has_material_headlines = any(
            hl.get("impact") in ("material", "structural")
            for hls in holding_news.values()
            for hl in hls
        )
    if not has_material_headlines and not ordered:
        paragraphs.append(_QUIET_LINE if coverage_complete else _INCOMPLETE_LINE)
        holdings = list(portfolio.get("holdings") or [])
        has_non_stock = any(
            h.get("asset_type") in ("etf", "fund")
            or h.get("capture_supported") is False
            or h.get("market") == "Other"
            for h in holdings
        )
        has_ashare = any(
            h.get("market") == "A-Share" and h.get("asset_type") == "stock" for h in holdings
        )
        if has_non_stock:
            paragraphs.append(_SCOPE_NON_STOCK)
        if has_ashare:
            paragraphs.append(_SCOPE_ASHARE)

    if not paragraphs:
        return ""
    return "## §0 Key Changes\n\n" + "\n\n".join(paragraphs)
