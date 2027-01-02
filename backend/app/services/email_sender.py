"""Email delivery service (Stage G).

Sends generated reports via Resend REST API (httpx direct, no SDK).
On success, writes email_sent_at to the reports row.
On failure, logs and returns False — report persistence must not be rolled back
by a delivery failure.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import escape
from typing import Literal, cast
from uuid import UUID

import httpx
from bs4 import BeautifulSoup, Tag
from markdown_it import MarkdownIt
from sqlalchemy import update as sa_update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timezones import ET
from app.models.report import Report
from app.models.user import User
from app.services.i18n_glossary import load_i18n_glossary, locale_for_output_lang
from app.services.portfolio_calculator import PortfolioSnapshot, compute_portfolio
from app.services.report_markdown import SECTION_ORDER, split_report_md
from app.services.report_sections import _build_footer
from app.services.unsubscribe_token import create_token as create_unsubscribe_token
from app.services.usage_recording import count_external_call
from app.services.user_directory import recipient_email_with_purpose
from app.services.user_scope import report_language_for
from app.services.zh_hant import to_traditional
from app.tasks import next_occurrence_for_cadence

logger = logging.getLogger(__name__)

_RESEND_SEND_URL = "https://api.resend.com/emails"

_INVITATION_LETTER_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia Invitation Letter",
        "paragraph1": "Welcome to Portfonia. You have been invited to join the platform. Please click the registration link below to create a new account with your email address.",
        "paragraph2": "After creating your account, we encourage you to set your report preferences and add your main holdings and the instruments you follow, so the platform can provide you with more relevant service. Your holdings are protected by HTTPS encryption in transit and AES-128 authenticated encryption at rest.",
        "paragraph3": "If you have any feedback or suggestions in your day-to-day use, please write to info@portfonia.com. We will respond promptly and handle it appropriately.",
        "paragraph4": "Thank you again for your time and trust!",
        "footer": "You received this email because you were invited to join Portfonia. If you do not wish to receive further invitation emails, you can unsubscribe: {unsubscribe_url}",
    },
    "zh": {
        "subject": "Portfonia 邀请函",
        "paragraph1": "欢迎来到 Portfonia，您已被邀请加入本平台，请点击以下注册链接，用您的邮件地址注册新账户。",  # noqa: RUF001
        "paragraph2": "创建账户后，我们鼓励您设置报告偏好，并添加您的主要持仓和关注的标的，以便平台更好地为您提供关联性更高的服务。您的持仓信息在传输全程经 HTTPS 加密，存储时经 AES-128 认证加密保护。",  # noqa: RUF001
        "paragraph3": "如果您在日常使用中有意见和建议，可以致信 info@portfonia.com。我们会在第一时间反馈并适当处理。",  # noqa: RUF001
        "paragraph4": "再次感谢您的时间和信任！",  # noqa: RUF001
        "footer": "您收到这封邮件，是因为您受邀加入 Portfonia。如不希望再收到邀请邮件，可以退订：{unsubscribe_url}",  # noqa: RUF001
    },
    "zh-Hant": {
        "subject": "Portfonia 邀請函",
        "paragraph1": "歡迎來到 Portfonia，您已受邀加入本平台，請點擊以下註冊連結，用您的電子郵件地址註冊新帳號。",  # noqa: RUF001
        "paragraph2": "建立帳號後，我們鼓勵您設定報告偏好，並新增您的主要持倉和關注的標的，以便平台為您提供關聯性更高的服務。您的持倉資訊在傳輸全程經 HTTPS 加密，儲存時經 AES-128 認證加密保護。",  # noqa: RUF001
        "paragraph3": "如果您在日常使用中有意見和建議，可以來信 info@portfonia.com。我們會儘快回覆並妥善處理。",  # noqa: RUF001
        "paragraph4": "再次感謝您的時間和信任！",  # noqa: RUF001
        "footer": "您收到這封電子郵件，是因為您受邀加入 Portfonia。如不希望再收到邀請郵件，可以退訂：{unsubscribe_url}",  # noqa: RUF001
    },
}


def send_invitation_letter(
    email: str, invite_url: str, unsubscribe_url: str, *, locale: str, idempotency_key: str
) -> str | None:
    """Send a plain invitation letter and return its Resend id, or None."""
    settings = get_settings()
    copy = _INVITATION_LETTER_COPY[locale]
    paragraphs = [copy[f"paragraph{i}"] for i in range(1, 5)]
    text_body = "\n\n".join(
        [
            paragraphs[0],
            invite_url,
            *paragraphs[1:],
            "---",
            copy["footer"].format(unsubscribe_url=unsubscribe_url),
        ]
    )
    safe_invite = escape(invite_url, quote=True)
    safe_unsubscribe = escape(unsubscribe_url, quote=True)
    html_body = "".join(
        [
            f"<p>{escape(paragraphs[0])}</p>",
            f'<p><a href="{safe_invite}">{safe_invite}</a></p>',
            *(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs[1:]),
            "<hr>",
            f"<p>{escape(copy['footer'].split('{unsubscribe_url}')[0])}"
            f'<a href="{safe_unsubscribe}">{safe_unsubscribe}</a></p>',
        ]
    )
    payload: dict[str, object] = {
        "from": settings.EMAIL_FROM,
        "to": [email],
        "reply_to": settings.EMAIL_REPLY_TO,
        "subject": copy["subject"],
        "text": text_body,
        "html": html_body,
        "headers": {
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    }
    try:
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            resp = client.post(
                _RESEND_SEND_URL,
                headers={
                    "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": idempotency_key,
                },
                json=payload,
            )
            resp.raise_for_status()
        resend_id = resp.json().get("id")
        if not isinstance(resend_id, str):
            logger.error("invitation letter to %s: Resend returned 2xx without an id", email)
            return None
        return resend_id
    except Exception:
        logger.exception("invitation letter delivery failed for %s", email)
        return None


# Resend Idempotency-Key TTL is 24 hours. The unsubscribe token is embedded
# in html_body, which is hashed into that key, so `now` used to mint the
# token must be constant inside this window (PR #279 review).
_RESEND_IDEMPOTENCY_WINDOW = timedelta(hours=24)


def _now_utc() -> datetime:
    return datetime.now(tz=UTC)


def _stable_unsubscribe_now(now: datetime) -> datetime:
    """End of the current 24h UTC bucket.

    `create_token` adds TOKEN_TTL (7 days) to this instant, so remaining
    life is always in [7d, 8d) from the real send time, and the token
    (hence html_body / Idempotency-Key) is identical for any two sends
    in the same bucket.
    """
    window = int(_RESEND_IDEMPOTENCY_WINDOW.total_seconds())
    epoch = int(now.timestamp())
    bucket_start = epoch - (epoch % window)
    return datetime.fromtimestamp(bucket_start + window, tz=UTC)


# Render report Markdown to HTML.
# - html=False escapes any raw HTML in the LLM output (defense against
#   <script>/<img onerror=...> injection if the report is ever viewed in a
#   browser or admin UI; email clients usually strip it but we do not rely on that).
# - enable("table") restores GFM tables, which the commonmark baseline disables.
_md = MarkdownIt("commonmark", {"html": False}).enable("table")

# Single source of truth for per-tag CSS, keyed by tag name — used BOTH to
# generate the <head><style> block below AND to stamp inline `style="..."`
# attributes via _inline_body_styles. Previously these were two hand-copied
# CSS strings that had already drifted (PR #117 Grok review) — generating the
# <style> block from this dict makes drift impossible.
_TAG_STYLES: dict[str, str] = {
    "h1": "font-size:1.45em;color:#111;border-bottom:2px solid #e8e8e8;padding-bottom:8px;margin:0 0 0.5em;",
    "h2": "font-size:1.15em;color:#222;margin-top:2em;border-bottom:1px solid #ebebeb;padding-bottom:4px;",
    "h3": "font-size:1.0em;color:#333;margin-top:1.4em;",
    "table": "border-collapse:collapse;width:100%;margin:1em 0;font-size:0.88em;",
    "th": "border:1px solid #d8d8d8;padding:6px 10px;text-align:left;vertical-align:top;background:#f5f5f5;font-weight:600;",
    "td": "border:1px solid #d8d8d8;padding:6px 10px;text-align:left;vertical-align:top;",
    "blockquote": "border-left:3px solid #ccc;margin:1em 0;padding:0.4em 1em;color:#555;",
    "code": "background:#f3f3f3;padding:1px 4px;border-radius:3px;font-size:0.88em;",
    "pre": "background:#f3f3f3;padding:12px;border-radius:4px;overflow-x:auto;",
    "p": "margin:0.7em 0;",
    "ul": "padding-left:1.5em;margin:0.7em 0;",
    "ol": "padding-left:1.5em;margin:0.7em 0;",
    "hr": "border:none;border-top:1px solid #e0e0e0;margin:2em 0;",
}

_BODY_STYLE = (
    "margin:0;padding:0;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,"
    "'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;font-size:16px;line-height:1.65;"
    "color:#1a1a1a;"
)

# Even-row zebra fill, painted on td/th cells (not the <tr>) — Word-based
# Outlook often ignores `background` set directly on a table row (PR #117
# Grok review finding). background-color (longhand) plus a bgcolor attribute
# cover older Word builds too. tr:nth-child(even) in the <style> block below
# is kept only as a harmless enhancement for clients that do honor it.
_ZEBRA_CELL_STYLE = "background-color:#fafafa;"
_ZEBRA_CELL_BGCOLOR = "#fafafa"

# The bulletproof wrapper's inner content cell padding. Load-bearing because
# _HTML_TEMPLATE interpolates it directly and tests assert it appears in the
# rendered output — not just a name mentioned in a comment.
_WRAPPER_TD_STYLE = "padding:20px 14px;"


# Inline styles applied by _inline_body_styles carry every per-tag rule; the
# <head><style> block keeps only body and tr:nth-child(even) (#967).
_HTML_TEMPLATE = f"""\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<style>
  body {{ {_BODY_STYLE} }}
  tr:nth-child(even) {{ background: #fafafa; }}
</style>
</head>
<body style="{_BODY_STYLE}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;background:#ffffff;table-layout:fixed;">
<tr>
<td align="center" style="padding:0;">
<table role="presentation" width="720" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:720px;table-layout:fixed;">
<tr>
<td style="{_WRAPPER_TD_STYLE}">
__REPORT_BODY__
</td>
</tr>
</table>
</td>
</tr>
</table>
</body>
</html>
"""


def _stripe_rows(rows: list[Tag]) -> None:
    """Apply even-row zebra fill to each row's td/th cells (not the row
    itself — see _ZEBRA_CELL_STYLE). Appended AFTER the cell's existing
    style, not prepended — CSS resolves same-attribute conflicts by
    last-declaration-wins, so appending is what guarantees the zebra fill
    can't be silently overridden if _TAG_STYLES["td"] ever gains its own
    background (Grok PR #117 round-2 review)."""
    for i, row in enumerate(rows):
        if i % 2 == 1:
            for cell in row.find_all(["td", "th"], recursive=False):
                existing = str(cell.get("style", ""))
                if existing and not existing.endswith(";"):
                    existing += ";"
                cell["style"] = f"{existing}{_ZEBRA_CELL_STYLE}"
                cell["bgcolor"] = _ZEBRA_CELL_BGCOLOR


def _inline_body_styles(body_html: str) -> str:
    """Duplicate the <head><style> rules onto each tag as inline `style=`
    attributes, and inline table-row zebra striping in place of
    `tr:nth-child(even)` — both required for Outlook's Word rendering engine,
    which does not reliably apply <style> blocks or nth-child selectors
    (issue #24)."""
    soup = BeautifulSoup(body_html, "html.parser")

    for tag_name, style in _TAG_STYLES.items():
        for tag in soup.find_all(tag_name):
            existing = tag.get("style", "")
            tag["style"] = f"{style}{existing}"

    for table in soup.find_all("table"):
        row_groups = table.find_all(["thead", "tbody"], recursive=False)
        if row_groups:
            for row_group in row_groups:
                _stripe_rows(row_group.find_all("tr", recursive=False))
        else:
            # No thead/tbody wrapper (e.g. hand-built HTML) — stripe the
            # table's direct <tr> children instead of silently no-op'ing
            # (PR #117 Grok review).
            _stripe_rows(table.find_all("tr", recursive=False))
        wrapper = soup.new_tag("div", style="overflow-x:auto;")
        table.wrap(wrapper)

    return str(soup)


def render_report_body_html(markdown: str) -> str:
    """Render the web fragment with the email path's Markdown rules."""
    # markdown-it lacks typed stubs here; render returns an HTML string.
    return cast(str, _md.render(markdown))


def _render_html(markdown: str) -> str:
    body = _inline_body_styles(_md.render(markdown))
    return _HTML_TEMPLATE.replace("__REPORT_BODY__", body)


def send_report_email(report: Report, session: Session) -> bool:
    """Send *report* by email via Resend.

    Returns True on success (including already-sent and when the user has
    turned off all email sections).
    Returns False on delivery error — never raises.
    """
    # G3: dedup guard
    if report.email_sent_at is not None:
        logger.info(
            "report %s: already sent at %s — skipping",
            report.id,
            report.email_sent_at,
        )
        return True

    if not report.report_md:
        logger.warning("report %s: report_md is empty, cannot send", report.id)
        return False

    settings = get_settings()
    resolved = recipient_email_with_purpose(session, report.user_id)
    if resolved is None:
        # Fail closed, never fall back to ADMIN_EMAIL or any other default:
        # a report we can't resolve a recipient for still belongs to a real
        # user, and sending it anywhere else — even to an address we trust —
        # is still a leak, and one that would read as "delivered" in the
        # logs, permanently masking the identity-resolution bug (Ring 1-B
        # design doc §5.3).
        # Issue #276: since the verification gate, `None` has two distinct
        # meanings. A missing/inactive user row is a bug signal and keeps
        # the original alert; an active user with no verified address is
        # the routine post-gate state and gets its own subject so the bug
        # signal is not diluted. Issue #290: the log matches the alert
        # split — ERROR + the original wording for the bug signal, WARNING
        # with email_skip_reason=no_verified_recipient for the routine
        # case (Ring 1-Email Validation.md §3.6 scheme B). Both stay as
        # email alerts for now (design doc §3.6 — observe real frequency
        # while the user base is small; the second alert downgrading to a
        # log line is a recorded future step, not built yet). The row
        # re-check runs on this exceptional path only, not the hot path.
        user = session.get(User, report.user_id)
        if user is None or user.status != "active":
            logger.error(
                "report %s: could not resolve a recipient for user_id=%s — refusing to send",
                report.id,
                report.user_id,
            )
            send_ops_alert(
                subject="Portfonia: report recipient could not be resolved",
                body=(
                    f"report_id={report.id} user_id={report.user_id} — "
                    "recipient_email_with_purpose() returned None. Report was NOT sent. "
                    "email_sent_at left null; can be resent manually once the "
                    "user's identity resolves."
                ),
                # PR #341 review (issue #61): a status=="success" row with
                # email_sent_at left null is now resendable by a plain
                # generate_report retry, which re-enters this function on
                # every hit — a persistent root cause (e.g. no verified
                # recipient) would otherwise re-alert on every retry.
                # Resend's Idempotency-Key dedups repeats of the same key
                # within 24h; a distinct alert past that window still fires,
                # which is the intended behavior for a condition that has
                # now persisted a full day.
                idempotency_key=f"ops-report-recipient-missing-{report.id}",
                severity="WARNING",
            )
        elif user.email_recipient == "none":
            logger.info(
                "report %s: user_id=%s has content emails paused — "
                "email_skip_reason=recipient_paused, skipping",
                report.id,
                report.user_id,
            )
            return True
        else:
            logger.warning(
                "report %s: user_id=%s is active but has no verified address — "
                "email_skip_reason=no_verified_recipient, refusing to send",
                report.id,
                report.user_id,
            )
            send_ops_alert(
                subject="Portfonia ops: report has no verified recipient",
                body=(
                    f"report_id={report.id} user_id={report.user_id} — user row is "
                    "active but neither email_verified_at nor delivery_email_verified_at "
                    "is set (issue #276 gate), so the generated report was NOT emailed "
                    "(email_sent_at left null; it can be sent from "
                    f"POST /admin/users/{report.user_id}/reports/{report.id}/send "
                    "once an address is verified). Active subscribers without a "
                    "verified address reach this branch on every scheduled report "
                    "(as well as Ops async generate) — escalate only if the user's "
                    "Profile page shows a verified address."
                ),
                # See the sibling alert above (PR #341 review, issue #61) —
                # same repeat-retry rationale.
                idempotency_key=f"ops-report-no-verified-recipient-{report.id}",
                severity="WARNING",
            )
        return False

    recipient, purpose = resolved
    user_row = session.get(User, report.user_id)
    assert user_row is not None
    selected_sections = user_row.email_sections

    if len(selected_sections) == 0:
        logger.info(
            "report %s: user_id=%s has no email sections selected — "
            "email_skip_reason=no_sections_selected, skipping",
            report.id,
            report.user_id,
        )
        return True

    api_key = settings.RESEND_API_KEY.get_secret_value()

    report_date_str = (
        report.report_date.strftime("%Y-%m-%d")
        if report.report_date
        else datetime.now(tz=UTC).strftime("%Y-%m-%d")
    )
    # Resolved via the RECIPIENT's own report language (issue #308), matching
    # the locale report_generator._translate_md actually rendered `report.
    # report_md` in — NOT the global Settings.OUTPUT_LANG default. This used
    # to read OUTPUT_LANG directly (PR #91 review — was hardcoded to
    # zh-Hans before that, regardless of OUTPUT_LANG), on the reasoning that
    # `Report` has no stored per-row output_lang, so OUTPUT_LANG was "close
    # enough" since it never changed between generation and send. Issue
    # #308 broke that premise: the body is now rendered per-user, so a user
    # who picked English would otherwise get an English body with a
    # Chinese subject and unsubscribe footer if the global default were
    # still "zh" (production's real value) — three languages disagreeing
    # in one email. `report_language_for` (app/services/user_scope.py) is
    # the same helper `routers/reports.py`'s generate/regenerate use, so
    # this and those two stay in sync by construction, not by hand.
    recipient_locale = report_language_for(session, report.user_id, settings.OUTPUT_LANG)
    report_title_key = "Portfonia Holdings Briefing"
    glossary = load_i18n_glossary()
    locale = locale_for_output_lang(recipient_locale)
    report_title = (
        glossary.report_glossary[report_title_key][locale]
        if locale in glossary.supported_locales
        else report_title_key
    )
    if recipient_locale == "zh-Hant":
        report_title = to_traditional(report_title)
    subject = f"{report_title} — {report_date_str}"
    unsub_token = create_unsubscribe_token(
        user_id=report.user_id,
        purpose=purpose,
        email=recipient,
        now=_stable_unsubscribe_now(_now_utc()),
    )
    unsub_url = f"{settings.FRONTEND_URL}/unsubscribe?token={unsub_token}"
    footer_copy = _UNSUBSCRIBE_FOOTER_COPY.get(
        recipient_locale, _UNSUBSCRIBE_FOOTER_COPY[_DEFAULT_UNSUBSCRIBE_FOOTER_LOCALE]
    )
    selected_set = set(selected_sections)
    if selected_set == set(SECTION_ORDER):
        html_body = _render_html(
            report.report_md + "\n\n" + footer_copy["html_md"].format(url=unsub_url)
        )
        text_body = report.report_md + "\n\n" + footer_copy["text"].format(url=unsub_url)
    else:
        preamble_span, sections, footer_span, _ = split_report_md(report.report_md)
        kept_spans = [span.strip("\n") for key, _, span, _ in sections if key in selected_set]
        section_copy = _EMAIL_SECTION_COPY.get(
            recipient_locale, _EMAIL_SECTION_COPY[_DEFAULT_UNSUBSCRIBE_FOOTER_LOCALE]
        )
        full_report_url = f"{settings.FRONTEND_URL}/reports/{report.id}"

        html_parts: list[str] = []
        text_parts: list[str] = []
        if preamble_span.strip():
            preamble_clean = preamble_span.strip("\n")
            html_parts.append(preamble_clean)
            text_parts.append(preamble_clean)
        if kept_spans:
            html_parts.extend(kept_spans)
            text_parts.extend(kept_spans)
        else:
            html_parts.append(section_copy["no_content"])
            text_parts.append(section_copy["no_content"])
        html_parts.append(section_copy["full_report_html_md"].format(url=full_report_url))
        text_parts.append(section_copy["full_report_text"].format(url=full_report_url))
        if footer_span.strip():
            footer_clean = footer_span.strip("\n")
            html_parts.append(footer_clean)
            text_parts.append(footer_clean)
        html_parts.append(footer_copy["html_md"].format(url=unsub_url))
        text_parts.append(footer_copy["text"].format(url=unsub_url))

        html_body = _render_html("\n\n".join(html_parts))
        text_body = "\n\n".join(text_parts)

    payload: dict[str, object] = {
        "from": settings.EMAIL_FROM,
        "to": [recipient],
        "reply_to": settings.EMAIL_REPLY_TO,
        "subject": subject,
        "html": html_body,
        "text": text_body,
        "headers": {
            "List-Unsubscribe": f"<{unsub_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    }

    # Content-addressed idempotency key: a redelivered Celery task or a
    # near-simultaneous manual send for the SAME content reuses this key, so
    # Resend's own dedup suppresses the duplicate. A regenerated report with
    # DIFFERENT content gets a different key, so it can still be delivered —
    # reusing report.id alone made Resend reject the regenerated send with
    # "request body was modified" (409), silently leaving the corrected
    # content unsent while the stale first version sat in the inbox.
    content_hash = hashlib.sha256(html_body.encode("utf-8")).hexdigest()[:16]
    idempotency_key = f"report-{report.id}-{content_hash}"

    try:
        with httpx.Client(timeout=30.0) as client:
            count_external_call("resend")
            resp = client.post(
                _RESEND_SEND_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": idempotency_key,
                },
                json=payload,
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.error(
            "report %s: Resend HTTP %s — %s",
            report.id,
            exc.response.status_code,
            exc.response.text[:400],
        )
        return False
    except Exception:
        logger.exception("report %s: email delivery failed", report.id)
        return False

    # None (not "unknown") when Resend's response is missing an id — issue #45
    # persists this to provider_message_id, and a placeholder string would be
    # indistinguishable from a real id when cross-referencing Resend's dashboard.
    resend_id: str | None = resp.json().get("id")
    sent_at = datetime.now(tz=UTC)

    # Atomic conditional UPDATE: only one concurrent sender can win the
    # WHERE email_sent_at IS NULL predicate. rowcount == 0 means another
    # worker already committed email_sent_at — Resend's Idempotency-Key
    # suppressed the duplicate delivery, so we can safely return True.
    try:
        # session.execute on a DML statement returns CursorResult at runtime;
        # SQLAlchemy stubs type it as Result[Any] and don't narrow for DML.
        result: CursorResult[tuple[()]] = session.execute(  # type: ignore[assignment]
            sa_update(Report)
            .where(Report.id == report.id, Report.email_sent_at.is_(None))
            .values(
                email_sent_at=sent_at,
                report_html=html_body,
                provider_message_id=resend_id,
                # issue #104 requirement #2: the REAL address/purpose this
                # send used, in the SAME atomic write as email_sent_at/
                # provider_message_id — not a second, separately-timed
                # write, and not re-derived later from
                # recipient_email_with_purpose() (which reads the user's
                # *current* address, not what this specific send reached).
                recipient_email=recipient,
                recipient_purpose=purpose,
            )
            .execution_options(synchronize_session=False)
        )
        session.commit()
    except Exception:
        logger.exception(
            "report %s: email delivered (resend_id=%s) but failed to persist email_sent_at",
            report.id,
            resend_id or "unknown",
        )
        session.rollback()
        send_ops_alert(
            subject=f"[Portfonia] email sent but state unconfirmed — report {report.id}",
            body=(
                f"Report {report.id} ({report.report_date}) was delivered by Resend "
                f"(resend_id={resend_id or 'unknown'}) but the follow-up DB commit failed, so "
                f"email_sent_at remains NULL.\n\n"
                f"The dedup guard will NOT fire on the next retry for this report. "
                f"If the report content is regenerated before the next run, a second "
                f"delivery is possible.\n\n"
                f"Action: verify delivery in the Resend dashboard, then manually set "
                f"email_sent_at and provider_message_id (to {resend_id or 'unknown'}) "
                f"on this report row if confirmed."
            ),
            severity="WARNING",
        )
        return False

    if result.rowcount == 0:
        logger.info(
            "report %s: concurrent send dedup — email_sent_at already committed by another sender",
            report.id,
        )
        return True

    # Reflect the committed state back onto the in-memory object so the G3
    # check fires correctly for any subsequent call in the same process.
    report.email_sent_at = sent_at
    report.report_html = html_body
    report.provider_message_id = resend_id
    report.recipient_email = recipient
    report.recipient_purpose = purpose

    logger.info(
        "report %s: email delivered to %s (subject: %s, resend_id: %s)",
        report.id,
        recipient,
        subject,
        resend_id or "unknown",
    )

    if resend_id is not None:
        # issue #104: schedule the same delivery-status poll pattern
        # create_verification uses for email_verifications — lazy import to
        # avoid a module-level cycle (report_delivery_tasks imports this
        # module's send_ops_alert, lazily, for the same reason). Only the
        # winning branch above reaches here, so a concurrent dedup'd sender
        # never double-schedules. Best-effort: a broker outage here must
        # not turn an otherwise-successful send into a misleading error —
        # the email is already delivered and persisted; a missed poll just
        # means an eventual bounce/complaint won't be auto-detected.
        from app.tasks.email_verification_tasks import POLL_DELAY_SECONDS
        from app.tasks.report_delivery_tasks import poll_report_delivery

        try:
            poll_report_delivery.apply_async(args=[str(report.id)], countdown=POLL_DELAY_SECONDS)
        except Exception:
            logger.exception("report %s: failed to schedule delivery-status poll", report.id)

    return True


# Locale-keyed footer for the report-email unsubscribe link (issue #257).
# Keyed by stored report language (`en`/`zh`/`zh-Hant`, issue #583), the same
# bare-code convention as `_VERIFICATION_EMAIL_COPY` below — OUTPUT_LANG, not
# the frontend BCP-47 tags. The HTML variant is markdown so `_render_html`
# turns it into a real <a href> in the footer; the text variant is the same
# URL as a plain line. Disclaimer/glossary copy already lives in
# `report.report_md` (assembled by report_sections._build_footer) and is
# therefore present in the text alternative without a second injection.
# issue #289: expanded from "revoke verification" one-liners to explain what
# the report is, that it was delivered per the user's own configured
# settings, and what the link does to future delivery. Register is plain
# "unsubscribe", kept consistent with the /unsubscribe page (issue #289 item
# 2); this footer names Portfonia because it is a Portfonia report email
# (Ring 1-Email Validation.md, 2026-08-31 section).
_UNSUBSCRIBE_FOOTER_COPY: dict[str, dict[str, str]] = {
    "en": {
        "html_md": (
            "This report was delivered by Portfonia to the address you configured, "
            "based on the information you provided. You can "
            "[unsubscribe this address]({url}) to stop receiving reports here."
        ),
        "text": (
            "This report was delivered by Portfonia to the address you configured, "
            "based on the information you provided. You can unsubscribe this address "
            "to stop receiving reports here:\n{url}"
        ),
    },
    "zh": {
        "html_md": (
            "本报告由 Portfonia 根据您提供的信息,递送到您配置的邮箱。"
            "您可以[退订此邮箱]({url}),停止在此接收报告。"
        ),
        "text": (
            "本报告由 Portfonia 根据您提供的信息,递送到您配置的邮箱。"
            "您可以退订此邮箱,停止在此接收报告:\n{url}"
        ),
    },
    "zh-Hant": {
        "html_md": (
            "本報告由 Portfonia 根據您提供的資訊,寄送至您設定的電子信箱。"
            "您可以[退訂此信箱]({url}),停止在此接收報告。"
        ),
        "text": (
            "本報告由 Portfonia 根據您提供的資訊,寄送至您設定的電子信箱。"
            "您可以退訂此信箱,停止在此接收報告:\n{url}"
        ),
    },
}
_DEFAULT_UNSUBSCRIBE_FOOTER_LOCALE = "en"


_EMAIL_SECTION_COPY: dict[str, dict[str, str]] = {
    "en": {
        "full_report_html_md": (
            "You chose to receive only some sections by email. "
            "[Read the full report]({url}) on the website."
        ),
        "full_report_text": (
            "You chose to receive only some sections by email. "
            "Read the full report on the website:\n{url}"
        ),
        "no_content": "The sections you chose have no content in this report.",
    },
    "zh": {
        "full_report_html_md": "您选择了只在邮件中接收部分板块。[在网站上查看完整报告]({url})。",
        "full_report_text": "您选择了只在邮件中接收部分板块。在网站上查看完整报告：\n{url}",  # noqa: RUF001
        "no_content": "您选择的板块本期没有内容。",
    },
    "zh-Hant": {
        "full_report_html_md": "您選擇了只在郵件中接收部分區塊。[在網站上查看完整報告]({url})。",
        "full_report_text": "您選擇了只在郵件中接收部分區塊。在網站上查看完整報告：\n{url}",  # noqa: RUF001
        "no_content": "您選擇的區塊本期沒有內容。",
    },
}


# Locale-keyed copy for the verification email (issue #260, review round 2)
# — the original version hardcoded English, violating this repo's mandatory
# "in-product strings are i18n-keyed" policy). Deliberately NOT the frontend
# next-intl catalog (browser-only, unreachable from this backend module) and
# NOT i18n_glossary.yml (built for large LLM-generated report bodies, not a
# two-line transactional email). Keys are bare locale codes matching
# `users.locale`/`OUTPUT_LANG`'s existing convention (`en`/`zh`/`zh-Hant`), not the
# frontend UI catalog's BCP-47 `zh-Hans` tag (issue #584).
_VERIFICATION_EMAIL_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Verify your email — Portfonia",
        "body": (
            "Click the link below to verify this email address for Portfonia:\n\n"
            "{url}\n\n"
            "If you didn't request this, you can ignore this email."
        ),
        "credits_sentence": (
            "\n\nAfter you confirm, {credits} complimentary credits are added to your account."
        ),
        "agent_subject": "Your Portfonia charts are ready to open",
        "agent_body_with_credits": (
            "An AI agent acting for you created a Portfonia account for this email address.\n\n"
            "Open the link below to confirm the address and choose a password. "
            "{credits} complimentary credits are then added to your account:\n\n"
            "{url}\n\n"
            "You can see your allocation charts right away. Performance charts appear "
            "after the first daily snapshot (8:30 PM ET), and risk charts once 10 trading "
            "days of data are available.\n\n"
            "On your phone, you can add Portfonia to your home screen and open it like an "
            "app. Your Portfolio page shows how once you have signed in.\n\n"
            "If this address is not confirmed or stops receiving mail, you may lose access "
            "to the account. If you need help, write to info@portfonia.com from this address.\n\n"
            "If you did not ask for this, ignore this email, or write to info@portfonia.com "
            "to have the account removed."
        ),
        "agent_body_no_credits": (
            "An AI agent acting for you created a Portfonia account for this email address.\n\n"
            "Open the link below to confirm the address and choose a password:\n\n"
            "{url}\n\n"
            "You can see your allocation charts right away. Performance charts appear "
            "after the first daily snapshot (8:30 PM ET), and risk charts once 10 trading "
            "days of data are available.\n\n"
            "On your phone, you can add Portfonia to your home screen and open it like an "
            "app. Your Portfolio page shows how once you have signed in.\n\n"
            "If this address is not confirmed or stops receiving mail, you may lose access "
            "to the account. If you need help, write to info@portfonia.com from this address.\n\n"
            "If you did not ask for this, ignore this email, or write to info@portfonia.com "
            "to have the account removed."
        ),
        "new_account_subject": "Confirm your new account email - Portfonia",
        "new_account_body": (
            "Open the link below to make this address the sign-in email of a Portfonia "
            "account:\n\n"
            "{url}\n\n"
            "If you did not request this, do not open the link. Ignore this email."
        ),
    },
    "zh": {
        "subject": "验证你的邮箱 — Portfonia",
        "body": (
            "点击下面的链接,验证这个邮箱地址是否可以用于 Portfonia:\n\n"
            "{url}\n\n"
            "如果这不是你本人的操作,可以忽略这封邮件。"
        ),
        "credits_sentence": "\n\n确认后，{credits} 个赠送的 credits 将发放到你的账户。",  # noqa: RUF001
        "agent_subject": "你的 Portfonia 图表已准备好",
        "agent_body_with_credits": (
            "受你委托的 AI 智能体为此邮箱地址创建了 Portfonia 账户。\n\n"
            "点击下面的链接确认邮箱并设置密码，{credits} 个赠送的 credits 将随后发放到你的账户：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "资产配置图表现在就能查看。业绩图表在首次每日快照（美东时间 20:30）后显示，风险图表需积累 10 个交易日的数据。\n\n"  # noqa: RUF001
            "在手机上，你可以把 Portfonia 添加到主屏幕，像应用一样打开。登录后，“持仓总览”页面会说明添加方法。\n\n"  # noqa: RUF001
            "如果此邮箱未确认或无法继续接收邮件，你可能会失去账户访问权限。"  # noqa: RUF001
            "如需帮助，请使用此邮箱致信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如果这不是你的操作，请忽略此邮件，或致信 info@portfonia.com 删除该账户。"  # noqa: RUF001
        ),
        "agent_body_no_credits": (
            "受你委托的 AI 智能体为此邮箱地址创建了 Portfonia 账户。\n\n"
            "点击下面的链接确认邮箱并设置密码：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "资产配置图表现在就能查看。业绩图表在首次每日快照（美东时间 20:30）后显示，风险图表需积累 10 个交易日的数据。\n\n"  # noqa: RUF001
            "在手机上，你可以把 Portfonia 添加到主屏幕，像应用一样打开。登录后，“持仓总览”页面会说明添加方法。\n\n"  # noqa: RUF001
            "如果此邮箱未确认或无法继续接收邮件，你可能会失去账户访问权限。"  # noqa: RUF001
            "如需帮助，请使用此邮箱致信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如果这不是你的操作，请忽略此邮件，或致信 info@portfonia.com 删除该账户。"  # noqa: RUF001
        ),
        "new_account_subject": "确认新的账户邮箱 - Portfonia",
        "new_account_body": (
            "打开下面的链接，将此邮箱设为一个 Portfonia 账户的登录邮箱：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "如果这不是你本人的操作，请不要打开链接，忽略这封邮件即可。"  # noqa: RUF001
        ),
    },
    "zh-Hant": {
        "subject": "驗證您的電子信箱 — Portfonia",
        "body": (
            "點擊下方連結,驗證此電子郵件地址是否可以用於 Portfonia:\n\n"
            "{url}\n\n"
            "如果這不是您本人的操作,可以忽略這封電子郵件。"
        ),
        "credits_sentence": "\n\n確認後，{credits} 個贈送的 credits 將發放至您的帳戶。",  # noqa: RUF001
        "agent_subject": "您的 Portfonia 圖表已準備就緒",
        "agent_body_with_credits": (
            "受您委託的 AI 智能體為此電子郵件地址建立了 Portfonia 帳戶。\n\n"
            "點擊下方連結確認信箱並設定密碼，{credits} 個贈送的 credits 將隨後發放至您的帳戶：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "您現在即可查看資產配置圖表。績效圖表會在首次每日快照（美東時間 20:30）後顯示，風險圖表需累積 10 個交易日的資料。\n\n"  # noqa: RUF001
            "在手機上，您可以把 Portfonia 加入主畫面，像應用程式一樣開啟。登入後，「持倉總覽」頁面會說明加入方法。\n\n"  # noqa: RUF001
            "如果此信箱未確認或無法繼續接收郵件，您可能會失去帳戶存取權限。"  # noqa: RUF001
            "如需協助，請使用此信箱來信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如果這不是您的操作，請忽略此郵件，或來信 info@portfonia.com 刪除該帳戶。"  # noqa: RUF001
        ),
        "agent_body_no_credits": (
            "受您委託的 AI 智能體為此電子郵件地址建立了 Portfonia 帳戶。\n\n"
            "點擊下方連結確認信箱並設定密碼：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "您現在即可查看資產配置圖表。績效圖表會在首次每日快照（美東時間 20:30）後顯示，風險圖表需累積 10 個交易日的資料。\n\n"  # noqa: RUF001
            "在手機上，您可以把 Portfonia 加入主畫面，像應用程式一樣開啟。登入後，「持倉總覽」頁面會說明加入方法。\n\n"  # noqa: RUF001
            "如果此信箱未確認或無法繼續接收郵件，您可能會失去帳戶存取權限。"  # noqa: RUF001
            "如需協助，請使用此信箱來信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如果這不是您的操作，請忽略此郵件，或來信 info@portfonia.com 刪除該帳戶。"  # noqa: RUF001
        ),
        "new_account_subject": "確認新的帳戶電子郵件 - Portfonia",
        "new_account_body": (
            "開啟下面的連結，將此信箱設為一個 Portfonia 帳戶的登入電子郵件：\n\n"  # noqa: RUF001
            "{url}\n\n"
            "如果這不是你本人的操作，請不要開啟連結，忽略這封郵件即可。"  # noqa: RUF001
        ),
    },
}
_DEFAULT_VERIFICATION_EMAIL_LOCALE = "en"


def send_verification_email(
    email: str,
    token: str,
    *,
    locale: str = "en",
    variant: Literal[
        "default",
        "account_email_password_set",
        "account_email_no_password",
        "new_account_email",
    ] = "default",
    grant_credits: Decimal | None = None,
) -> str | None:
    """Send an email-verification link (issue #260). Returns Resend's
    delivery id on success (stored as EmailVerification.provider_message_id,
    the poll target for design doc §3.3 step 6), or None on failure — never
    raises; the caller (create_verification) does not touch the DB until
    this returns a real id (review, PR #261 round 2 — see that function's
    docstring for why the ordering changed from an earlier version).
    """
    settings = get_settings()
    lang = locale if locale in _VERIFICATION_EMAIL_COPY else _DEFAULT_VERIFICATION_EMAIL_LOCALE
    verify_url = f"{settings.FRONTEND_URL}/verify-email?token={token}&lang={lang}"
    copy = _VERIFICATION_EMAIL_COPY[lang]
    has_credits = grant_credits is not None and grant_credits > 0
    credits_str = f"{grant_credits:.2f}" if has_credits else ""
    if variant == "new_account_email":
        subject = copy["new_account_subject"]
        text_body = copy["new_account_body"].format(url=verify_url)
    elif variant == "account_email_no_password":
        subject = copy["agent_subject"]
        body_key = "agent_body_with_credits" if has_credits else "agent_body_no_credits"
        text_body = copy[body_key].format(url=verify_url, credits=credits_str)
    else:
        subject = copy["subject"]
        text_body = copy["body"].format(url=verify_url)
        if variant == "account_email_password_set" and has_credits:
            text_body += copy["credits_sentence"].format(credits=credits_str)
    payload: dict[str, object] = {
        "from": settings.EMAIL_FROM,
        "to": [email],
        "subject": subject,
        "text": text_body,
    }
    headers: dict[str, str] = {
        "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
        "Content-Type": "application/json",
    }
    try:
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            resp = client.post(_RESEND_SEND_URL, headers=headers, json=payload)
            resp.raise_for_status()
        resend_id = resp.json().get("id")
        if not isinstance(resend_id, str):
            # 2xx from Resend but no usable id — the email is almost
            # certainly in flight (Resend accepted the request), yet the
            # caller (create_verification) will treat this the same as a
            # genuine send failure: 502, "no local data was touched, retry".
            # A naive retry then sends a SECOND email. Log loudly so an
            # investigating operator sees the same warning the sibling
            # commit-failure path gives (round-4 review finding) — no
            # status-code change, this is diagnostic only.
            logger.error(
                "verification email to %s: Resend returned 2xx with no usable id (%r) — "
                "email likely sent, but the link cannot be tracked or a retry may double-send",
                email,
                resend_id,
            )
            return None
        logger.info("verification email sent to %s (resend_id=%s)", email, resend_id)
        return resend_id
    except Exception:
        logger.exception("verification email delivery failed for %s", email)
        return None


def send_ops_alert(
    subject: str,
    body: str,
    idempotency_key: str | None = None,
    severity: Literal["INFO", "WARNING", "ALERT"] = "ALERT",
) -> bool:
    """Send a plain-text ops alert to the admin email via Resend.

    Used for failure/needs_review notifications. Never raises — returns True
    on delivery success, False on any error, so callers can gate durable
    dedup state on confirmed delivery (issue #298 review: a failed send must
    not suppress a later retry for the same condition).

    Pass idempotency_key to suppress duplicate alerts across Celery retries of
    the same task. Resend will accept the first delivery and discard subsequent
    requests with the same key within 24 hours.

    severity (issue #479) is a subject/body label only — default ALERT keeps
    unreviewed call sites looking urgent. It does not change routing or
    idempotency.
    """
    settings = get_settings()
    api_key = settings.RESEND_API_KEY.get_secret_value()
    tagged_subject = f"[{severity}] {subject}"
    tagged_body = f"Severity: {severity}\n\n{body}"
    payload: dict[str, object] = {
        "from": settings.EMAIL_FROM,
        "to": [settings.ADMIN_EMAIL],
        "subject": tagged_subject,
        "text": tagged_body,
    }
    headers: dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    try:
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            resp = client.post(
                _RESEND_SEND_URL,
                headers=headers,
                json=payload,
            )
            resp.raise_for_status()
        logger.info("ops alert sent to %s: %s", settings.ADMIN_EMAIL, tagged_subject)
        return True
    except Exception:
        logger.exception("ops alert delivery failed: %s", tagged_subject)
        return False


# ---------------------------------------------------------------------------
# Portfolio overview email (issue #202) — explicit "Send holdings overview"
# button on /portfolio, NOT a formal report: no `reports` row, no LLM call,
# no `_scan_forbidden_output` (nothing LLM-generated to scan). Stored locale
# keys matching `users.locale`/`OUTPUT_LANG`'s convention (not the frontend
# catalog's BCP-47 tags) — same shape as `_VERIFICATION_EMAIL_COPY` above.
# Table headers/labels live here rather than reusing report_sections.
# _build_section1: that function's headers are hardcoded English, translated
# only by the full report's LLM pass (report_generator._translate_md) — which
# this lightweight email deliberately skips, so its own headers must already
# be locale-correct. Glossary-derived text and `_build_footer` are converted
# to Traditional for `zh-Hant`; fixed copy is hand-authored (issue #584).
# The footer otherwise uses this user's own `locale` (issue #350 item 3:
# the footer renders in one language only, matching the report body's own output_lang instead of
# always emitting both English and zh-Hans regardless of the recipient's
# actual language).
_PORTFOLIO_OVERVIEW_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia: your holdings overview",
        "intro": "Here is a snapshot of your current holdings, as of the prices Portfonia has captured so far.",
        "col_holding": "Holding",
        "col_currency": "Currency",
        "col_value": "Value",
        "col_pct": "% Portfolio",
        "col_custodian": "Custodian",
        "col_asset_class": "Asset Class",
        "price_pending": "price pending",
        "total_label": "Portfolio total",
        "priced_note": "{priced} of {n} holdings priced; {pending} pending",
        "next_report_label": "Your next scheduled analytical report is expected around",
    },
    "zh": {
        "subject": "Portfonia: 您的持仓总览",
        "intro": "以下是您当前持仓的快照,价格取自 Portfonia 目前已抓取到的最新数据。",
        "col_holding": "持仓",
        "col_currency": "币种",
        "col_value": "市值",
        "col_pct": "占比",
        "col_custodian": "持仓机构",
        "col_asset_class": "资产类别",
        "price_pending": "价格待更新",
        "total_label": "持仓总值",
        "priced_note": "{n} 项持仓中 {priced} 项已定价,{pending} 项待更新",
        "next_report_label": "您的下一份定期分析报告预计将在此时间前后送达:",
    },
    "zh-Hant": {
        "subject": "Portfonia: 您的持倉總覽",
        "intro": "以下是您目前持倉的快照,價格取自 Portfonia 目前已擷取的最新資料。",
        "col_holding": "持倉",
        "col_currency": "幣別",
        "col_value": "市值",
        "col_pct": "佔比",
        "col_custodian": "持倉機構",
        "col_asset_class": "資產類別",
        "price_pending": "價格待更新",
        "total_label": "持倉總值",
        "priced_note": "{n} 項持倉中 {priced} 項已定價,{pending} 項待更新",
        "next_report_label": "您的下一份定期分析報告預計將在此時間前後送達:",
    },
}
_DEFAULT_PORTFOLIO_OVERVIEW_LOCALE = "en"


