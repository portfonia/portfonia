"""Issue #965 passkey acceptance tests against real Postgres; Auth mocked."""

from __future__ import annotations

import time
from collections.abc import Iterator
from decimal import Decimal
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.database import get_session
from app.core.deps import current_principal
from app.core.rate_limit import (
    InMemoryBackend,
    RateLimitUnavailable,
    set_backend,
)
from app.main import app
from app.models.user import User
from app.services import auth_provider as ap
from app.services import credit_ledger as ledger
from app.services.auth_provider import AccessTokenClaims, AuthProviderError
from app.tests.conftest import TEST_USER_ID, seed_user


def _signed_token(
    *,
    sub: str,
    amr: list[dict[str, object]],
    private_key: ec.EllipticCurvePrivateKey,
) -> str:
    now = int(time.time())
    payload = {
        "sub": sub,
        "role": "authenticated",
        "aud": "authenticated",
        "iss": ap._issuer(),
        "session_id": "sess-passkey-1",
        "amr": amr,
        "iat": now,
        "exp": now + 3600,
    }
    return jwt.encode(payload, private_key, algorithm="ES256", headers={"kid": "test-kid"})


def test_verify_access_token_fills_passkey_at_from_signed_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = private_key.public_key()

    class _SigningKey:
        key = public_key

    class _Jwks:
        def get_signing_key_from_jwt(self, token: str) -> object:
            return _SigningKey()

    monkeypatch.setattr(ap, "_jwks", lambda: _Jwks())

    t1 = 1763850000
    t2 = 1763850120
    t3 = 1763850240
    token = _signed_token(
        sub="auth-sub-1",
        amr=[
            {"method": "password", "timestamp": t1},
            {"method": "passkey", "timestamp": t2},
            {"method": "passkey", "timestamp": t3},
        ],
        private_key=private_key,
    )
    claims = ap.verify_access_token(token)
    assert claims.sub == "auth-sub-1"
    assert claims.authenticated_at == float(t1)
    assert claims.passkey_at == float(t3)

    password_only = _signed_token(
        sub="auth-sub-1",
        amr=[{"method": "password", "timestamp": t1}],
        private_key=private_key,
    )
    assert ap.verify_access_token(password_only).passkey_at is None


def test_password_check_statuses_and_shared_counter(
    app_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "check@example.com")
    db_session.commit()

    verify_mock = MagicMock(return_value=True)
    monkeypatch.setattr("app.routers.me.verify_user_password", verify_mock)
    monkeypatch.setattr("app.routers.me.delete_auth_user", MagicMock(return_value=True))

    # 204 when correct
    ok_resp = app_client.post("/me/password-check", json={"password": "good-password"})
    assert ok_resp.status_code == 204

    # 403 on wrong password; share the 5-attempt counter with /me/account-deletion.
    verify_mock.return_value = False
    for _ in range(2):
        resp = app_client.post("/me/password-check", json={"password": "bad-password"})
        assert resp.status_code == 403
        assert resp.json()["detail"] == "password_incorrect"

    for _ in range(2):
        resp = app_client.post(
            "/me/account-deletion",
            json={"confirm_email": user.email, "password": "bad-password"},
        )
        assert resp.status_code == 403
        assert resp.json()["detail"] == "password_incorrect"

    # 6th attempt across both endpoints (1 success + 2 password-check + 2 account-deletion = 5)
    sixth = app_client.post("/me/password-check", json={"password": "bad-password"})
    assert sixth.status_code == 429
    assert verify_mock.call_count == 5

    # 502 when Auth is unavailable
    set_backend(InMemoryBackend())
    verify_mock.side_effect = AuthProviderError("down")
    down_resp = app_client.post("/me/password-check", json={"password": "good-password"})
    assert down_resp.status_code == 502

    # 503 when attempt counter is unavailable
    failing_backend = MagicMock()
    failing_backend.incr_with_ttl.side_effect = RateLimitUnavailable()
    set_backend(failing_backend)
    redis_down = app_client.post("/me/password-check", json={"password": "good-password"})
    assert redis_down.status_code == 503


