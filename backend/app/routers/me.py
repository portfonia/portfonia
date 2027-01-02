from __future__ import annotations

import logging
import time
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from sqlalchemy import exists, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import Principal, current_principal
from app.core.rate_limit import rate_limit_password_check, rate_limit_referral
from app.core.timezones import ET, today_et
from app.models.email_verification import EmailVerification
from app.models.holding import Holding
from app.models.user import User
from app.models.user_investment_context import UserInvestmentContext
from app.models.user_session import UserSession
from app.models.waitlist_entry import WaitlistEntry
from app.schemas.agent import ReportSectionKey
from app.schemas.holdings import VALID_CURRENCIES
from app.schemas.me import (
    BackupEmailBody,
    EmailDeliveryOut,
    EmailRecipientBody,
    JadeCadenceBody,
    MeOut,
    PendingVerificationOut,
    SessionOut,
    SubscriptionBody,
    SubscriptionOut,
    SubscriptionQuoteOut,
)
from app.services import (
    account_email,
    credit_ledger,
    email_recipient,
    subscription,
    user_activity,
    user_sessions,
)
from app.services.altcha_challenge import (
    create_account_deletion_challenge,
    create_change_password_challenge,
    verify_account_deletion_solution,
    verify_change_password_solution,
)
from app.services.auth_provider import (
    AuthProviderError,
    InvalidAccessToken,
    delete_auth_user,
    verify_access_token,
    verify_user_password,
)
from app.services.email_sender import send_ops_alert
from app.services.invites import signup_email_taken
from app.services.report_currency import apply_report_currency_change
from app.services.report_markdown import SECTION_ORDER
from app.services.user_purge import _normalize_email, purge_user
from app.tasks.admin_tasks import send_admin_alert_task

router = APIRouter()