def _overview_glossary_text(text: str, locale: str) -> str:
    """Convert only glossary-derived overview text for Traditional recipients."""
    return to_traditional(text) if locale == "zh-Hant" else text


def _glossary_term(key: str, locale: str) -> str:
    """EN key, or its zh-Hans translation from `report_glossary` — the EN key
    itself already IS the English rendering (report_glossary only stores the
    non-English target locale per entry, unlike `templates` which stores both).
    """
    glossary = load_i18n_glossary()
    target = locale_for_output_lang(locale)
    if target in glossary.supported_locales and key in glossary.report_glossary:
        return _overview_glossary_text(glossary.report_glossary[key][target], locale)
    return key


def _build_portfolio_overview_markdown(
    snapshot: PortfolioSnapshot, locale: str, next_report_at: datetime | None
) -> str:
    copy = _PORTFOLIO_OVERVIEW_COPY.get(
        locale, _PORTFOLIO_OVERVIEW_COPY[_DEFAULT_PORTFOLIO_OVERVIEW_LOCALE]
    )
    lines: list[str] = [
        copy["intro"],
        "",
        f"| {copy['col_holding']} | {copy['col_currency']} | {copy['col_value']} "
        f"| {copy['col_pct']} | {copy['col_custodian']} | {copy['col_asset_class']} |",
        "|---|---|---|---|---|---|",
    ]
    holdings = sorted(
        snapshot.holdings, key=lambda h: h.position if h.position is not None else 1_000_000
    )
    priced = 0
    for h in holdings:
        identifier = h.ticker or h.fund_code
        name_col = h.name + (f" ({identifier})" if identifier else "")
        if h.market_value_base is None:
            val_cell = copy["price_pending"]
            pct_cell = copy["price_pending"]
        else:
            priced += 1
            ratio = h.market_value_base / snapshot.total_base if snapshot.total_base > 0 else 0
            # base_currency, from market_value_base — matches the % column
            # and the total line, and the /portfolio dashboard's own value
            # column (review 5100733033 blocker: this previously rendered
            # h.currency/h.market_value, the holding's OWN currency, which
            # can't be summed to a base_currency total and silently ignored
            # the page's currently-selected base_currency).
            val_cell = f"{snapshot.base_currency} {h.market_value_base:,.2f}"
            pct_cell = f"{ratio:.1%}"
        asset_class = _glossary_term(h.asset_class, locale) if h.asset_class else "—"
        lines.append(
            f"| {name_col} | {h.currency} | {val_cell} | {pct_cell} "
            f"| {h.broker or '—'} | {asset_class} |"
        )

    n = len(holdings)
    pending = n - priced
    note = copy["priced_note"].format(priced=priced, n=n, pending=pending)
    lines += [
        "",
        f"**{copy['total_label']}:** {snapshot.base_currency} {snapshot.total_base:,.2f}  ({note})",
    ]
    if next_report_at is not None:
        lines += [
            "",
            f"**{copy['next_report_label']}** {next_report_at.strftime('%Y-%m-%d %H:%M %Z')}",
        ]
    return "\n".join(lines)


