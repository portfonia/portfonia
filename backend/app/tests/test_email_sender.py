"""Tests for email_sender (Stage G).

Strategy:
- _render_html: verify table support, wrapper, no crash.
- send_report_email: mock httpx.Client + settings; cover happy path,
  dedup guard, empty report_md, HTTP error, network exception.
- DB session is mocked (email_sender has no schema-dependent queries).
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Literal
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup, Tag
from sqlalchemy.orm import Session

from app.models.report import Report
from app.models.user import User
from app.services.email_sender import (
    _UNSUBSCRIBE_FOOTER_COPY,
    _VERIFICATION_EMAIL_COPY,
    _WRAPPER_TD_STYLE,
    _inline_body_styles,
    _render_html,
    send_ops_alert,
    send_report_email,
    send_verification_email,
)
from app.services.report_markdown import SECTION_ORDER
from app.services.unsubscribe_token import verify_token


def _td(row: Tag) -> Tag:
    """Find a row's first td, asserting it exists (mypy-strict-friendly
    wrapper around BeautifulSoup's Tag | None find())."""
    cell = row.find("td")
    assert isinstance(cell, Tag), f"expected a <td> in {row!r}"
    return cell


# ---------------------------------------------------------------------------
# _render_html
# ---------------------------------------------------------------------------


def test_render_html_wraps_body() -> None:
    """Grok review round 2 (PR #117): assert real BS4 elements, not bare
    substrings — a substring check doesn't prove markdown structure (h1/p)
    survived style-inlining, only that the words appear somewhere."""
    html = _render_html("# Hello\n\nWorld")
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    assert h1 is not None and h1.get_text() == "Hello"
    p = soup.find("p")
    assert p is not None and p.get_text() == "World"
    # Bulletproof-table wrapper (issue #24), not a div.wrapper — Outlook's
    # Word engine centers via a fixed-width table, not CSS margin/max-width.
    assert 'width="720"' in html


def test_render_html_renders_table() -> None:
    md = "| A | B |\n|---|---|\n| 1 | 2 |"
    html = _render_html(md)
    assert "<table" in html
    assert "A</th>" in html
    assert "1</td>" in html


def test_render_html_empty_string() -> None:
    html = _render_html("")
    assert "<table" in html  # bulletproof wrapper present even with no content


def test_render_html_escapes_raw_html() -> None:
    """LLM-supplied raw HTML must be escaped, not passed through verbatim."""
    html = _render_html("Hi <script>alert(1)</script> <img src=x onerror=alert(1)>")
    assert "<script>" not in html
    assert "onerror=alert(1)>" not in html
    assert "&lt;script&gt;" in html


# ---------------------------------------------------------------------------
# _render_html — issue #24: Outlook/Gmail client-compat inlining
# ---------------------------------------------------------------------------


def test_render_html_inlines_heading_and_table_styles() -> None:
    """Critical layout styling must be inline `style="..."`, not solely in
    <head><style> — Outlook's Word rendering engine does not reliably apply
    <style> block rules."""
    html = _render_html("# Title\n\n| A | B |\n|---|---|\n| 1 | 2 |")

    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    assert h1 is not None
    assert h1.get("style"), "h1 must carry an inline style attribute"
    assert "color" in h1["style"]

    # The two outer bulletproof-layout tables carry role="presentation";
    # the markdown-rendered table does not — that distinguishes it.
    content_table = next(t for t in soup.find_all("table") if not t.has_attr("role"))
    td = content_table.find("td")
    assert td is not None
    assert td.get("style"), "td must carry an inline style attribute"
    assert "border" in td["style"]
    assert "padding" in td["style"]


def test_render_html_zebra_striping_is_inlined_not_nth_child() -> None:
    """tr:nth-child(even) is not reliably honored by Outlook — each row must
    carry its own explicit inline style rather than relying on the selector
    (the <style> block may still keep nth-child as a harmless enhancement for
    clients that do support it)."""
    md = "| A |\n|---|\n| 1 |\n| 2 |\n| 3 |"
    html = _render_html(md)

    soup = BeautifulSoup(html, "html.parser")
    tbody = soup.find("tbody")
    assert tbody is not None
    rows = tbody.find_all("tr")
    assert len(rows) == 3
    assert "background-color" not in str(_td(rows[0]).get("style", ""))
    assert "background-color" in str(_td(rows[1]).get("style", ""))  # second: striped
    assert "background-color" not in str(_td(rows[2]).get("style", ""))


def test_render_html_wrapper_uses_explicit_width_attribute() -> None:
    """The centering wrapper must use an explicit `width` table attribute,
    not rely solely on CSS max-width, which Outlook does not honor reliably."""
    html = _render_html("Body")
    soup = BeautifulSoup(html, "html.parser")
    inner_table = soup.find("table", attrs={"width": "720"})
    assert inner_table is not None