def test_password_check_rejects_agent_token(db_session: Session) -> None:
    def _override_session() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides.pop(current_principal, None)
    try:
        client = TestClient(app)
        resp = client.post(
            "/me/password-check",
            headers={"Authorization": "Bearer pf_fake_agent_token_1234567890"},
            json={"password": "any"},
        )
        assert resp.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_account_deletion_with_valid_passkey_token_succeeds(
    app_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "pkdel@example.com")
    user.auth_subject = "auth-sub-pk"
    db_session.commit()

    delete_mock = MagicMock(return_value=True)
    verify_pw_mock = MagicMock(return_value=False)
    monkeypatch.setattr("app.routers.me.delete_auth_user", delete_mock)
    monkeypatch.setattr("app.routers.me.verify_user_password", verify_pw_mock)
    monkeypatch.setattr(
        "app.routers.me.verify_access_token",
        lambda _token: AccessTokenClaims(
            sub="auth-sub-pk",
            session_id="pk-sess",
            authenticated_at=time.time() - 10,
            passkey_at=time.time() - 10,
        ),
        raising=False,
    )

    resp = app_client.post(
        "/me/account-deletion",
        json={"confirm_email": user.email, "passkey_token": "valid-pk-jwt"},
    )
    assert resp.status_code == 204
    delete_mock.assert_called_once_with("auth-sub-pk")
    verify_pw_mock.assert_not_called()
    assert db_session.get(User, TEST_USER_ID) is None


@pytest.mark.parametrize(
    "case",
    ["other_account", "password_only", "stale_passkey"],
)
def test_account_deletion_rejects_invalid_passkey_token(
    app_client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    user = seed_user(db_session, TEST_USER_ID, "pkbad@example.com")
    user.auth_subject = "auth-sub-pk"
    ledger.record_purchase(
        db_session,
        user_id=user.id,
        credits=Decimal("5.00"),
        transaction_id="txn-pk-bad",
        note="fixture",
    )
    db_session.commit()

    now = time.time()
    if case == "other_account":
        claims = AccessTokenClaims(
            sub="other-account-sub",
            session_id="pk-sess",
            authenticated_at=now - 10,
            passkey_at=now - 10,
        )
    elif case == "password_only":
        claims = AccessTokenClaims(
            sub="auth-sub-pk",
            session_id="pk-sess",
            authenticated_at=now - 10,
            passkey_at=None,
        )
    else:
        claims = AccessTokenClaims(
            sub="auth-sub-pk",
            session_id="pk-sess",
            authenticated_at=now - 360,
            passkey_at=now - 360,
        )

    delete_mock = MagicMock(return_value=True)
    monkeypatch.setattr("app.routers.me.delete_auth_user", delete_mock)
    monkeypatch.setattr("app.routers.me.verify_access_token", lambda _t: claims, raising=False)

    resp = app_client.post(
        "/me/account-deletion",
        json={
            "confirm_email": user.email,
            "passkey_token": "bad-pk-jwt",
            "relinquish_cash": "5.00",
        },
    )
    assert resp.status_code == 403
    assert resp.json()["detail"] == "passkey_invalid"
    delete_mock.assert_not_called()
    db_session.refresh(user)
    assert user.credit_cash_balance == Decimal("5.00")


@pytest.mark.parametrize(
    "payload",
    [
        {"confirm_email": "pk422@example.com"},
        {
            "confirm_email": "pk422@example.com",
            "password": "synthetic-pw-secret-965",
            "passkey_token": "synthetic-pk-token-965",
        },
        {"passkey_token": "synthetic-pk-token-965"},
    ],
)
def test_account_deletion_requires_exactly_one_credential(
    app_client: TestClient,
    db_session: Session,
    payload: dict[str, str],
) -> None:
    seed_user(db_session, TEST_USER_ID, "pk422@example.com")
    db_session.commit()

    resp = app_client.post("/me/account-deletion", json=payload)
    assert resp.status_code == 422
    assert "synthetic-pw-secret-965" not in resp.text
    assert "synthetic-pk-token-965" not in resp.text
