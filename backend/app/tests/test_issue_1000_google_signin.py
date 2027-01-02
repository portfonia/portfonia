"""Issue #1000 PR A — Google sign-in, sign-up, and google_subject migration."""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from unittest.mock import MagicMock

import jwt
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import get_settings
from app.models.credit_ledger import CreditLedgerEntry
from app.models.user import User
from app.models.user_activity import UserActivity
from app.models.waitlist_entry import WaitlistEntry

_CLIENT_ID = "test-google-client-id.apps.googleusercontent.com"
_CLIENT_SECRET = "test-google-client-secret"
_RAW_NONCE = "test-raw-nonce-value"

_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PUBLIC_KEY = _PRIVATE_KEY.public_key()
_OTHER_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _hash_nonce(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _make_id_token(
    *,
    sub: str = "google-sub-1",
    email: str = "alice@gmail.com",
    email_verified: bool = True,
    aud: str = _CLIENT_ID,
    iss: str = "https://accounts.google.com",
    nonce: str | None = None,
    exp_offset: int = 300,
    hd: str | None = None,
    key: rsa.RSAPrivateKey = _PRIVATE_KEY,
) -> str:
    payload: dict[str, object] = {
        "sub": sub,
        "email": email,
        "email_verified": email_verified,
        "aud": aud,
        "iss": iss,
        "exp": int(time.time()) + exp_offset,
        "nonce": _hash_nonce(_RAW_NONCE) if nonce is None else nonce,
    }
    if hd is not None:
        payload["hd"] = hd
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": "test-kid"})


@dataclass
class _GoogleHarness:
    exchange: MagicMock
    create_auth_user: MagicMock
    delete_auth_user: MagicMock
    enqueue_verification: MagicMock


@pytest.fixture
def google_harness(monkeypatch: pytest.MonkeyPatch) -> _GoogleHarness:
    from app.services import google_sign_in

    settings = get_settings()
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", _CLIENT_ID)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", SecretStr(_CLIENT_SECRET))

    exchange = MagicMock(side_effect=lambda code, **kwargs: code)
    monkeypatch.setattr(google_sign_in, "exchange_code", exchange)
    monkeypatch.setattr(google_sign_in, "_get_signing_key", lambda _token: _PUBLIC_KEY)

    create_auth = MagicMock(return_value="supabase-sub-google-new")
    delete_auth = MagicMock()
    enqueue = MagicMock()
    monkeypatch.setattr("app.routers.auth.create_auth_user", create_auth)
    monkeypatch.setattr("app.routers.auth.delete_auth_user", delete_auth)
    monkeypatch.setattr("app.routers.auth.enqueue_account_verification", enqueue)
    return _GoogleHarness(
        exchange=exchange,
        create_auth_user=create_auth,
        delete_auth_user=delete_auth,
        enqueue_verification=enqueue,
    )


def _seed_account(
    session: Session,
    *,
    email: str,
    status: str = "active",
    verified: bool = True,
    google_subject: str | None = None,
) -> User:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        auth_provider="supabase",
        auth_subject=f"sub-{uid}",
        email=email,
        status=status,
        locale="en",
        base_currency="USD",
        report_cadence="none",
        email_verified_at=datetime.now(UTC) if verified else None,
        google_subject=google_subject,
    )
    session.add(user)
    session.flush()
    return user


@pytest.mark.parametrize(
    ("token_kwargs", "expected_status", "expected_detail"),
    [
        ({"aud": "wrong-client-id"}, 400, "google_failed"),
        ({"iss": "https://evil.example.com"}, 400, "google_failed"),
        ({"exp_offset": -120}, 400, "google_failed"),
        ({"key": _OTHER_PRIVATE_KEY}, 400, "google_failed"),
        ({"nonce": _hash_nonce("other-nonce")}, 400, "google_failed"),
        ({"email_verified": False}, 409, "google_email_unverified"),
    ],
)
def test_1_token_checks_reject_invalid_or_unverified(
    app_client: TestClient,
    google_harness: _GoogleHarness,
    token_kwargs: dict[str, object],
    expected_status: int,
    expected_detail: str,
) -> None:
    """Acceptance 1: wrong aud/iss/exp/sig/nonce -> google_failed; unverified -> 409."""
    token = _make_id_token(**token_kwargs)  # type: ignore[arg-type]
    resp = app_client.post(
        "/auth/google",
        json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
    )
    assert resp.status_code == expected_status
    assert resp.json()["detail"] == expected_detail