def test_render_html_preserves_content_inside_inlined_markup() -> None:
    """Inlining styles onto the markdown-rendered body must not lose or
    reorder content."""
    md = "# Title\n\nSome *emphasis* and a [link](https://example.com)."
    html = _render_html(md)
    assert "Title" in html
    assert "<em>emphasis</em>" in html
    assert 'href="https://example.com"' in html


# ---------------------------------------------------------------------------
# _render_html — PR #117 Grok review fixes
# ---------------------------------------------------------------------------


def test_zebra_striping_paints_cells_not_only_row() -> None:
    """Grok review (PR #117): Word-based Outlook often ignores `background`
    set on a <tr>. The even-row fill must also land on each td/th cell
    (background-color longhand + bgcolor attribute), not only the row."""
    md = "| A |\n|---|\n| 1 |\n| 2 |\n| 3 |"
    html = _render_html(md)

    soup = BeautifulSoup(html, "html.parser")
    tbody = soup.find("tbody")
    assert tbody is not None
    rows = tbody.find_all("tr")

    unstriped_cell = _td(rows[0])
    assert "background-color" not in str(unstriped_cell.get("style", ""))

    striped_cell = _td(rows[1])
    assert "background-color" in str(striped_cell.get("style", ""))
    assert striped_cell.get("bgcolor"), "striped cell must also carry a bgcolor attribute"


def test_zebra_striping_falls_back_to_bare_tr_children() -> None:
    """Grok review (PR #117): markdown-it always emits thead/tbody, but
    _inline_body_styles should not silently no-op on a bare <table><tr>...
    structure (e.g. hand-built HTML) with no thead/tbody wrapper."""
    bare_table_html = "<table><tr><td>1</td></tr><tr><td>2</td></tr><tr><td>3</td></tr></table>"
    result = _inline_body_styles(bare_table_html)

    soup = BeautifulSoup(result, "html.parser")
    table = soup.find("table")
    assert isinstance(table, Tag)
    rows = table.find_all("tr", recursive=False)
    assert len(rows) == 3
    assert "background-color" not in str(_td(rows[0]).get("style", ""))
    assert "background-color" in str(_td(rows[1]).get("style", ""))
    assert "background-color" not in str(_td(rows[2]).get("style", ""))


def test_zebra_fill_appended_after_base_cell_style() -> None:
    """Grok review round 2 (PR #117): zebra background-color must be
    appended after the cell's base style, not prepended — CSS resolves
    same-attribute conflicts by last-declaration-wins, so appending is what
    guarantees the zebra fill can't be silently overridden by a future
    `_TAG_STYLES["td"]` background."""
    md = "| A |\n|---|\n| 1 |\n| 2 |"
    html = _render_html(md)

    soup = BeautifulSoup(html, "html.parser")
    tbody = soup.find("tbody")
    assert tbody is not None
    striped_cell = _td(tbody.find_all("tr")[1])
    style = str(striped_cell.get("style", ""))

    base_pos = style.find("border")
    zebra_pos = style.find("background-color")
    assert base_pos != -1 and zebra_pos != -1
    assert zebra_pos > base_pos, f"zebra fill must come after base style: {style!r}"


def test_render_html_cjk_content_survives_bs4_round_trip() -> None:
    """Grok review round 2 (PR #117): production reports render in zh-Hans by
    default (Ring 0) — existing tests only used ASCII, so a BeautifulSoup
    serialization quirk on Chinese text wouldn't be caught. Also checks a
    literal ampersand round-trips as an entity rather than raw."""
    md = "# 持仓简报\n\n持仓 A & B 的表现"
    html = _render_html(md)

    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    assert h1 is not None and h1.get_text() == "持仓简报"
    p = soup.find("p")
    assert p is not None and p.get_text() == "持仓 A & B 的表现"
    assert "&amp;" in html


def test_head_style_block_has_no_per_tag_table_rules() -> None:
    """Issue #967: per-tag rules are removed from <head><style> (inline styles
    carry every rule); only body and tr:nth-child(even) stay."""
    html = _render_html("# T\n\n| A |\n|---|\n| 1 |")
    head = html.split("<style>", 1)[1].split("</style>", 1)[0]

    assert "body {" in head
    assert "tr:nth-child(even)" in head
    for forbidden in ("table {", "td {", "th {", "h1 {", "p {"):
        assert forbidden not in head, f"unexpected per-tag rule {forbidden!r} in <head><style>"