def send_portfolio_overview_email(session: Session, user_id: UUID, base_currency: str) -> bool:
    """Send the explicit "Send holdings overview" email (issue #202).

    Not a formal report: no `reports` row is created or touched, and
    `user_watermark()`/`period_start`/`period_end` are never read. Caller
    (the Celery task dispatched from `POST /portfolio/send-overview`) is
    responsible for the 15-minute cooldown gate — this function always
    sends when called. Returns True on success, False on any failure —
    never raises, matching `send_report_email`'s contract.
    """
    resolved = recipient_email_with_purpose(session, user_id)
    if resolved is None:
        user = session.get(User, user_id)
        if user is None or user.status != "active":
            logger.error(
                "portfolio overview: could not resolve a recipient for user_id=%s — refusing to send",
                user_id,
            )
            send_ops_alert(
                subject="Portfonia: portfolio overview recipient could not be resolved",
                body=f"user_id={user_id} — recipient_email_with_purpose() returned None. Not sent.",
                severity="WARNING",
            )
        elif user.email_recipient == "none":
            logger.info(
                "portfolio overview: user_id=%s has content emails paused — "
                "email_skip_reason=recipient_paused, skipping",
                user_id,
            )
        else:
            logger.warning(
                "portfolio overview: user_id=%s is active but has no verified address — "
                "email_skip_reason=no_verified_recipient, refusing to send",
                user_id,
            )
            send_ops_alert(
                subject="Portfonia ops: portfolio overview has no verified recipient",
                body=(
                    f"user_id={user_id} — user row is active but neither email_verified_at "
                    "nor delivery_email_verified_at is set. The requested overview email "
                    "was NOT sent."
                ),
                severity="WARNING",
            )
        return False

    recipient, _purpose = resolved
    settings = get_settings()
    api_key = settings.RESEND_API_KEY.get_secret_value()

    user = session.get(User, user_id)
    assert user is not None  # resolved above via the same row
    copy = _PORTFOLIO_OVERVIEW_COPY.get(
        user.locale, _PORTFOLIO_OVERVIEW_COPY[_DEFAULT_PORTFOLIO_OVERVIEW_LOCALE]
    )

    snapshot = compute_portfolio(session, user_id=user_id, base_currency=base_currency)
    next_report_at = (
        None
        if user.report_cadence == "none"
        else next_occurrence_for_cadence(user.report_cadence, datetime.now(tz=ET))
    )
    body_md = _build_portfolio_overview_markdown(snapshot, user.locale, next_report_at)
    footer_md = _build_footer(
        {
            "base_currency": snapshot.base_currency,
            "fx_rates_as_of": {k: v.isoformat() for k, v in snapshot.fx_rates_as_of.items()},
        },
        "zh" if user.locale == "zh-Hant" else user.locale,
    )
    footer_md = _overview_glossary_text(footer_md, user.locale)
    full_md = body_md + footer_md

    html_body = _render_html(full_md)
    text_body = full_md

    payload: dict[str, object] = {
        "from": settings.EMAIL_FROM,
        "to": [recipient],
        "reply_to": settings.EMAIL_REPLY_TO,
        "subject": copy["subject"],
        "html": html_body,
        "text": text_body,
    }

    # Deliberately no Idempotency-Key: this is an explicit, user-clicked send
    # (issue #202) — every click that clears the 15-minute cooldown is a
    # distinct, wanted send, unlike a report's regenerate-safety concern.
    try:
        with httpx.Client(timeout=30.0) as client:
            count_external_call("resend")
            resp = client.post(
                _RESEND_SEND_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.error(
            "portfolio overview: user_id=%s Resend HTTP %s — %s",
            user_id,
            exc.response.status_code,
            exc.response.text[:400],
        )
        return False
    except Exception:
        logger.exception("portfolio overview: user_id=%s email delivery failed", user_id)
        return False

    logger.info("portfolio overview: sent to user_id=%s", user_id)
    return True


_SUBSCRIPTION_NOTICE_COPY: dict[str, dict[str, str]] = {
    "en": {
        "jade": "Jade",
        "weekly": "Weekly",
        "daily": "Daily",
        "mwf": "Mon/Wed/Fri",
        "low_balance_subject": "Portfonia - your credit balance will not cover the next renewal",
        "low_balance_body": "Your {plan} subscription is paid through {expires_on}. The next fee is {fee} credits and your balance is {balance} credits. Top up on your Profile page to keep your briefings coming: {profile_url}",
        "expired_subject": "Portfonia - your subscription has ended",
        "expired_body": "Your {plan} subscription ended on {expires_on}. It could not be renewed because your balance of {balance} credits does not cover the fee of {fee} credits. Scheduled briefings and subscription features have stopped. Top up on your Profile page and the subscription resumes on your next report day: {profile_url}",
    },
    "zh": {
        "jade": "\u6da6\u7389",
        "weekly": "每周",
        "daily": "每日",
        "mwf": "隔日",
        "low_balance_subject": "Portfonia - 您的积分余额不足以支付下次续费",
        "low_balance_body": "您的{plan}订阅已付费至 {expires_on}。下次费用为 {fee} 积分，您的余额为 {balance} 积分。请在个人中心页面充值，以继续接收简报：{profile_url}",  # noqa: RUF001
        "expired_subject": "Portfonia - 您的订阅已到期",
        "expired_body": "您的{plan}订阅已于 {expires_on} 到期。由于您的 {balance} 积分余额不足以支付 {fee} 积分费用，订阅未能续费。定时简报和订阅功能已停止。请在个人中心页面充值，订阅将在您的下一个报告日恢复：{profile_url}",  # noqa: RUF001
    },
    "zh-Hant": {
        "jade": "\u6f64\u7389",
        "weekly": "每週",
        "daily": "每日",
        "mwf": "隔日",
        "low_balance_subject": "Portfonia - 您的點數餘額不足以支付下次續費",
        "low_balance_body": "您的{plan}訂閱已付費至 {expires_on}。下次費用為 {fee} 點數，您的餘額為 {balance} 點數。請在個人中心頁面儲值，以繼續接收簡報：{profile_url}",  # noqa: RUF001
        "expired_subject": "Portfonia - 您的訂閱已到期",
        "expired_body": "您的{plan}訂閱已於 {expires_on} 到期。由於您的 {balance} 點數餘額不足以支付 {fee} 點數費用，訂閱未能續費。定時簡報和訂閱功能已停止。請在個人中心頁面儲值，訂閱將在您的下一個報告日恢復：{profile_url}",  # noqa: RUF001
    },
}


def send_subscription_notice(
    email: str,
    kind: str,
    *,
    locale: str,
    plan: str,
    expires_on: date,
    fee: Decimal,
    balance: Decimal,
) -> str | None:
    """Send a transactional subscription notice; provider failure never raises."""
    try:
        settings = get_settings()
        copy = _SUBSCRIPTION_NOTICE_COPY.get(locale, _SUBSCRIPTION_NOTICE_COPY["en"])
        payload: dict[str, object] = {
            "from": settings.EMAIL_FROM,
            "to": [email],
            "subject": copy[f"{kind}_subject"],
            "text": copy[f"{kind}_body"].format(
                plan=copy[plan],
                expires_on=expires_on.isoformat(),
                fee=f"{fee:.2f}",
                balance=f"{balance:.2f}",
                profile_url=f"{settings.FRONTEND_URL}/profile",
            ),
        }
        headers = {
            "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            resp = client.post(_RESEND_SEND_URL, headers=headers, json=payload)
            resp.raise_for_status()
        message_id = resp.json().get("id")
        if not isinstance(message_id, str):
            logger.error("Subscription notice to %s returned no usable provider id", email)
            return None
        return message_id
    except Exception:
        logger.exception("Subscription notice delivery failed for %s", email)
        return None


_API_ACCESS_NOTICE_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia - your holding data was read through the API",
        "body": "Your current holdings, holding change history, holding snapshots or Jade risk results were read today through a Portfonia API token. If you asked your AI agent to do this, no action is needed. If you did not, open this link to revoke all of your API tokens immediately and stop further access:\n\n{revoke_url}\n\nThis link revokes every API token on your account at once, including tokens used by other agents. Create new tokens afterwards for any agents you still want to run.",
    },
    "zh": {
        "subject": "Portfonia - 您的持仓数据已通过 API 读取",
        "body": "今天有人通过 Portfonia API token 读取了您的当前持仓、持仓变更记录、持仓快照或 Jade 风险结果。如果这是您让 AI智能体进行的操作，无需采取任何行动。如果不是，请打开以下链接，立即吊销您的全部 API token，阻止进一步访问：\n\n{revoke_url}\n\n此链接会一次吊销您账户中的全部 API token，包括其他智能体使用的 token。对于您仍希望继续运行的智能体，之后需要创建新 token。",  # noqa: RUF001
    },
    "zh-Hant": {
        "subject": "Portfonia - 您的持倉資料已透過 API 讀取",
        "body": "今天有人透過 Portfonia API token 讀取了您的目前持倉、持倉變更記錄、持倉快照或 Jade 風險結果。如果這是您請 AI 智能體進行的操作，無需採取任何行動。如果不是，請開啟以下連結，立即撤銷您的全部 API token，阻止進一步存取：\n\n{revoke_url}\n\n此連結會一次撤銷您帳戶中的全部 API token，包括其他智能體使用的 token。對於您仍希望繼續執行的智能體，之後需要建立新 token。",  # noqa: RUF001
    },
}


