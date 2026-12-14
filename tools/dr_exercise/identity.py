"""Disposable loopback-only Supabase protocol fixture. No external endpoints."""

import json
import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://issuer.dr.test/auth/v1"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "exercise"
USERS = {f"{letter}@example.com": str(uuid4()) for letter in "ab"}
sessions: dict[str, str] = {}


def issue(email: str) -> dict[str, object]:
    now = int(time.time())
    session = str(uuid4())
    user = {
        "id": USERS[email],
        "email": email,
        "role": "authenticated",
        "aud": "authenticated",
        "app_metadata": {"provider": "email"},
        "user_metadata": {},
        "created_at": "2025-01-01T00:00:00Z",
    }
    token = jwt.encode(
        dict(
            sub=USERS[email],
            email=email,
            role="authenticated",
            aud="authenticated",
            iss=ISSUER,
            iat=now,
            exp=now + 1800,
            session_id=session,
            amr=[{"method": "password", "timestamp": now}],
        ),
        KEY,
        algorithm="RS256",
        headers={"kid": KID},
    )
    refresh = secrets.token_urlsafe()
    sessions[refresh] = email
    return dict(
        access_token=token,
        refresh_token=refresh,
        token_type="bearer",
        expires_in=1800,
        expires_at=now + 1800,
        user=user,
    )


def handle(
    method: str, path: str, body: dict[str, str], authorization: str, password: str
) -> tuple[int, object]:
    if method == "GET" and path == "/auth/v1/.well-known/jwks.json":
        public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
        return 200, {"keys": [dict(public, kid=KID, alg="RS256", use="sig")]}
    if method == "POST" and path == "/auth/v1/token?grant_type=password":
        email = body.get("email", "")
        if (
            email in USERS
            and password
            and secrets.compare_digest(body.get("password", ""), password)
        ):
            return 200, issue(email)
        return 400, {"error": "invalid_grant"}
    if method == "POST" and path == "/auth/v1/token?grant_type=refresh_token":
        existing = sessions.pop(body.get("refresh_token", ""), None)
        if existing:
            return 200, issue(existing)
        return 400, {"error": "invalid_grant"}
    if (method, path) not in (
        ("GET", "/auth/v1/user"),
        ("POST", "/auth/v1/logout?scope=global"),
    ):
        return 403, {}
    try:
        claims = jwt.decode(
            authorization.removeprefix("Bearer "),
            KEY.public_key(),
            algorithms=["RS256"],
            audience="authenticated",
            issuer=ISSUER,
        )
    except jwt.InvalidTokenError:
        return 401, {}
    if method == "GET":
        return 200, {
            "id": claims["sub"],
            "email": claims["email"],
            "aud": "authenticated",
            "role": "authenticated",
            "app_metadata": {},
            "user_metadata": {},
        }
    for refresh, email in list(sessions.items()):
        if email == claims["email"]:
            del sessions[refresh]
    return 204, {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def dispatch(self) -> None:
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 <= size <= 16384 or (self.command == "GET" and size):
                raise ValueError
            body = json.loads(self.rfile.read(size) or b"{}")
            status, result = handle(
                self.command,
                self.path,
                body,
                self.headers.get("Authorization", ""),
                Path("phone.password").read_text().strip(),
            )
        except (ValueError, AttributeError, TypeError):
            status, result = 400, {}
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if status != 204:
            self.wfile.write(json.dumps(result).encode())

    do_GET = dispatch
    do_POST = dispatch


if __name__ == "__main__":
    USERS.update(json.loads(Path("subjects.json").read_text()))
    HTTPServer(("127.0.0.1", 18765), Handler).serve_forever()