def test_render_html_body_font_size_and_layout_tables() -> None:
    """Issue #967: 16px body font, responsive 720px inner layout table with
    table-layout:fixed on both layout tables, and tighter wrapper padding."""
    html = _render_html("Body")
    soup = BeautifulSoup(html, "html.parser")

    body = soup.find("body")
    assert isinstance(body, Tag)
    assert "font-size:16px" in str(body.get("style", ""))
    assert _WRAPPER_TD_STYLE == "padding:20px 14px;"

    layout_tables = soup.find_all("table", attrs={"role": "presentation"})
    assert len(layout_tables) == 2
    outer, inner = layout_tables[0], layout_tables[1]
    assert "table-layout:fixed" in str(outer.get("style", ""))
    inner_style = str(inner.get("style", ""))
    assert "width:100%" in inner_style
    assert "max-width:720px" in inner_style
    assert "table-layout:fixed" in inner_style
    assert inner.get("width") == "720"


def test_render_html_wraps_report_tables_in_overflow_box_with_zebra() -> None:
    """Issue #967: each report data table is wrapped in an overflow-x:auto div,
    keeps automatic column layout, and retains zebra striping."""
    md = "| A | B |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n\n| C | D |\n|---|---|\n| 5 | 6 |\n| 7 | 8 |"
    html = _render_html(md)
    soup = BeautifulSoup(html, "html.parser")

    data_tables = [t for t in soup.find_all("table") if t.get("role") != "presentation"]
    assert len(data_tables) == 2
    for table in data_tables:
        parent = table.parent
        assert isinstance(parent, Tag) and parent.name == "div"
        assert "overflow-x:auto" in str(parent.get("style", ""))
        assert "table-layout:fixed" not in str(table.get("style", ""))

        tbody = table.find("tbody")
        assert isinstance(tbody, Tag)
        rows = tbody.find_all("tr")
        assert "background-color" in str(_td(rows[1]).get("style", ""))


def test_wrapper_td_style_constant_is_real_and_used() -> None:
    """Grok review nit (PR #117): the module comment claims a load-bearing
    `_WRAPPER_TD_STYLE` constant — it must actually exist and be used in the
    rendered wrapper, not just be a name in a comment."""
    html = _render_html("Body")
    assert _WRAPPER_TD_STYLE in html


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# B3: fixed so _make_report's default user_id and _mock_settings' DEV_USER_ID
# resolve to the same identity — every pre-B3 test exercises the "known
# recipient" path unless it explicitly passes a different user_id.
_DEV_USER_ID_STR = "00000000-0000-0000-0000-000000000001"


def _make_report(
    *,
    email_sent_at: datetime | None = None,
    md: str = "# Report\n\nBody",
    user_id: uuid.UUID | None = None,
) -> MagicMock:
    r = MagicMock()
    r.id = uuid.uuid4()
    r.user_id = user_id if user_id is not None else uuid.UUID(_DEV_USER_ID_STR)
    r.report_md = md
    r.report_date = date(2026, 6, 6)
    r.status = "success"
    r.email_sent_at = email_sent_at
    return r


def _mock_settings() -> MagicMock:
    s = MagicMock()
    s.RESEND_API_KEY.get_secret_value.return_value = "re_test_key"
    s.EMAIL_FROM = "Portfonia <portfonia@physicalclue.us>"
    s.EMAIL_REPLY_TO = "portfonia@physicalclue.us"
    s.ADMIN_ID = _DEV_USER_ID_STR
    s.DEV_USER_EMAIL = "test@example.com"
    s.OUTPUT_LANG = "zh"  # matches Ring 0 default; subject resolves via this (issue #90 review)
    s.FRONTEND_URL = "https://portfonia.com"
    return s


def _mock_session(*, locale: str | None = None) -> MagicMock:
    s = MagicMock()
    s.get.return_value = SimpleNamespace(locale=locale, email_sections=list(SECTION_ORDER))
    return s