def _send_api_data_notice(
    email: str,
    revoke_url: str,
    locale: str,
    copies: dict[str, dict[str, str]],
    *,
    body: str | None = None,
) -> bool:
    """Send the metadata-only notice; never include holding values or API tokens."""
    try:
        settings = get_settings()
        copy = copies.get(locale, copies["en"])
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            response = client.post(
                _RESEND_SEND_URL,
                headers={"Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}"},
                json={
                    "from": settings.EMAIL_FROM,
                    "to": [email],
                    "reply_to": settings.EMAIL_REPLY_TO,
                    "subject": copy["subject"],
                    "text": body
                    if body is not None
                    else copy["body"].format(revoke_url=revoke_url),
                },
            )
            response.raise_for_status()
        return True
    except Exception as exc:
        # Type and HTTP status only: the exception text can carry the address.
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        logger.warning(
            "API access notice delivery attempt failed: %s%s",
            type(exc).__name__,
            f" status={status}" if status is not None else "",
        )
        return False


_API_MODIFICATION_NOTICE_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia - a holdings write was made through the API",
        "body": "A holdings write request was made today through a Portfonia API token. If you asked your agent to do this, no action is needed. Otherwise, revoke all your API tokens to stop future access:\n\n{revoke_url}\n\nRevocation does not undo changes already saved; check your holdings in the browser. This link revokes every API token on your account at once, including tokens used by other agents. Create new tokens afterwards for any agents you still want to run.",
    },
    "zh": {
        "subject": "Portfonia - 已通过 API 执行持仓写入请求",
        "body": "今天通过 Portfonia API token 执行了一次持仓写入请求。如果这是您让智能体进行的操作，无需采取行动。否则，请打开以下链接吊销全部 API token，阻止今后的访问：\n\n{revoke_url}\n\n吊销不会撤销已保存的修改，请在网页中检查持仓。此链接会一次吊销您账户中的全部 API token，包括其他智能体使用的 token。对于您仍希望继续运行的智能体，之后需要创建新 token。",  # noqa: RUF001
    },
    "zh-Hant": {
        "subject": "Portfonia - 已透過 API 執行持倉寫入請求",
        "body": "今天透過 Portfonia API token 執行了一次持倉寫入請求。如果這是您請智能體進行的操作，無需採取行動。否則，請開啟以下連結撤銷全部 API token，阻止今後的存取：\n\n{revoke_url}\n\n撤銷不會撤銷已儲存的修改，請在網頁中檢查持倉。此連結會一次撤銷您帳戶中的全部 API token，包括其他智能體使用的 token。對於您仍希望繼續執行的智能體，之後需要建立新 token。",  # noqa: RUF001
    },
}