@router.get("", response_model=MeOut)
def get_me(
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> MeOut:
    """Account summary for the Profile page (issue #220), full #221 shape.

    `missing` only ever lists "questionnaire"/"holdings" — `tos_accepted_at`
    is audit-only and never turns into a gap entry (Ring 1-Onboarding.md
    §2.6: existing NULL users get no re-accept flow). This PR's Profile page
    does not render `missing` as a gap card yet; that's #221.
    """
    user = session.get(User, principal.user_id)
    assert user is not None  # current_principal already required this row

    has_questionnaire = session.execute(
        select(exists().where(UserInvestmentContext.user_id == principal.user_id))
    ).scalar_one()
    has_holdings = session.execute(
        select(exists().where(Holding.user_id == principal.user_id))
    ).scalar_one()

    missing: list[str] = []
    if not has_questionnaire:
        missing.append("questionnaire")
    if not has_holdings:
        missing.append("holdings")

    # issue #262 §8.2: actionable verification rows for the Profile page.
    # "undeliverable" is listed alongside "pending" — a typo'd address that
    # bounced would otherwise look like "nothing waiting" (Profile Page.md
    # §8.2, 2026-08-30 production-testing gap). expired/superseded/verified
    # are history, not actionable, and stay off the list.
    pending_verifications = (
        session.execute(
            select(EmailVerification)
            .where(
                EmailVerification.user_id == principal.user_id,
                EmailVerification.purpose.in_(
                    ["account_email", "delivery_email", "new_account_email"]
                ),
                EmailVerification.status.in_(["pending", "undeliverable"]),
            )
            .order_by(EmailVerification.last_sent_at.desc())
        )
        .scalars()
        .all()
    )

    return MeOut(
        email=user.email,
        credit_balance=user.credit_cash_balance + user.credit_gift_balance,
        subscription=subscription.summary(user, today_et()),
        delivery_email=user.delivery_email,
        email_verified_at=user.email_verified_at,
        delivery_email_verified_at=user.delivery_email_verified_at,
        tos_accepted_at=user.tos_accepted_at,
        has_questionnaire=has_questionnaire,
        has_holdings=has_holdings,
        missing=missing,
        pending_email_verifications=[
            PendingVerificationOut(
                id=str(record.id),
                purpose=record.purpose,
                email=record.email,
                status=record.status,
                expires_at=record.expires_at,
                last_sent_at=record.last_sent_at,
            )
            for record in pending_verifications
        ],
        report_language=user.locale,
        report_currency=user.base_currency,
        email_sections=list(user.email_sections),
        news_flash_enabled=user.news_flash_enabled,
        email_delivery=email_recipient.state(session, user),
    )


class UpdateReportLanguageBody(BaseModel):
    # Literal, not a bare str + DB CheckConstraint fallback: a bad value gets
    # a clean 422 here rather than an IntegrityError bubbling into a 500 —
    # same discipline as admin.py's UpdateCadenceBody. Keep in sync with
    # app.models.user.VALID_REPORT_LANGUAGES by hand; Pydantic Literal
    # members must be compile-time, not derived from that tuple.
    report_language: Literal["en", "zh", "zh-Hant"]


class UpdateReportLanguageOut(BaseModel):
    report_language: str


@router.patch("/report-language", response_model=UpdateReportLanguageOut)
def update_report_language(
    request: Request,
    body: UpdateReportLanguageBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> UpdateReportLanguageOut:
    """Self-service write of the caller's own report language (issue #308).

    Writes users.locale for the caller's own row only — no rate limiting
    (a plain authenticated write with no external side effect and no abuse
    surface, unlike the email-verification endpoints).
    """
    user = session.get(User, principal.user_id)
    assert user is not None  # current_principal already required this row
    user.locale = body.report_language
    user_activity.record(
        session,
        principal.user_id,
        "settings",
        {"setting": "report_language", "value": body.report_language},
        request,
    )
    session.commit()
    return UpdateReportLanguageOut(report_language=user.locale)


class UpdateReportCurrencyBody(BaseModel):
    # Not a Literal (unlike UpdateReportLanguageBody's 2-value report_
    # language): VALID_CURRENCIES has 15 members and is the actual
    # cross-checked source of truth used elsewhere for this field (e.g.
    # app/schemas/holdings.py's currency validator) — checking membership
    # against it directly here avoids adding a THIRD hand-kept 15-value
    # whitelist that could drift from the other two.
    report_currency: str

    @field_validator("report_currency")
    @classmethod
    def _validate_report_currency(cls, v: str) -> str:
        if v not in VALID_CURRENCIES:
            raise ValueError(f"unrecognized currency {v!r} — not in VALID_CURRENCIES")
        return v


class UpdateReportCurrencyOut(BaseModel):
    report_currency: str


@router.patch("/report-currency", response_model=UpdateReportCurrencyOut)
def update_report_currency(
    request: Request,
    body: UpdateReportCurrencyBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> UpdateReportCurrencyOut:
    """Self-service write of the caller's own report/base currency (issue
    #350 item 1) — same shape as update_report_language above: writes
    users.base_currency for the caller's own row only, no rate limiting.

    A real change also appends `report_currency_changes` (issue #372).
    Historical `portfolio_value_snapshots.base_currency` is not rewritten.
    """
    user = session.get(User, principal.user_id)
    assert user is not None  # current_principal already required this row
    apply_report_currency_change(
        session,
        user,
        body.report_currency,
        source="self",
        actor_user_id=user.id,
    )
    user_activity.record(
        session,
        principal.user_id,
        "settings",
        {"setting": "report_currency", "value": body.report_currency},
        request,
    )
    session.commit()
    return UpdateReportCurrencyOut(report_currency=user.base_currency)


class UpdateEmailSectionsBody(BaseModel):
    email_sections: list[ReportSectionKey]


class UpdateEmailSectionsOut(BaseModel):
    email_sections: list[ReportSectionKey]


@router.patch("/email-sections", response_model=UpdateEmailSectionsOut)
def update_email_sections(
    request: Request,
    body: UpdateEmailSectionsBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> UpdateEmailSectionsOut:
    """Self-service write of the caller's own briefing email sections (#967)."""
    user = session.get(User, principal.user_id)
    assert user is not None
    selected = set(body.email_sections)
    normalized: list[ReportSectionKey] = [key for key in SECTION_ORDER if key in selected]
    user.email_sections = list(normalized)
    user_activity.record(
        session,
        principal.user_id,
        "settings",
        {"setting": "email_sections", "value": list(normalized)},
        request,
    )
    session.commit()
    return UpdateEmailSectionsOut(email_sections=normalized)


class UpdateNewsFlashBody(BaseModel):
    enabled: bool


class UpdateNewsFlashOut(BaseModel):
    news_flash_enabled: bool


@router.patch("/news-flash", response_model=UpdateNewsFlashOut)
def update_news_flash(
    request: Request,
    body: UpdateNewsFlashBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> UpdateNewsFlashOut:
    """Self-service opt-in/out of Jade News Flash emails (#970)."""
    user = session.get(User, principal.user_id)
    assert user is not None
    if body.enabled and not subscription.is_jade(user):
        raise HTTPException(status_code=403, detail="subscription_required")
    user.news_flash_enabled = body.enabled
    user_activity.record(
        session,
        principal.user_id,
        "settings",
        {"setting": "news_flash_enabled", "value": body.enabled},
        request,
    )
    session.commit()
    return UpdateNewsFlashOut(news_flash_enabled=user.news_flash_enabled)


@router.put("/email-recipient", response_model=EmailDeliveryOut)
def update_email_recipient(
    request: Request,
    body: EmailRecipientBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> EmailDeliveryOut:
    """Choose the receiving email address (#979)."""
    user = session.get(User, principal.user_id)
    assert user is not None
    try:
        return email_recipient.select_recipient(session, user, body.recipient, request=request)
    except email_recipient.EmailRecipientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None


@router.post("/backup-email", response_model=EmailDeliveryOut)
def add_backup_email(
    request: Request,
    body: BackupEmailBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> EmailDeliveryOut:
    """Add or resend a backup email verification (#979)."""
    user = session.get(User, principal.user_id)
    assert user is not None
    try:
        return email_recipient.request_backup(session, user, body.email, request=request)
    except email_recipient.EmailRecipientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None


@router.delete("/backup-email", response_model=EmailDeliveryOut)
def remove_backup_email(
    request: Request,
    confirm: bool = Query(default=False),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> EmailDeliveryOut:
    """Remove the backup email address (#979)."""
    user = session.get(User, principal.user_id)
    assert user is not None
    try:
        return email_recipient.remove_backup(session, user, confirm=confirm, request=request)
    except email_recipient.EmailRecipientError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None


@router.get("/change-password/altcha-challenge")
def change_password_altcha_challenge(
    _principal: Principal = Depends(current_principal),
) -> dict[str, object]:
    """Self-hosted Altcha PoW challenge for the authenticated
    `/profile/change-password` widget (issue #393).

    Authed because the page is session-only; proxy.ts injects the Bearer
    token on the browser GET through `/api/me/...`. Stateless: the
    challenge signs its own expiry, same as GET /auth/altcha-challenge.
    """
    return create_change_password_challenge()


class ChangePasswordAltchaVerifyBody(BaseModel):
    # Base64-encoded Altcha v1 solution payload, from the widget's own
    # hidden form field (default field name "altcha").
    altcha: str


@router.post("/change-password/altcha-verify", status_code=status.HTTP_204_NO_CONTENT)
def verify_change_password_altcha(
    body: ChangePasswordAltchaVerifyBody,
    _principal: Principal = Depends(current_principal),
) -> Response:
    """Verify a solved change-password PoW payload. The Next.js server
    action calls this before talking to the Auth provider — a False
    result must not proceed to `updateUser`.
    """
    if not verify_change_password_solution(body.altcha):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid captcha")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/subscription/quote", response_model=SubscriptionQuoteOut)
def subscription_quote(
    type: Literal["weekly", "mwf", "daily", "jade"],
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SubscriptionQuoteOut:
    return subscription.quote(session, principal.user_id, today_et(), type)


@router.post("/subscription", response_model=SubscriptionOut)
def set_subscription(
    request: Request,
    body: SubscriptionBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SubscriptionOut:
    today = today_et()
    try:
        user = subscription.set_plan(session, principal.user_id, today, body.type)
    except subscription.SubscriptionError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.code) from None
    user_activity.record(
        session,
        principal.user_id,
        "subscription",
        {"action": "subscribe", "plan": body.type, "source": "web"},
        request,
    )
    session.commit()
    subscription.maybe_send_low_balance_reminder(session, principal.user_id)
    return subscription.summary(user, today)


@router.post("/subscription/cancel", response_model=SubscriptionOut)
def cancel_subscription(
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SubscriptionOut:
    today = today_et()
    try:
        user = subscription.cancel(session, principal.user_id, today)
    except subscription.SubscriptionError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.code) from None
    user_activity.record(
        session,
        principal.user_id,
        "subscription",
        {"action": "cancel", "plan": user.subscription_type, "source": "web"},
        request,
    )
    session.commit()
    return subscription.summary(user, today)


@router.post("/subscription/resume", response_model=SubscriptionOut)
def resume_subscription(
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SubscriptionOut:
    today = today_et()
    try:
        user = subscription.resume(session, principal.user_id, today)
    except subscription.SubscriptionError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.code) from None
    user_activity.record(
        session,
        principal.user_id,
        "subscription",
        {"action": "resume", "plan": user.subscription_type, "source": "web"},
        request,
    )
    session.commit()
    return subscription.summary(user, today)


PASSKEY_DELETION_MAX_AGE_SECONDS = 300


class PasswordCheckBody(BaseModel):
    password: SecretStr


def _check_user_password(user_id: UUID, email: str, password: SecretStr) -> None:
    rate_limit_password_check(str(user_id))
    try:
        password_ok = verify_user_password(email, password.get_secret_value())
    except AuthProviderError:
        raise HTTPException(
            status_code=502, detail="failed to verify password; nothing was changed, retry"
        ) from None
    if not password_ok:
        raise HTTPException(status_code=403, detail="password_incorrect")


def _verify_reauth(
    session: Session,
    principal: Principal,
    account_email_addr: str,
    password: SecretStr | None,
    passkey_token: SecretStr | None,
) -> None:
    if password is not None:
        _check_user_password(principal.user_id, account_email_addr, password)
        return
    assert passkey_token is not None
    expected_sub = session.scalar(select(User.auth_subject).where(User.id == principal.user_id))
    try:
        claims = verify_access_token(passkey_token.get_secret_value())
    except InvalidAccessToken:
        raise HTTPException(status_code=403, detail="passkey_invalid") from None
    if (
        expected_sub is None
        or claims.sub != expected_sub
        or claims.passkey_at is None
        or (time.time() - claims.passkey_at) > PASSKEY_DELETION_MAX_AGE_SECONDS
    ):
        raise HTTPException(status_code=403, detail="passkey_invalid")


class ChangeAccountEmailBody(BaseModel):
    email: str
    password: SecretStr | None = None
    passkey_token: SecretStr | None = None

    @model_validator(mode="after")
    def _exactly_one_credential(self) -> ChangeAccountEmailBody:
        if (self.password is None) == (self.passkey_token is None):
            raise ValueError("exactly one of password or passkey_token is required")
        return self


class ChangeAccountEmailOut(BaseModel):
    status: Literal["changed", "verification_sent"]


@router.post("/account-email", response_model=ChangeAccountEmailOut)
def change_account_email(
    request: Request,
    body: ChangeAccountEmailBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> ChangeAccountEmailOut:
    """Change the account email via verified backup swap or new-address verification (#999)."""
    current_email = (
        principal.email
        if principal.email is not None
        else session.scalar(select(User.email).where(User.id == principal.user_id))
    )
    if current_email is None:
        raise HTTPException(status_code=403, detail="password_incorrect")
    _verify_reauth(session, principal, current_email, body.password, body.passkey_token)
    try:
        result = account_email.request_change(session, principal.user_id, body.email, request)
    except account_email.AccountEmailError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from None
    except AuthProviderError:
        raise HTTPException(
            status_code=502,
            detail="failed to update account email; nothing was changed, retry",
        ) from None
    return ChangeAccountEmailOut(status=result)


@router.post("/password-check", status_code=status.HTTP_204_NO_CONTENT)
def check_password(
    body: PasswordCheckBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    account_email = (
        principal.email
        if principal.email is not None
        else session.scalar(select(User.email).where(User.id == principal.user_id))
    )
    if account_email is None:
        raise HTTPException(status_code=403, detail="password_incorrect")
    _check_user_password(principal.user_id, account_email, body.password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class AccountDeletionOut(BaseModel):
    cash_balance: str
    refundable_cash: str
    gift_balance: str
    subscription_active: bool


class AccountDeletionBody(BaseModel):
    confirm_email: str
    password: SecretStr | None = None
    passkey_token: SecretStr | None = None
    relinquish_cash: Decimal = Decimal("0.00")
    altcha: str | None = None

    @model_validator(mode="after")
    def _exactly_one_credential(self) -> AccountDeletionBody:
        if (self.password is None) == (self.passkey_token is None):
            raise ValueError("exactly one of password or passkey_token is required")
        return self


@router.get("/account-deletion", response_model=AccountDeletionOut)
def account_deletion_summary(
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> AccountDeletionOut:
    """Dialog disclosure; the POST rechecks the balance under the ledger lock."""
    user = session.get(User, principal.user_id)
    assert user is not None
    return AccountDeletionOut(
        cash_balance=f"{user.credit_cash_balance:.2f}",
        refundable_cash=f"{credit_ledger.refundable_cash(session, user.id, datetime.now(ET)):.2f}",
        gift_balance=f"{user.credit_gift_balance:.2f}",
        subscription_active=user.subscription_status == "active",
    )


@router.get("/account-deletion/altcha-challenge")
def account_deletion_challenge(
    _principal: Principal = Depends(current_principal),
) -> dict[str, object]:
    return create_account_deletion_challenge()


@router.post("/account-deletion", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(
    body: AccountDeletionBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    """Relinquish and purge in one transaction, then delete Auth before commit."""
    account_email = (
        principal.email
        if principal.email is not None
        else session.scalar(select(User.email).where(User.id == principal.user_id))
    )
    if account_email is None or _normalize_email(body.confirm_email) != _normalize_email(
        account_email
    ):
        raise HTTPException(status_code=409, detail="confirm does not match account email")
    _verify_reauth(session, principal, account_email, body.password, body.passkey_token)

    user = credit_ledger._lock_user(session, principal.user_id)
    if _normalize_email(body.confirm_email) != _normalize_email(user.email):
        raise HTTPException(status_code=409, detail="confirm does not match account email")
    if body.relinquish_cash != user.credit_cash_balance:
        raise HTTPException(status_code=409, detail="balance_changed")
    if user.credit_cash_balance < 0:
        raise HTTPException(
            status_code=409, detail="account has a negative balance; contact info@portfonia.com"
        )
    user_id, auth_subject = user.id, user.auth_subject
    if user.credit_cash_balance > 0:
        if not verify_account_deletion_solution(body.altcha):
            raise HTTPException(status_code=400, detail="invalid captcha")
        credit_ledger.relinquish_cash(
            session,
            user,
            amount=user.credit_cash_balance,
            refundable_part=credit_ledger.refundable_cash(session, user.id, datetime.now(ET)),
        )
        session.flush()
    purge_user(session, user_id)
    session.flush()
    if auth_subject is not None:
        try:
            delete_auth_user(auth_subject)
        except AuthProviderError:
            session.rollback()
            raise HTTPException(
                status_code=502, detail="failed to delete account; nothing was changed, retry"
            ) from None
    try:
        session.commit()
    except Exception:
        session.rollback()
        logging.getLogger(__name__).error("self-deletion commit failed; user_id=%s", user_id)
        if auth_subject is not None:
            send_ops_alert("self-deletion commit failed after Auth delete", str(user_id))
        raise HTTPException(
            status_code=500, detail="failed to delete account; contact support"
        ) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class ReferralBody(BaseModel):
    email: str
    locale: Literal["en", "zh-Hans", "zh-Hant"]


@router.post("/referrals")
def refer_someone(
    body: ReferralBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> dict[str, bool]:
    email = body.email.strip().lower()
    if not email:
        raise HTTPException(status_code=422, detail="email is required")
    rate_limit_referral(str(principal.user_id))
    user = session.get(User, principal.user_id)
    assert user is not None
    if (
        email == user.email.strip().lower()
        or signup_email_taken(session, email)
        or session.scalar(select(WaitlistEntry.id).where(WaitlistEntry.email == email)) is not None
    ):
        return {"received": True}
    referrer_email = user.email
    entry = WaitlistEntry(
        email=email,
        locale=body.locale,
        status="pending",
        source="referral",
        referrer_user_id=user.id,
    )
    session.add(entry)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if getattr(exc.orig, "sqlstate", None) != "23505":
            raise
        return {"received": True}
    language = {"en": "English", "zh-Hans": "Simplified Chinese", "zh-Hant": "Traditional Chinese"}[
        entry.locale
    ]
    notice = (
        "Someone joined the waitlist.\n\n"
        f"Email: {entry.email}\nLanguage: {language}\n"
        f"Submitted: {entry.created_at.astimezone(ET).strftime('%Y-%m-%d %H:%M ET')}\n\n"
        "Nothing has been done with this request yet.\n"
        f"Referred by: {referrer_email}"
    )
    try:
        send_admin_alert_task.delay(
            f"Portfonia waitlist: new request from {entry.email}", notice, severity="INFO"
        )
    except Exception:
        logging.getLogger(__name__).exception("referral: failed to enqueue admin notice")
    return {"received": True}


@router.patch("/jade/cadence", response_model=SubscriptionOut)
def set_jade_cadence(
    request: Request,
    body: JadeCadenceBody,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> SubscriptionOut:
    try:
        user = subscription.set_jade_cadence(session, principal.user_id, body.cadence)
    except subscription.SubscriptionError as exc:
        session.rollback()
        raise HTTPException(status_code=409, detail=exc.code) from None
    user_activity.record(
        session,
        principal.user_id,
        "subscription",
        {"action": "cadence", "plan": body.cadence, "source": "web"},
        request,
    )
    session.commit()
    return subscription.summary(user, today_et())


class ActivityPageBody(BaseModel):
    path: str = Field(max_length=200)


@router.post("/sessions/current/remember", status_code=status.HTTP_204_NO_CONTENT)
def remember_current_session(
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    if (
        principal.authenticated_at is None
        or (time.time() - principal.authenticated_at)
        > user_sessions.REMEMBER_RECENT_SIGN_IN_SECONDS
    ):
        raise HTTPException(status_code=403, detail="recent_sign_in_required")
    if principal.session_id is not None:
        session.execute(
            update(UserSession)
            .where(
                UserSession.user_id == principal.user_id,
                UserSession.session_id == principal.session_id,
                UserSession.revoked_at.is_(None),
            )
            .values(remembered=True)
        )
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> list[SessionOut]:
    now = datetime.now(tz=ET)
    rows = user_sessions.list_active_sessions(session, principal.user_id, now)
    result: list[SessionOut] = []
    for row in rows:
        browser, os_name = user_sessions.parse_user_agent(row.user_agent)
        result.append(
            SessionOut(
                id=row.id,
                browser=browser,
                os=os_name,
                signed_in_at=row.signed_in_at,
                last_seen_at=row.last_seen_at,
                remembered=row.remembered,
                current=row.session_id == principal.session_id,
            )
        )
    return result


@router.delete("/sessions/current", status_code=status.HTTP_204_NO_CONTENT)
def revoke_current_session(
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    if principal.session_id is not None:
        user_sessions.revoke_current_session(
            session, principal.user_id, principal.session_id, datetime.now(tz=ET)
        )
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(
    session_id: UUID,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    revoked = user_sessions.revoke_session_by_id(
        session, principal.user_id, session_id, datetime.now(tz=ET)
    )
    if not revoked:
        raise HTTPException(status_code=404, detail="session not found")
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/sessions", status_code=status.HTTP_204_NO_CONTENT)
def revoke_all_sessions(
    keep_current: bool = Query(default=False),
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    user_sessions.revoke_all_sessions(
        session,
        principal.user_id,
        datetime.now(tz=ET),
        keep_session_id=principal.session_id if keep_current else None,
    )
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/activity/page", status_code=status.HTTP_204_NO_CONTENT)
def record_activity_page(
    body: ActivityPageBody,
    request: Request,
    session: Session = Depends(get_session),
    principal: Principal = Depends(current_principal),
) -> Response:
    user_activity.record(session, principal.user_id, "page_view", {"path": body.path}, request)
    try:
        session.commit()
    except Exception:
        logging.getLogger(__name__).error("Account activity commit failed")
        session.rollback()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