@pytest.mark.parametrize(
    ("case", "email", "hd", "existing_spec", "expected_status", "expected_key", "links_subject"),
    [
        (
            "matched_by_subject",
            "alice@gmail.com",
            None,
            {"email": "alice@gmail.com", "verified": False, "google_subject": "sub-existing"},
            200,
            "sign_in",
            True,
        ),
        (
            "inactive_matched_by_subject",
            "inactive@gmail.com",
            None,
            {"email": "inactive@gmail.com", "status": "suspended", "google_subject": "sub-inact"},
            400,
            "google_failed",
            True,
        ),
        (
            "no_user_signup_required",
            "brandnew@gmail.com",
            None,
            None,
            200,
            "signup_required",
            False,
        ),
        (
            "other_google_subject",
            "taken@gmail.com",
            None,
            {"email": "taken@gmail.com", "verified": True, "google_subject": "sub-someone-else"},
            409,
            "google_other_account",
            False,
        ),
        (
            "verified_gmail_auto_links",
            "verified@gmail.com",
            None,
            {"email": "verified@gmail.com", "verified": True, "google_subject": None},
            200,
            "sign_in",
            True,
        ),
        (
            "verified_workspace_auto_links",
            "corp@acme.example",
            "acme.example",
            {"email": "corp@acme.example", "verified": True, "google_subject": None},
            200,
            "sign_in",
            True,
        ),
        (
            "unverified_gmail_rejected",
            "unverified@gmail.com",
            None,
            {"email": "unverified@gmail.com", "verified": False, "google_subject": None},
            409,
            "google_connect_in_profile",
            False,
        ),
        (
            "verified_non_authoritative_rejected",
            "personal@custom.example",
            None,
            {"email": "personal@custom.example", "verified": True, "google_subject": None},
            409,
            "google_connect_in_profile",
            False,
        ),
        (
            "inactive_matched_by_email",
            "deleted@gmail.com",
            None,
            {"email": "deleted@gmail.com", "status": "deleted", "verified": True},
            400,
            "google_failed",
            False,
        ),
    ],
)
def test_2_3_4_signin_result_table(
    app_client: TestClient,
    db_session: Session,
    google_harness: _GoogleHarness,
    case: str,
    email: str,
    hd: str | None,
    existing_spec: dict[str, object] | None,
    expected_status: int,
    expected_key: str,
    links_subject: bool,
) -> None:
    """Acceptances 2, 3, 4: signin decision table, unverified gmail, verified non-authoritative."""
    user: User | None = None
    sub = f"sub-for-{case}"
    if existing_spec is not None:
        if case in ("matched_by_subject", "inactive_matched_by_subject"):
            sub = str(existing_spec["google_subject"])
        user = _seed_account(db_session, **existing_spec)  # type: ignore[arg-type]

    token = _make_id_token(sub=sub, email=email, hd=hd, iss="accounts.google.com")
    resp = app_client.post(
        "/auth/google",
        json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
    )
    assert resp.status_code == expected_status
    body = resp.json()
    if expected_status == 200:
        assert body == {"result": expected_key, "id_token": token, "email": email}
    else:
        assert body["detail"] == expected_key

    if user is not None:
        db_session.expire_all()
        reloaded = db_session.get(User, user.id)
        assert reloaded is not None
        if links_subject:
            assert reloaded.google_subject == sub
        elif existing_spec and existing_spec.get("google_subject") is None:
            assert reloaded.google_subject is None


def test_5_changed_account_email_still_signs_in_by_google_subject(
    app_client: TestClient,
    db_session: Session,
    google_harness: _GoogleHarness,
) -> None:
    """Acceptance 5: after account email changes, the same Google subject still signs in."""
    user = _seed_account(
        db_session,
        email="new-account-email@example.com",
        verified=True,
        google_subject="google-sub-stable",
    )
    token = _make_id_token(sub="google-sub-stable", email="old-google@gmail.com")
    resp = app_client.post(
        "/auth/google",
        json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
    )
    assert resp.status_code == 200
    assert resp.json()["result"] == "sign_in"
    assert db_session.get(User, user.id) is not None