def send_api_access_notice(email: str, revoke_url: str, *, locale: str = "en") -> bool:
    return _send_api_data_notice(email, revoke_url, locale, _API_ACCESS_NOTICE_COPY)


def send_api_modification_notice(email: str, revoke_url: str, *, locale: str = "en") -> bool:
    return _send_api_data_notice(email, revoke_url, locale, _API_MODIFICATION_NOTICE_COPY)


_EMAIL_RECIPIENT_NOTICE_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia - your receiving email address changed",
        "body": (
            "Your Portfonia receiving email address was changed to {new_recipient} at "
            "{changed_at_et}.\n\n"
            "If you made this change, no action is needed. Otherwise, change it back on "
            "your Profile page (https://portfonia.com/profile) and revoke all your API "
            "tokens using this link:\n\n"
            "{revoke_url}\n\n"
            "This link revokes every API token on your account at once, including tokens "
            "used by other agents. Create new tokens afterwards for any agents you still "
            "want to run."
        ),
    },
    "zh": {
        "subject": "Portfonia - 您的收信邮箱已变更",
        "body": (
            "您的 Portfonia 收信邮箱已于 {changed_at_et} 变更为 {new_recipient}。\n\n"
            "如果这是您本人的操作，无需采取行动。否则，请前往个人中心（https://portfonia.com/profile）"  # noqa: RUF001
            "改回收信邮箱，并打开以下链接吊销您的全部 API token：\n\n"  # noqa: RUF001
            "{revoke_url}\n\n"
            "此链接会一次吊销您账户中的全部 API token，包括其他智能体使用的 token。对于您仍希望继续运行的智能体，之后需要创建新 token。"  # noqa: RUF001
        ),
    },
    "zh-Hant": {
        "subject": "Portfonia - 您的收信電子郵件已變更",
        "body": (
            "您的 Portfonia 收信電子郵件已於 {changed_at_et} 變更為 {new_recipient}。\n\n"
            "如果這是您本人的操作，無需採取行動。否則，請前往個人中心（https://portfonia.com/profile）"  # noqa: RUF001
            "改回收信電子郵件，並開啟以下連結撤銷您的全部 API token：\n\n"  # noqa: RUF001
            "{revoke_url}\n\n"
            "此連結會一次撤銷您帳戶中的全部 API token，包括其他智能體使用的 token。對於您仍希望繼續執行的智能體，之後需要建立新 token。"  # noqa: RUF001
        ),
    },
}


