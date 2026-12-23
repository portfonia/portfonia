"""Portfonia FastAPI entry point."""

import contextlib
import logging
import math
from collections.abc import AsyncIterator
from typing import TypedDict

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.routing import Route

from app import mcp_server
from app.core.agent_audit import audit_agent_request
from app.core.config import get_settings
from app.routers import (
    admin,
    agent,
    agent_schema,
    api_token_revoke,
    api_tokens,
    auth,
    email_verification,
    holdings,
    investment_context,
    invitation_letters,
    jade,
    me,
    oauth,
    paddle_webhooks,
    payments,
    portfolio,
    reports,
    unsubscribe,
)

# Without this the root logger defaults to WARNING and every logger.info() in the
# service layer (notably the _call_llm finish_reason / token-usage / cost
# instrumentation) is silently dropped — the calls exist but never reach
# .run/uvicorn.log. Configure once, at import, before any router runs. (I-DEBT-3)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
# httpx logs full URLs at INFO level, which leaks API keys in query strings
# (e.g. FRED api_key= param). Suppress to WARNING so the transport-level
# GET lines never reach the log file.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("mcp").setLevel(logging.WARNING)
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)

settings = get_settings()


class _ApiDocUrls(TypedDict):
    openapi_url: str | None
    docs_url: str | None
    redoc_url: str | None


def _api_doc_urls(app_env: str) -> _ApiDocUrls:
    """Production publishes no schema or doc UI (issue #645)."""
    if app_env == "production":
        return {"openapi_url": None, "docs_url": None, "redoc_url": None}
    return {"openapi_url": "/openapi.json", "docs_url": "/docs", "redoc_url": "/redoc"}


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with mcp_server.session_manager_lifespan():
        yield


app = FastAPI(
    title="Portfonia",
    version="0.0.1",
    lifespan=_lifespan,
    **_api_doc_urls(settings.APP_ENV),
)

app.openapi = agent_schema.with_body_components(app.openapi)  # type: ignore[method-assign]

app.middleware("http")(audit_agent_request)

# The Next.js UI calls this API from a separate origin (FRONTEND_URL). Without
# CORS the browser blocks those requests. Scoped to the configured frontend
# origin only — not a wildcard.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_URL],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_token_revoke.router, prefix="/api-tokens", tags=["api-tokens"])
app.include_router(oauth.public_router, tags=["oauth"])
app.include_router(agent.router, prefix="/agent/v1", tags=["agent"])
app.include_router(agent_schema.router)
app.include_router(holdings.router, prefix="/holdings", tags=["holdings"])
app.include_router(portfolio.router, prefix="/portfolio", tags=["portfolio"])
app.include_router(jade.router, prefix="/jade", tags=["jade"])
app.include_router(reports.router, prefix="/reports", tags=["reports"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(
    invitation_letters.router, prefix="/invitation-letters", tags=["invitation-letters"]
)
app.include_router(
    investment_context.router, prefix="/investment-context", tags=["investment-context"]
)
app.include_router(me.router, prefix="/me", tags=["me"])
app.include_router(api_tokens.router, prefix="/me", tags=["api-tokens"])
app.include_router(oauth.consent_router, prefix="/me", tags=["oauth"])
app.include_router(payments.router, prefix="/payments", tags=["payments"])
app.include_router(paddle_webhooks.router, prefix="/webhooks", tags=["webhooks"])
app.include_router(
    email_verification.router, prefix="/email-verifications", tags=["email-verifications"]
)
app.include_router(unsubscribe.router, prefix="/unsubscribe", tags=["unsubscribe"])
app.router.routes.append(Route("/mcp", endpoint=mcp_server.mcp_asgi_app))

# Pydantic/FastAPI 422 bodies include `"input"`. SecretStr does not strip it
# (validation runs on the raw string). Redact known secret fields so a public
# endpoint cannot echo a submitted password.
_SECRET_BODY_FIELDS = frozenset({"password"})


def _replace_nonfinite_for_json(value: object) -> object:
    """JSONResponse rejects inf/nan; keep 422 payloads serializable."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _replace_nonfinite_for_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_replace_nonfinite_for_json(v) for v in value]
    if isinstance(value, tuple):
        return [_replace_nonfinite_for_json(v) for v in value]
    return value


def _redact_secret_validation_errors(errors: list[object]) -> list[object]:
    redacted: list[object] = []
    for err in errors:
        if not isinstance(err, dict):
            redacted.append(err)
            continue
        loc = err.get("loc", ())
        if isinstance(loc, list | tuple) and any(part in _SECRET_BODY_FIELDS for part in loc):
            redacted.append({**err, "input": "[redacted]"})
            continue
        # A pydantic v2 "missing field" error (e.g. a second required field
        # omitted alongside the secret one) sets `input` to the *entire*
        # request body dict rather than a per-field value — that echoes a
        # sibling `password` field in plaintext even though this error's own
        # `loc` never mentions it. Scrub known secret keys out of any dict
        # `input` too, not just the loc-matched case above.
        err_input = err.get("input")
        if isinstance(err_input, dict) and any(k in err_input for k in _SECRET_BODY_FIELDS):
            scrubbed = {
                k: ("[redacted]" if k in _SECRET_BODY_FIELDS else v) for k, v in err_input.items()
            }
            redacted.append({**err, "input": scrubbed})
        else:
            redacted.append(err)
    return redacted


@app.exception_handler(RequestValidationError)
async def _hide_secrets_in_422(_request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = jsonable_encoder(_replace_nonfinite_for_json(exc.errors()))
    if not isinstance(errors, list):
        errors = [errors]
    return JSONResponse(
        status_code=422,
        content={"detail": _redact_secret_validation_errors(errors)},
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.APP_ENV}


@app.get("/")
def root() -> dict[str, str]:
    return {
        "service": "Portfonia API",
        "agent_docs": "https://portfonia.com/llms.txt",
        "agent_openapi": "https://api.portfonia.com/agent/openapi.json",
    }