@pytest.mark.parametrize(
    ("email", "hd", "authoritative"),
    [
        ("newuser@gmail.com", None, True),
        ("nonauth@custom.example", None, False),
    ],
)
def test_6_google_signup_authoritative_and_non_authoritative(
    app_client: TestClient,
    db_session: Session,
    google_harness: _GoogleHarness,
    email: str,
    hd: str | None,
    authoritative: bool,
) -> None:
    """Acceptance 6: authoritative -> verified, grant, referral, no email; non-auth -> unverified."""
    referrer = _seed_account(db_session, email=f"ref-{authoritative}@example.com")
    db_session.add(
        WaitlistEntry(
            email=email,
            locale="en",
            status="pending",
            source="referral",
            referrer_user_id=referrer.id,
        )
    )
    db_session.flush()

    sub = f"google-sub-signup-{authoritative}"
    token = _make_id_token(sub=sub, email=email, hd=hd)
    resp = app_client.post(
        "/auth/google/signup",
        json={
            "id_token": token,
            "nonce": _RAW_NONCE,
            "tos_accepted": True,
            "locale": "zh",
        },
    )
    assert resp.status_code == 201
    created = db_session.scalar(select(User).where(User.email == email))
    assert created is not None
    assert created.google_subject == sub
    assert created.password_set is True
    assert created.invited_by == referrer.id
    assert created.locale == "zh"

    grants = db_session.scalars(
        select(CreditLedgerEntry).where(
            CreditLedgerEntry.user_id == created.id,
            CreditLedgerEntry.reason == "signup_grant",
        )
    ).all()
    activity = db_session.scalar(
        select(UserActivity).where(
            UserActivity.user_id == created.id,
            UserActivity.event == "web_signup",
        )
    )
    assert activity is not None
    assert activity.detail.get("method") == "google"

    if authoritative:
        assert created.email_verified_at is not None
        assert len(grants) == 1
        google_harness.enqueue_verification.assert_not_called()
    else:
        assert created.email_verified_at is None
        assert len(grants) == 0
        google_harness.enqueue_verification.assert_called_once_with(created.id)


@pytest.mark.parametrize("payload_extra", [{}, {"tos_accepted": False}])
def test_7_google_signup_requires_terms_acceptance(
    app_client: TestClient,
    google_harness: _GoogleHarness,
    payload_extra: dict[str, object],
) -> None:
    """Acceptance 7: missing or false tos_accepted -> 422, no Auth user created."""
    token = _make_id_token(email="notos@gmail.com")
    resp = app_client.post(
        "/auth/google/signup",
        json={"id_token": token, "nonce": _RAW_NONCE, **payload_extra},
    )
    assert resp.status_code == 422
    google_harness.create_auth_user.assert_not_called()


def test_9_backend_returns_404_when_google_settings_unset(
    app_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance 9 (backend): routes return 404 when Google credentials are unset."""
    settings = get_settings()
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", None)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", None)

    token = _make_id_token()
    r1 = app_client.post(
        "/auth/google",
        json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
    )
    r2 = app_client.post(
        "/auth/google/signup",
        json={"id_token": token, "nonce": _RAW_NONCE, "tos_accepted": True},
    )
    assert r1.status_code == 404
    assert r2.status_code == 404


def test_google_signin_rate_limited_10_per_minute(
    app_client: TestClient,
    google_harness: _GoogleHarness,
) -> None:
    """POST /auth/google enforces 10 requests per minute per IP."""
    token = _make_id_token(email="rl@gmail.com")
    for _ in range(10):
        resp = app_client.post(
            "/auth/google",
            json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
        )
        assert resp.status_code == 200
    resp11 = app_client.post(
        "/auth/google",
        json={"code": token, "nonce": _RAW_NONCE, "intent": "signin"},
    )
    assert resp11.status_code == 429


def test_10_migration_google_subject_upgrade_and_downgrade(alembic_cfg: Config) -> None:
    """Acceptance 10: migration adds/drops users.google_subject unique column on real Postgres."""
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k10000000001"]

    command.upgrade(alembic_cfg, "k10000000001")
    engine = create_engine(get_settings().database_url)
    u1, u2 = uuid.uuid4(), uuid.uuid4()
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users "
                    "(id, auth_provider, auth_subject, email, status, locale, base_currency, "
                    "report_cadence, google_subject) "
                    "VALUES (:id, 'supabase', :sub, 'mig1000a@example.com', 'active', 'en', "
                    "'USD', 'none', 'g-sub-1')"
                ),
                {"id": u1, "sub": f"sub-{u1}"},
            )
            with pytest.raises(IntegrityError):
                conn.execute(
                    text(
                        "INSERT INTO users "
                        "(id, auth_provider, auth_subject, email, status, locale, base_currency, "
                        "report_cadence, google_subject) "
                        "VALUES (:id, 'supabase', :sub, 'mig1000b@example.com', 'active', 'en', "
                        "'USD', 'none', 'g-sub-1')"
                    ),
                    {"id": u2, "sub": f"sub-{u2}"},
                )

        command.downgrade(alembic_cfg, "k99900000001")
        with engine.begin() as conn:
            col = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'users' AND column_name = 'google_subject'"
                )
            ).scalar_one_or_none()
            assert col is None
        command.upgrade(alembic_cfg, "k10000000001")
    finally:
        engine.dispose()