def send_email_recipient_notice(
    email: str,
    *,
    new_recipient: str,
    changed_at_et: str,
    revoke_url: str,
    locale: str = "en",
) -> bool:
    copy = _EMAIL_RECIPIENT_NOTICE_COPY.get(locale, _EMAIL_RECIPIENT_NOTICE_COPY["en"])
    body = copy["body"].format(
        new_recipient=new_recipient,
        changed_at_et=changed_at_et,
        revoke_url=revoke_url,
    )
    return _send_api_data_notice(email, revoke_url, locale, {"en": copy, locale: copy}, body=body)


_ACCOUNT_EMAIL_CHANGED_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia - your account email was changed",
        "body": (
            "The sign-in email of your Portfonia account was changed from this address at "
            "{changed_at_et}.\n\n"
            "If you made this change, no action is needed. If you did not, write to "
            "info@portfonia.com from this address right away."
        ),
    },
    "zh": {
        "subject": "Portfonia - 您的账户邮箱已更换",
        "body": (
            "您的 Portfonia 账户的登录邮箱已于 {changed_at_et} 更换，不再是此邮箱。\n\n"  # noqa: RUF001
            "如果这是您本人的操作，无需采取行动。如果不是，请立即用此邮箱写信至 info@portfonia.com。"  # noqa: RUF001
        ),
    },
    "zh-Hant": {
        "subject": "Portfonia - 您的帳戶電子郵件已更換",
        "body": (
            "您的 Portfonia 帳戶的登入電子郵件已於 {changed_at_et} 更換，不再是此信箱。\n\n"  # noqa: RUF001
            "如果這是您本人的操作，無需採取行動。如果不是，請立即用此信箱寫信至 info@portfonia.com。"  # noqa: RUF001
        ),
    },
}