# ---------------------------------------------------------------------------
# send_report_email
# ---------------------------------------------------------------------------


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_success(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    session.execute.return_value.rowcount = 1

    result = send_report_email(report, session)

    assert result is True
    session.execute.assert_called_once()
    session.commit.assert_called_once()
    assert report.email_sent_at is not None


@patch("app.services.email_sender.send_ops_alert")
@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_persists_encrypted_report_html(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    mock_recipient: MagicMock,
    mock_ops_alert: MagicMock,
    db_session: Session,
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.json.return_value = {"id": "re_test"}
    mock_resp.raise_for_status.return_value = None
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    user = _real_user_row(uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    report = Report(
        user_id=user.id,
        status="success",
        report_date=date(2026, 10, 17),
        report_type="incremental",
        session_node="manual",
        report_md="# Briefing\n\nBody",
        email_sent_at=None,
    )
    db_session.add(report)
    db_session.flush()
    report_id = report.id
    db_session.commit()

    result = send_report_email(report, db_session)
    db_session.expire_all()
    reloaded = db_session.query(Report).filter(Report.id == report_id).one()

    assert result is True
    assert reloaded.email_sent_at is not None
    assert reloaded.provider_message_id == "re_test"
    assert isinstance(reloaded.report_html, str) and reloaded.report_html
    mock_ops_alert.assert_not_called()


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_persists_provider_message_id(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """issue #45: Resend's message id is persisted, not just logged."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-abc123"}
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    session.execute.return_value.rowcount = 1

    result = send_report_email(report, session)

    assert result is True
    update_stmt = session.execute.call_args[0][0]
    values_by_name = {col.name: bind.value for col, bind in update_stmt._values.items()}
    assert values_by_name["provider_message_id"] == "resend-abc123"
    assert report.provider_message_id == "resend-abc123"


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_missing_resend_id_persists_none(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """A Resend response without an id must not fall back to the literal string
    "unknown" in the DB — that would be indistinguishable from a real id."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {}
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    session.execute.return_value.rowcount = 1

    result = send_report_email(report, session)

    assert result is True
    update_stmt = session.execute.call_args[0][0]
    values_by_name = {col.name: bind.value for col, bind in update_stmt._values.items()}
    assert values_by_name["provider_message_id"] is None
    assert report.provider_message_id is None


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_concurrent_dedup(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """rowcount == 0 means another sender already committed email_sent_at — return True."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    session.execute.return_value.rowcount = 0

    result = send_report_email(report, session)

    assert result is True
    session.commit.assert_called_once()
    # in-memory object NOT updated — the other sender owns the state
    assert report.email_sent_at is None


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_dedup_skips(mock_client_cls: MagicMock, mock_settings: MagicMock) -> None:
    mock_settings.return_value = _mock_settings()
    already_sent = datetime(2026, 6, 6, 10, 0, tzinfo=UTC)
    report = _make_report(email_sent_at=already_sent)
    session = _mock_session()

    result = send_report_email(report, session)

    assert result is True
    mock_client_cls.assert_not_called()
    session.commit.assert_not_called()


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_empty_md_returns_false(mock_client_cls: MagicMock, mock_settings: MagicMock) -> None:
    mock_settings.return_value = _mock_settings()
    report = _make_report(md="")
    session = _mock_session()

    result = send_report_email(report, session)

    assert result is False
    mock_client_cls.assert_not_called()


@patch("app.services.email_sender.send_ops_alert")
@patch("app.services.email_sender.recipient_email_with_purpose", return_value=None)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_unknown_recipient_fails_closed(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    _recipient: MagicMock,
    mock_alert: MagicMock,
) -> None:
    """A report whose user_id doesn't resolve to a known recipient must
    never fall back to a default inbox. Fail closed: no send, ops alert,
    email_sent_at stays null."""
    mock_settings.return_value = _mock_settings()
    report = _make_report(user_id=uuid.uuid4())
    session = MagicMock()

    result = send_report_email(report, session)

    assert result is False
    mock_client_cls.assert_not_called()
    session.commit.assert_not_called()
    assert report.email_sent_at is None
    mock_alert.assert_called_once()


# ---------------------------------------------------------------------------
# send_report_email — resolved-is-None split (issue #276): the failure path
# re-checks the user row to tell "row missing/inactive" (original subject,
# a real bug signal) from "active user, no verified address" (new subject,
# expected once the verification gate ships). These tests run the REAL
# recipient_email_with_purpose against a real User row via session.get —
# mocking the resolver (as every test above does) cannot reach this branch.
# ---------------------------------------------------------------------------


def _real_user_row(user_id: uuid.UUID, **overrides: object) -> User:
    return User(
        id=user_id,
        auth_provider="supabase",
        auth_subject=f"sub-{user_id}",
        email="acct@example.com",
        status="active",
        locale="zh",
        base_currency="USD",
        report_cadence="mwf",
        **overrides,
    )


@patch("app.services.email_sender.send_ops_alert")
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_inactive_user_alerts_unresolved_subject(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    mock_alert: MagicMock,
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing/inactive user row keeps the ORIGINAL subject unchanged —
    that case is still a real bug signal, not the routine no-verification
    case. Issue #290: the log split matches the alert split — ERROR with
    the original wording, and no no-verified-recipient WARNING."""
    mock_settings.return_value = _mock_settings()
    user_id = uuid.uuid4()
    report = _make_report(user_id=user_id)

    # docs/playbooks/testing-notes.md: alembic's session migrate disables
    # already-imported module loggers, so caplog would see nothing.
    logging.getLogger("app.services.email_sender").disabled = False
    with caplog.at_level(logging.WARNING, logger="app.services.email_sender"):
        result = send_report_email(report, db_session)

    assert result is False
    mock_client_cls.assert_not_called()
    assert report.email_sent_at is None
    mock_alert.assert_called_once()
    assert (
        mock_alert.call_args.kwargs["subject"]
        == "Portfonia: report recipient could not be resolved"
    )
    assert mock_alert.call_args.kwargs["severity"] == "WARNING"
    sender_records = [r for r in caplog.records if r.name == "app.services.email_sender"]
    assert any(
        r.levelno == logging.ERROR and "could not resolve a recipient" in r.getMessage()
        for r in sender_records
    )
    assert not any(
        "email_skip_reason=no_verified_recipient" in r.getMessage() for r in sender_records
    )


@patch("app.services.email_sender.send_ops_alert")
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_active_unverified_user_alerts_no_verified_recipient(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    mock_alert: MagicMock,
    db_session: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Active user whose every address is unverified now resolves to None
    (issue #276 Layer 2) and must fire the NEW distinct subject — not the
    row-missing subject, which is a bug signal, and not silence. Issue
    #290: log WARNING with email_skip_reason=no_verified_recipient, never
    the ERROR reserved for the missing/inactive row."""
    mock_settings.return_value = _mock_settings()
    user_id = uuid.uuid4()
    db_session.add(_real_user_row(user_id))
    db_session.flush()
    report = _make_report(user_id=user_id)

    # docs/playbooks/testing-notes.md: alembic's session migrate disables
    # already-imported module loggers, so caplog would see nothing.
    logging.getLogger("app.services.email_sender").disabled = False
    with caplog.at_level(logging.WARNING, logger="app.services.email_sender"):
        result = send_report_email(report, db_session)

    assert result is False
    mock_client_cls.assert_not_called()
    assert report.email_sent_at is None
    mock_alert.assert_called_once()
    assert (
        mock_alert.call_args.kwargs["subject"] == "Portfonia ops: report has no verified recipient"
    )
    assert mock_alert.call_args.kwargs["severity"] == "WARNING"
    # PR #288 review: this branch only runs AFTER a Report row exists and
    # delivery was refused (Ops async generate of an unverified
    # user, or the fan-out-verified/send-unverified race) — the body must
    # say "generated, not emailed", never claim generation was skipped.
    body = mock_alert.call_args.kwargs["body"]
    assert f"POST /admin/users/{user_id}/reports/{report.id}/send" in body
    assert "POST /reports/" not in body
    assert "/reports/{" not in body
    assert "Ops async generate" in body
    assert "admin/self-service generate" not in body
    assert "generated" in body
    assert "NOT emailed" in body
    assert "no report was generated" not in body
    sender_records = [r for r in caplog.records if r.name == "app.services.email_sender"]
    assert any(
        r.levelno == logging.WARNING and "email_skip_reason=no_verified_recipient" in r.getMessage()
        for r in sender_records
    )
    assert not any(
        r.levelno == logging.ERROR and "could not resolve a recipient" in r.getMessage()
        for r in sender_records
    )


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_http_error_returns_false(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    import httpx as _httpx

    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.status_code = 422
    mock_resp.text = "Unprocessable Entity"
    http_exc = _httpx.HTTPStatusError("422", request=MagicMock(), response=mock_resp)
    mock_resp.raise_for_status.side_effect = http_exc
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()

    result = send_report_email(report, session)

    assert result is False
    session.commit.assert_not_called()


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_network_exception_returns_false(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    import httpx as _httpx

    mock_settings.return_value = _mock_settings()

    mock_client_cls.return_value.__enter__.return_value.post.side_effect = _httpx.ConnectError(
        "connection refused"
    )

    report = _make_report()
    session = _mock_session()

    result = send_report_email(report, session)

    assert result is False
    session.commit.assert_not_called()


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_commit_failure_returns_false_and_alerts(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """Email delivered by Resend but commit fails → False + ops alert sent."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-abc"}
    mock_client_cls.return_value.__enter__.return_value.post.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    session.commit.side_effect = Exception("DB connection lost")

    with patch("app.services.email_sender.send_ops_alert") as mock_alert:
        result = send_report_email(report, session)

    assert result is False
    session.commit.assert_called_once()
    session.rollback.assert_called_once()
    mock_alert.assert_called_once()
    subject = mock_alert.call_args.kwargs["subject"]
    assert "unconfirmed" in subject
    assert mock_alert.call_args.kwargs["severity"] == "WARNING"
    # issue #45 review follow-up: manual-repair instructions must cover both
    # halves of the pair, not just email_sent_at — otherwise a manual fix
    # leaves provider_message_id stale/NULL even after confirming delivery.
    body = mock_alert.call_args.kwargs["body"]
    assert "provider_message_id" in body


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_subject_format(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    send_report_email(report, session)

    call_kwargs = post_mock.call_args
    payload = call_kwargs.kwargs["json"] if "json" in call_kwargs.kwargs else call_kwargs[1]["json"]
    assert payload["subject"] == "Portfonia 持仓简报 — 2026-06-06"
    assert payload["to"] == ["test@example.com"]


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_subject_resolves_via_output_lang(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """Subject follows OUTPUT_LANG, not a hardcoded zh-Hans literal (issue #90 review)."""
    settings = _mock_settings()
    settings.OUTPUT_LANG = "en"
    mock_settings.return_value = settings

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    send_report_email(report, session)

    call_kwargs = post_mock.call_args
    payload = call_kwargs.kwargs["json"] if "json" in call_kwargs.kwargs else call_kwargs[1]["json"]
    assert payload["subject"] == "Portfonia Holdings Briefing — 2026-06-06"


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_subject_and_footer_follow_recipients_own_locale_not_global_output_lang(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """Real bug found in PR #309 review (not one of blacktomb42's 4 findings —
    flagged separately by the product owner reading the diff): production's
    global OUTPUT_LANG defaults to "zh", but issue #308 means the report
    BODY is now rendered in the recipient's own `users.locale`. Before this
    fix, the subject (report_title_key lookup) and the unsubscribe footer
    copy still read `settings.OUTPUT_LANG` directly — a user who picked
    English gets an English body, a Chinese subject, and a Chinese footer,
    three languages disagreeing in one email. Must resolve both via the
    same `report_language_for(session, user_id)` helper reports.py's
    generate/regenerate already use (falls back to OUTPUT_LANG only when
    the row can't be found — the global default stays a real code path,
    not dead code)."""
    settings = _mock_settings()
    settings.OUTPUT_LANG = "zh"  # global default stays zh in this test
    mock_settings.return_value = settings

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report()
    session = _mock_session()
    # The recipient's own row: report language is English, unlike the
    # global default above.
    session.get.return_value = SimpleNamespace(locale="en", email_sections=list(SECTION_ORDER))

    send_report_email(report, session)

    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"] == "Portfonia Holdings Briefing — 2026-06-06"
    assert "This report was delivered by Portfonia to the address you configured" in payload["html"]


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_sets_idempotency_key(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """Idempotency-Key is content-addressed: report id + hash of the rendered body."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report()
    send_report_email(report, _mock_session())

    headers = post_mock.call_args.kwargs["headers"]
    key = headers["Idempotency-Key"]
    assert key.startswith(f"report-{report.id}-")
    assert len(key) == len(f"report-{report.id}-") + 16


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_idempotency_key_changes_with_content(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_user_dir_settings: MagicMock
) -> None:
    """A regenerated report with different content gets a different key, so a
    resend after regenerate is not rejected by Resend's stale-body 409 check."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report_v1 = _make_report(md="# Report\n\nFirst version")
    send_report_email(report_v1, _mock_session())
    key1 = post_mock.call_args.kwargs["headers"]["Idempotency-Key"]

    report_v2 = _make_report(md="# Report\n\nSecond version")
    report_v2.id = report_v1.id
    send_report_email(report_v2, _mock_session())
    key2 = post_mock.call_args.kwargs["headers"]["Idempotency-Key"]

    assert key1 != key2
    assert key1.startswith(f"report-{report_v1.id}-")
    assert key2.startswith(f"report-{report_v1.id}-")


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_footer_copy_unsubscribe_register_en(
    mock_client_cls: MagicMock, mock_settings: MagicMock, _recipient: MagicMock
) -> None:
    """issue #289 item 1 (en): the footer must explain what the report is,
    that it was delivered per the user's own configuration, and what the
    link does to future delivery — not just 'revoke verification'. The
    register is plain 'unsubscribe', consistent with the /unsubscribe page."""
    settings = _mock_settings()
    settings.OUTPUT_LANG = "en"
    mock_settings.return_value = settings

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_report_email(_make_report(), _mock_session())

    payload = post_mock.call_args.kwargs["json"]
    copy = _UNSUBSCRIBE_FOOTER_COPY["en"]
    assert copy["html_md"].split("[")[0] in payload["html"]
    assert copy["text"].split("{url}")[0] in payload["text"]
    assert "unsubscribe?token=" in payload["html"]


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_footer_copy_unsubscribe_register_zh(
    mock_client_cls: MagicMock, mock_settings: MagicMock, _recipient: MagicMock
) -> None:
    """issue #289 item 1 (zh-Hans branch): same register as the en footer —
    explains delivery and the unsubscribe action, no 'revoke verification'
    phrasing forced in."""
    mock_settings.return_value = _mock_settings()  # OUTPUT_LANG=zh

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_report_email(_make_report(), _mock_session())

    payload = post_mock.call_args.kwargs["json"]
    copy = _UNSUBSCRIBE_FOOTER_COPY["zh"]
    assert copy["html_md"].split("[")[0] in payload["html"]
    assert copy["text"].split("{url}")[0] in payload["text"]
    assert "unsubscribe?token=" in payload["html"]


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_includes_text_alternative_and_unsubscribe_headers(
    mock_client_cls: MagicMock, mock_settings: MagicMock, _recipient: MagicMock
) -> None:
    """issue #257: multipart text body + List-Unsubscribe headers (Resend
    `text` + `headers` fields, confirmed against
    https://resend.com/docs/api-reference/emails/send-email)."""
    mock_settings.return_value = _mock_settings()

    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    md = (
        "# Report\n\nBody\n\n"
        "**Disclaimer** This does not constitute investment advice. "
        "Consult a qualified financial advisor."
    )
    report = _make_report(md=md)
    send_report_email(report, _mock_session())

    payload = post_mock.call_args.kwargs["json"]
    assert "html" in payload
    assert isinstance(payload["text"], str)
    assert "Body" in payload["text"]
    assert "does not constitute investment advice" in payload["text"]

    headers = payload["headers"]
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    unsub = headers["List-Unsubscribe"]
    prefix = "<https://portfonia.com/unsubscribe?token="
    assert unsub.startswith(prefix) and unsub.endswith(">")
    token = unsub[len(prefix) : -1]
    claims = verify_token(token)
    assert claims is not None
    assert claims.email == "test@example.com"
    assert claims.purpose == "account_email"
    assert claims.user_id == report.user_id
    assert token in payload["text"]
    assert "unsubscribe?token=" in payload["html"]


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("delivery@example.com", "delivery_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_unsubscribe_token_uses_delivery_purpose(
    mock_client_cls: MagicMock, mock_settings: MagicMock, _recipient: MagicMock
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report()
    send_report_email(report, _mock_session())

    payload = post_mock.call_args.kwargs["json"]
    unsub = payload["headers"]["List-Unsubscribe"]
    token = unsub.removeprefix("<https://portfonia.com/unsubscribe?token=").removesuffix(">")
    claims = verify_token(token)
    assert claims is not None
    assert claims.purpose == "delivery_email"
    assert claims.email == "delivery@example.com"


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_idempotency_key_and_token_stable_one_second_apart(
    mock_client_cls: MagicMock, mock_settings: MagicMock, _recipient: MagicMock
) -> None:
    """PR #279 review: html_body (hashed into Idempotency-Key) must not
    change when `now` ticks one second inside Resend's 24h window."""
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    report = _make_report(md="# Report\n\nSame content")
    clock = {"t": datetime(2026, 8, 31, 12, 0, 0, tzinfo=UTC)}

    def _frozen_now() -> datetime:
        return clock["t"]

    prefix = "<https://portfonia.com/unsubscribe?token="
    with patch("app.services.email_sender._now_utc", _frozen_now):
        send_report_email(report, _mock_session())
        key1 = post_mock.call_args.kwargs["headers"]["Idempotency-Key"]
        token1 = post_mock.call_args.kwargs["json"]["headers"]["List-Unsubscribe"]
        token1 = token1[len(prefix) : -1]
        report.email_sent_at = None
        clock["t"] = clock["t"] + timedelta(seconds=1)
        send_report_email(report, _mock_session())
        key2 = post_mock.call_args.kwargs["headers"]["Idempotency-Key"]
        token2 = post_mock.call_args.kwargs["json"]["headers"]["List-Unsubscribe"]
        token2 = token2[len(prefix) : -1]

    assert key1 == key2
    assert token1 == token2


# ---------------------------------------------------------------------------
# send_ops_alert severity taxonomy (issue #479)
# ---------------------------------------------------------------------------


def _ops_alert_settings() -> MagicMock:
    s = _mock_settings()
    s.ADMIN_EMAIL = "ops@example.com"
    return s


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_ops_alert_warning_prefixes_subject_and_body(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    """issue #479: explicit WARNING is visible in the subject and first body line."""
    mock_settings.return_value = _ops_alert_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_ops_alert("subject-line", "body-text", severity="WARNING")

    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"].startswith("[WARNING] ")
    assert payload["text"].startswith("Severity: WARNING")


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_ops_alert_defaults_to_alert(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    """issue #479: callers that omit severity keep today's implicit-urgent default."""
    mock_settings.return_value = _ops_alert_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_ops_alert("subject-line", "body-text")

    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"].startswith("[ALERT] ")
    assert payload["text"].startswith("Severity: ALERT")


# ---------------------------------------------------------------------------
# send_verification_email (issue #260)
# ---------------------------------------------------------------------------


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_verification_email_defaults_to_english(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    """Regression (review, PR #261 round 2): the original version hardcoded
    English regardless of the caller — this repo's mandatory i18n policy
    applies to this email too."""
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-id-1"}
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    result = send_verification_email("a@example.com", "tok-1")

    assert result == "resend-id-1"
    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"] == "Verify your email — Portfonia"
    assert "https://portfonia.com/verify-email?token=tok-1" in payload["text"]


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_verification_email_uses_zh_copy_for_zh_locale(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-id-1"}
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_verification_email("a@example.com", "tok-1", locale="zh")

    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"] == _VERIFICATION_EMAIL_COPY["zh"]["subject"]
    assert "https://portfonia.com/verify-email?token=tok-1" in payload["text"]


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_verification_email_falls_back_to_english_for_unknown_locale(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    """An unrecognized locale must not crash; it degrades to English."""
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-id-1"}
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_verification_email("a@example.com", "tok-1", locale="fr")

    payload = post_mock.call_args.kwargs["json"]
    assert payload["subject"] == "Verify your email — Portfonia"


@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_verification_email_returns_none_on_failure(
    mock_client_cls: MagicMock, mock_settings: MagicMock
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_client_cls.return_value.__enter__.return_value.post.side_effect = Exception("boom")

    result = send_verification_email("a@example.com", "tok-1")

    assert result is None


@pytest.mark.parametrize(
    ("locale", "expected_lang"),
    [("zh-Hant", "zh-Hant"), ("fr", "en")],
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_verification_email_includes_lang_param(
    mock_client_cls: MagicMock,
    mock_settings: MagicMock,
    locale: str,
    expected_lang: str,
) -> None:
    mock_settings.return_value = _mock_settings()
    mock_resp = MagicMock()
    mock_resp.raise_for_status.return_value = None
    mock_resp.json.return_value = {"id": "resend-id-1"}
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value = mock_resp

    send_verification_email("a@example.com", "tok-1", locale=locale)

    payload = post_mock.call_args.kwargs["json"]
    expected_url = f"https://portfonia.com/verify-email?token=tok-1&lang={expected_lang}"
    assert expected_url in payload["text"].splitlines()


@patch(
    "app.services.email_sender.recipient_email_with_purpose",
    return_value=("test@example.com", "account_email"),
)
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_send_report_zh_hant_subject_and_unsubscribe_footer(
    mock_client_cls: MagicMock, mock_settings: MagicMock, mock_recipient: MagicMock
) -> None:
    from app.services.email_sender import _UNSUBSCRIBE_FOOTER_COPY
    from app.services.i18n_glossary import load_i18n_glossary
    from app.services.zh_hant import to_traditional

    mock_settings.return_value = _mock_settings()
    post = mock_client_cls.return_value.__enter__.return_value.post
    post.return_value = MagicMock()
    session = _mock_session()
    session.get.return_value = SimpleNamespace(locale="zh-Hant", email_sections=list(SECTION_ORDER))
    assert send_report_email(_make_report(), session)
    payload = post.call_args.kwargs["json"]
    title = load_i18n_glossary().report_glossary["Portfonia Holdings Briefing"]["zh-Hans"]
    assert payload["subject"] == f"{to_traditional(title)} — 2026-06-06"
    url = payload["headers"]["List-Unsubscribe"][1:-1]
    copy = _UNSUBSCRIBE_FOOTER_COPY["zh-Hant"]
    assert payload["text"].endswith(copy["text"].format(url=url))
    assert to_traditional(copy["text"]) == copy["text"]
    assert "退訂此信箱" in payload["html"]


_INSTALL_AND_TIMING_MARKERS = {
    "en": ("home screen", "8:30 PM ET"),
    "zh": ("主屏幕", "20:30"),
    "zh-Hant": ("主畫面", "20:30"),
}


@pytest.mark.parametrize("grant", [None, Decimal("5.00")])
@pytest.mark.parametrize("locale", ["en", "zh", "zh-Hant"])
@patch("app.services.email_sender.get_settings")
@patch("app.services.email_sender.httpx.Client")
def test_943_only_agent_verification_email_explains_installation(
    mock_client_cls: MagicMock, mock_settings: MagicMock, locale: str, grant: Decimal | None
) -> None:
    mock_settings.return_value = _mock_settings()
    post_mock = mock_client_cls.return_value.__enter__.return_value.post
    post_mock.return_value.json.return_value = {"id": "resend-id-1"}
    install, timing = _INSTALL_AND_TIMING_MARKERS[locale]
    copy = _VERIFICATION_EMAIL_COPY[locale]

    def sent(
        variant: Literal["default", "account_email_password_set", "account_email_no_password"],
    ) -> str:
        assert send_verification_email(
            "a@example.com", "tok-943", locale=locale, variant=variant, grant_credits=grant
        )
        return str(post_mock.call_args.kwargs["json"]["text"])

    paragraphs = sent("account_email_no_password").split("\n\n")
    assert len(paragraphs) == 7
    assert all(paragraphs)
    url = paragraphs[2]
    assert url.endswith(f"/verify-email?token=tok-943&lang={locale}")
    assert timing in paragraphs[3]
    assert [i for i, text in enumerate(paragraphs) if install in text] == [4]

    base = copy["body"].format(url=url)
    credits = copy["credits_sentence"].format(credits="5.00") if grant else ""
    assert sent("default") == base
    assert sent("account_email_password_set") == base + credits
    assert install not in base + credits