def send_account_email_changed_notice(
    email: str,
    *,
    changed_at_et: str,
    locale: str = "en",
) -> bool:
    copy = _ACCOUNT_EMAIL_CHANGED_COPY.get(locale, _ACCOUNT_EMAIL_CHANGED_COPY["en"])
    body = copy["body"].format(changed_at_et=changed_at_et)
    return _send_api_data_notice(email, "", locale, {"en": copy, locale: copy}, body=body)


_HOLDINGS_CHANGE_ALERT_COPY: dict[str, dict[str, str]] = {
    "en": {
        "subject": "Portfonia - your holdings changed sharply",
        "deletion": "The number of holdings rows fell sharply.",
        "drop": "The total value of your holdings fell sharply.",
        "rise": "The total value of your holdings rose sharply.",
        "time": "Change time: {changed_at_et}.",
        "file": "Source: file upload.",
        "agent": "Source: Agent token {name} ({prefix}).",
        "rows": "Holdings rows: {rows_before} -> {rows_after}.",
        "value": "Total value change: {value_change_pct:+d}%.",
        "history": "Open your change history to review this change and restore holdings to before it:\nhttps://portfonia.com/holdings/changes",
        "revoke": "If you did not authorize this Agent write, revoke all your API tokens to stop future access:",
    },
    "zh": {
        "subject": "Portfonia - 您的持仓发生大幅变动",
        "deletion": "持仓行数大幅减少。",
        "drop": "持仓总价值大幅下降。",
        "rise": "持仓总价值大幅上升。",
        "time": "变更时间：{changed_at_et}。",  # noqa: RUF001
        "file": "来源：文件上传。",  # noqa: RUF001
        "agent": "来源：Agent token {name}（{prefix}）。",  # noqa: RUF001
        "rows": "持仓行数：{rows_before} -> {rows_after}。",  # noqa: RUF001
        "value": "总价值变化：{value_change_pct:+d}%。",  # noqa: RUF001
        "history": "打开持仓变更记录查看此次变更，并可在那里将持仓恢复到此次变更之前：\nhttps://portfonia.com/holdings/changes",  # noqa: RUF001
        "revoke": "如果您未授权此次智能体写入，请吊销全部 API token，阻止今后的访问：",  # noqa: RUF001
    },
    "zh-Hant": {
        "subject": "Portfonia - 您的持倉發生大幅變動",
        "deletion": "持倉列數大幅減少。",
        "drop": "持倉總價值大幅下降。",
        "rise": "持倉總價值大幅上升。",
        "time": "變更時間：{changed_at_et}。",  # noqa: RUF001
        "file": "來源：檔案上傳。",  # noqa: RUF001
        "agent": "來源：Agent token {name}（{prefix}）。",  # noqa: RUF001
        "rows": "持倉列數：{rows_before} -> {rows_after}。",  # noqa: RUF001
        "value": "總價值變化：{value_change_pct:+d}%。",  # noqa: RUF001
        "history": "開啟持倉變更記錄查看此次變更，並可在該處將持倉恢復至此次變更之前：\nhttps://portfonia.com/holdings/changes",  # noqa: RUF001
        "revoke": "如果您未授權此次智能體寫入，請撤銷全部 API token，阻止今後的存取：",  # noqa: RUF001
    },
}


def send_holdings_change_alert(
    email: str,
    *,
    locale: str,
    signals: list[str],
    changed_at_et: str,
    source: str,
    token: tuple[str, str] | None,
    rows_before: int,
    rows_after: int,
    value_change_pct: int | None,
    revoke_url: str | None,
) -> bool:
    """Send counts and percentages with history and Agent-only revocation links."""
    copy = _HOLDINGS_CHANGE_ALERT_COPY.get(locale, _HOLDINGS_CHANGE_ALERT_COPY["en"])
    lines = [copy[signal] for signal in signals]
    lines.append(copy["time"].format(changed_at_et=changed_at_et))
    if source == "agent":
        assert token is not None
        lines.append(copy["agent"].format(name=token[0], prefix=token[1]))
    else:
        lines.append(copy["file"])
    lines.append(copy["rows"].format(rows_before=rows_before, rows_after=rows_after))
    if value_change_pct is not None:
        lines.append(copy["value"].format(value_change_pct=value_change_pct))
    lines.append(copy["history"])
    if source == "agent":
        modification = _API_MODIFICATION_NOTICE_COPY.get(
            locale, _API_MODIFICATION_NOTICE_COPY["en"]
        )
        lines.extend([copy["revoke"], revoke_url or "", modification["body"].split("\n\n")[-1]])
    return _send_api_data_notice(
        email, revoke_url or "", locale, {"en": copy, locale: copy}, body="\n\n".join(lines)
    )


@dataclass(frozen=True)
class NewsFlashInstrumentRef:
    name: str
    identifier: str
    held: bool
    relation: str | None = None
    related_to: str | None = None


@dataclass(frozen=True)
class NewsFlashItem:
    fact: str
    instruments: tuple[NewsFlashInstrumentRef, ...]
    headline: str
    published_et: str


_NEWS_FLASH_COPY: dict[str, dict[str, object]] = {
    "en": {
        "subject": "Portfonia - News Flash",
        "intro": "The latest news collection found developments that may matter to your holdings over the long term.",
        "instruments": "Related holdings: {items}",
        "held": "held",
        "watching": "watching",
        "through": "through {relation} {name}",
        "relations": {
            "supplier": "supplier",
            "customer": "customer",
            "competitor": "competitor",
            "input": "input",
        },
        "headline": "Original headline: {title}",
        "published": "Published: {time} ET",
        "off": (
            "You receive this email because you turned on News Flash. Turn it off in Profile:\n"
            "https://portfonia.com/profile"
        ),
    },
    "zh": {
        "subject": "Portfonia - 新闻快讯",
        "intro": "最近一轮新闻采集发现了以下动态，可能对您的持仓产生长期影响。",  # noqa: RUF001
        "instruments": "相关标的：{items}",  # noqa: RUF001
        "held": "持有",
        "watching": "关注",
        "through": "经由{relation} {name}",
        "relations": {
            "supplier": "供应商",
            "customer": "客户",
            "competitor": "竞争对手",
            "input": "上游投入",
        },
        "headline": "原标题：{title}",  # noqa: RUF001
        "published": "发布时间：{time} ET",  # noqa: RUF001
        "off": (
            "您已开启新闻快讯，因此收到此邮件。可在个人中心关闭：\n"  # noqa: RUF001
            "https://portfonia.com/profile"
        ),
    },
    "zh-Hant": {
        "subject": "Portfonia - 新聞快訊",
        "intro": "最近一輪新聞蒐集發現了以下動態，可能對您的持倉產生長期影響。",  # noqa: RUF001
        "instruments": "相關標的：{items}",  # noqa: RUF001
        "held": "持有",
        "watching": "關注",
        "through": "經由{relation} {name}",
        "relations": {
            "supplier": "供應商",
            "customer": "客戶",
            "competitor": "競爭對手",
            "input": "上游投入",
        },
        "headline": "原標題：{title}",  # noqa: RUF001
        "published": "發布時間：{time} ET",  # noqa: RUF001
        "off": (
            "您已開啟新聞快訊，因此收到此郵件。可在個人中心關閉：\n"  # noqa: RUF001
            "https://portfonia.com/profile"
        ),
    },
}


def send_news_flash(
    email: str,
    *,
    locale: str,
    items: list[NewsFlashItem],
    idempotency_key: str,
) -> bool:
    """Send a plain-text Jade News Flash email via Resend. Never raises."""
    lang = locale if locale in _NEWS_FLASH_COPY else "en"
    copy = _NEWS_FLASH_COPY[lang]
    relations = cast(dict[str, str], copy["relations"])

    def _format_ref(ref: NewsFlashInstrumentRef) -> str:
        status_label = cast(str, copy["held"] if ref.held else copy["watching"])
        label = (
            f"{ref.name} ({ref.identifier})"
            if ref.name and ref.name != ref.identifier
            else ref.identifier
        )
        parts = [label, status_label]
        if ref.relation and ref.related_to:
            rel_word = relations.get(ref.relation, ref.relation)
            parts.append(cast(str, copy["through"]).format(relation=rel_word, name=ref.related_to))
        return ", ".join(parts)

    blocks: list[str] = [cast(str, copy["intro"])]
    for item in items:
        instruments_str = "; ".join(_format_ref(ref) for ref in item.instruments)
        blocks.append(
            "\n".join(
                [
                    item.fact,
                    cast(str, copy["instruments"]).format(items=instruments_str),
                    cast(str, copy["headline"]).format(title=item.headline),
                    cast(str, copy["published"]).format(time=item.published_et),
                ]
            )
        )

    glossary = load_i18n_glossary()
    glossary_locale = locale_for_output_lang("zh" if lang == "zh-Hant" else lang)
    disclaimer = glossary.templates["disclaimer"][glossary_locale]
    if lang == "zh-Hant":
        disclaimer = to_traditional(disclaimer)

    blocks.extend(["---", disclaimer, cast(str, copy["off"])])
    text_body = "\n\n".join(blocks)

    try:
        settings = get_settings()
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            response = client.post(
                _RESEND_SEND_URL,
                headers={
                    "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
                    "Content-Type": "application/json",
                    "Idempotency-Key": idempotency_key,
                },
                json={
                    "from": settings.EMAIL_FROM,
                    "to": [email],
                    "reply_to": settings.EMAIL_REPLY_TO,
                    "subject": cast(str, copy["subject"]),
                    "text": text_body,
                },
            )
            response.raise_for_status()
        return True
    except Exception as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        logger.warning(
            "News Flash delivery attempt failed: %s%s",
            type(exc).__name__,
            f" status={status}" if status is not None else "",
        )
        return False


_ACCOUNT_RETENTION_COPY: dict[str, dict[str, str]] = {
    "en": {
        "warning_subject": "Portfonia - account scheduled for deletion on {deletion_date} ({warning_number}/3)",
        "warning_body": (
            "Your Portfonia account has had no active subscription for more than 135 days and is "
            "scheduled for deletion on {deletion_date} (notice {warning_number} of 3).\n\n"
            "Current balances:\n"
            "- Purchased credits: {cash_balance}\n"
            "- Complimentary credits: {gift_balance}\n\n"
            "Any remaining credits become void once the account is deleted. Only starting a "
            "subscription keeps the account.\n\n"
            "Sign in to start a subscription:\n{login_url}"
        ),
        "warning_unverified": (
            "Your account email address is not verified. A separate verification email is being "
            "sent; verifying your address alone does not keep the account."
        ),
        "refund_subject": "Portfonia - credit refund window closing soon",
        "refund_body": (
            "The 120-day refund window for the following credit purchase(s) on your Portfonia "
            "account is closing soon:\n"
            "{purchases}\n\n"
            "Current balances:\n"
            "- Purchased credits: {cash_balance}\n"
            "- Complimentary credits: {gift_balance}\n\n"
            "You can request a refund or start a subscription. Available plans (credits per month):\n"
            "{plans}\n\n"
            "To request a refund, write to info@portfonia.com from your account email address.\n\n"
            "To start a subscription, sign in here:\n{login_url}\n\n"
            "Credits past the 120-day refund window can still pay for a subscription, and become "
            "void if the account is deleted after 180 days without a subscription."
        ),
        "refund_purchase_line": "- Purchased {purchase_date}, refund window closes {closing_date}",
        "refund_plan_line": "- {plan}: {fee} credits/month",
    },
    "zh": {
        "warning_subject": "Portfonia - 您的账户将于 {deletion_date} 删除（第 {warning_number}/3 次通知）",  # noqa: RUF001
        "warning_body": (
            "您的 Portfonia 账户已超过 135 天未订阅，计划于 {deletion_date} 删除（第 {warning_number}/3 次通知）。\n\n"  # noqa: RUF001
            "当前余额：\n"  # noqa: RUF001
            "- 购买积分：{cash_balance}\n"  # noqa: RUF001
            "- 赠送积分：{gift_balance}\n\n"  # noqa: RUF001
            "账户删除后，剩余积分将作废。只有开启订阅才能保留账户。\n\n"  # noqa: RUF001
            "登录并开启订阅：\n{login_url}"  # noqa: RUF001
        ),
        "warning_unverified": (
            "您的账户邮箱尚未验证。系统将另行发送一封验证邮件；仅验证邮箱不会保留账户。"  # noqa: RUF001
        ),
        "refund_subject": "Portfonia - 积分退款期限即将截止",
        "refund_body": (
            "您的 Portfonia 账户中以下积分购买记录的 120 天退款期限即将截止：\n"  # noqa: RUF001
            "{purchases}\n\n"
            "当前余额：\n"  # noqa: RUF001
            "- 购买积分：{cash_balance}\n"  # noqa: RUF001
            "- 赠送积分：{gift_balance}\n\n"  # noqa: RUF001
            "您可以申请退款或开启订阅。可选方案（每月积分）：\n"  # noqa: RUF001
            "{plans}\n\n"
            "如需申请退款，请使用您的账户邮箱致信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如需开启订阅，请在此登录：\n{login_url}\n\n"  # noqa: RUF001
            "超过 120 天退款期限的积分仍可用于支付订阅；若账户连续 180 天无订阅而被删除，剩余积分将作废。"  # noqa: RUF001
        ),
        "refund_purchase_line": "- 购买日期 {purchase_date}，退款截止日期 {closing_date}",  # noqa: RUF001
        "refund_plan_line": "- {plan}：{fee} 积分/月",  # noqa: RUF001
    },
    "zh-Hant": {
        "warning_subject": "Portfonia - 您的帳戶將於 {deletion_date} 刪除（第 {warning_number}/3 次通知）",  # noqa: RUF001
        "warning_body": (
            "您的 Portfonia 帳戶已超過 135 天未訂閱，預計於 {deletion_date} 刪除（第 {warning_number}/3 次通知）。\n\n"  # noqa: RUF001
            "目前餘額：\n"  # noqa: RUF001
            "- 購買點數：{cash_balance}\n"  # noqa: RUF001
            "- 贈送點數：{gift_balance}\n\n"  # noqa: RUF001
            "帳戶刪除後，剩餘點數將作廢。只有開始訂閱才能保留帳戶。\n\n"  # noqa: RUF001
            "登入並開始訂閱：\n{login_url}"  # noqa: RUF001
        ),
        "warning_unverified": (
            "您的帳戶信箱尚未驗證。系統將另行寄送一封驗證郵件；僅驗證信箱不會保留帳戶。"  # noqa: RUF001
        ),
        "refund_subject": "Portfonia - 點數退款期限即將截止",
        "refund_body": (
            "您的 Portfonia 帳戶中以下點數購買紀錄的 120 天退款期限即將截止：\n"  # noqa: RUF001
            "{purchases}\n\n"
            "目前餘額：\n"  # noqa: RUF001
            "- 購買點數：{cash_balance}\n"  # noqa: RUF001
            "- 贈送點數：{gift_balance}\n\n"  # noqa: RUF001
            "您可以申請退款或開始訂閱。可選方案（每月點數）：\n"  # noqa: RUF001
            "{plans}\n\n"
            "如需申請退款，請使用您的帳戶信箱來信 info@portfonia.com。\n\n"  # noqa: RUF001
            "如需開始訂閱，請在此登入：\n{login_url}\n\n"  # noqa: RUF001
            "超過 120 天退款期限的點數仍可用於支付訂閱；若帳戶連續 180 天無訂閱而被刪除，剩餘點數將作廢。"  # noqa: RUF001
        ),
        "refund_purchase_line": "- 購買日期 {purchase_date}，退款截止日期 {closing_date}",  # noqa: RUF001
        "refund_plan_line": "- {plan}：{fee} 點數/月",  # noqa: RUF001
    },
}


def _send_plain_account_notice(
    email: str, *, subject: str, text_body: str, label: str
) -> str | None:
    """Send a plain-text account notice via Resend; return provider id or None."""
    try:
        settings = get_settings()
        payload: dict[str, object] = {
            "from": settings.EMAIL_FROM,
            "to": [email],
            "subject": subject,
            "text": text_body,
        }
        headers = {
            "Authorization": f"Bearer {settings.RESEND_API_KEY.get_secret_value()}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=15.0) as client:
            count_external_call("resend")
            resp = client.post(_RESEND_SEND_URL, headers=headers, json=payload)
            resp.raise_for_status()
        message_id = resp.json().get("id")
        if not isinstance(message_id, str):
            logger.error("%s to %s returned no usable provider id", label, email)
            return None
        return message_id
    except Exception:
        logger.exception("%s delivery failed for %s", label, email)
        return None


def send_deletion_warning(
    email: str,
    *,
    locale: str,
    warning_number: int,
    deletion_date: date,
    cash_balance: Decimal,
    gift_balance: Decimal,
    unverified: bool,
) -> str | None:
    """Send a plain-text deletion warning notice; returns Resend id or None."""
    settings = get_settings()
    lang = locale if locale in _ACCOUNT_RETENTION_COPY else "en"
    copy = _ACCOUNT_RETENTION_COPY[lang]
    subject = copy["warning_subject"].format(
        deletion_date=deletion_date.isoformat(),
        warning_number=warning_number,
    )
    body = copy["warning_body"].format(
        deletion_date=deletion_date.isoformat(),
        warning_number=warning_number,
        cash_balance=f"{cash_balance:.2f}",
        gift_balance=f"{gift_balance:.2f}",
        login_url=f"{settings.FRONTEND_URL}/login?next=/profile",
    )
    if unverified:
        body = f"{body}\n\n{copy['warning_unverified']}"
    return _send_plain_account_notice(
        email, subject=subject, text_body=body, label="Deletion warning"
    )


def send_refund_window_notice(
    email: str,
    *,
    locale: str,
    purchases: list[tuple[date, date]],
    cash_balance: Decimal,
    gift_balance: Decimal,
    plan_fees: dict[str, Decimal],
) -> str | None:
    """Send a plain-text refund-window notice; returns Resend id or None."""
    settings = get_settings()
    lang = locale if locale in _ACCOUNT_RETENTION_COPY else "en"
    copy = _ACCOUNT_RETENTION_COPY[lang]
    plan_names = _SUBSCRIPTION_NOTICE_COPY.get(lang, _SUBSCRIPTION_NOTICE_COPY["en"])
    purchases_text = "\n".join(
        copy["refund_purchase_line"].format(
            purchase_date=purchased_on.isoformat(),
            closing_date=closing_on.isoformat(),
        )
        for purchased_on, closing_on in purchases
    )
    plans_text = "\n".join(
        copy["refund_plan_line"].format(
            plan=plan_names[plan],
            fee=f"{plan_fees[plan]:.2f}",
        )
        for plan in ("weekly", "mwf", "daily", "jade")
    )
    body = copy["refund_body"].format(
        purchases=purchases_text,
        cash_balance=f"{cash_balance:.2f}",
        gift_balance=f"{gift_balance:.2f}",
        plans=plans_text,
        login_url=f"{settings.FRONTEND_URL}/login?next=/profile",
    )
    return _send_plain_account_notice(
        email, subject=copy["refund_subject"], text_body=body, label="Refund-window notice"
    )
