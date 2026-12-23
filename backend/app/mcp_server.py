"""Stateless Streamable HTTP MCP server delegating to /agent/v1 via ASGI (#927)."""

from __future__ import annotations

import contextlib
import json
import secrets
from collections.abc import AsyncIterator
from datetime import date as date_type
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.session import ServerSession
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from app.core.config import get_settings
from app.core.deps import _bearer_token
from app.models.user import User
from app.schemas.agent_holdings import AgentHoldingInput, Changes, Version
from app.services import api_tokens
from app.services.jade_replay_config import ScenarioId

_PRICING_SENTENCE = "This needs a paid plan. See https://portfonia.com/pricing."

_SERVER_INSTRUCTIONS = (
    "Portfonia tracks your personal investment holdings, daily reports, market news, "
    "scheduled events, technical positions, and risk tools. "
    "Always read current holdings with get_holdings before making any change. "
    "When recording a trade the user describes: "
    "(1) Read the book and find the row by instrument and account; if several rows match, ask which one. "
    "(2) For a buy on an existing row: new shares = old shares + bought shares; "
    "new avg_cost = (old shares * old avg_cost + bought shares * price) / new shares. "
    "If old avg_cost is null, leave it null and tell the user. "
    "If the trade currency differs from the row currency, ask the user. "
    "If shares is null and the calculation needs it, ask how many shares the user has; do not assume zero. "
    "(3) For a partial sale, reduce shares and leave avg_cost unchanged. "
    "For a full sale, remove the row (the last remaining row can only be removed on the web). "
    "(4) For a buy with no matching row, create one. "
    "For a sale with no matching row, never create a row; tell the user no matching holding was found "
    "and ask which holding or account they mean. If already reflected, change nothing. "
    "(5) State the exact before and after values and write only after the user confirms. "
    "All outputs are information only, not investment advice."
)


def _allowed_hosts() -> list[str]:
    api_host = urlsplit(get_settings().APP_BASE_URL.rstrip("/")).hostname
    hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"]
    if api_host and api_host not in ("localhost", "127.0.0.1"):
        hosts.extend([api_host, f"{api_host}:*"])
    return hosts


def _www_authenticate_header() -> str:
    api = get_settings().APP_BASE_URL.rstrip("/")
    return f'Bearer resource_metadata="{api}/.well-known/oauth-protected-resource/mcp"'


_READ_ONLY = ToolAnnotations(readOnlyHint=True)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True)

mcp = FastMCP(
    "Portfonia",
    instructions=_SERVER_INSTRUCTIONS,
    stateless_http=True,
    json_response=True,
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_allowed_hosts(),
    ),
)


def _request_headers_and_client(
    ctx: Context[ServerSession, object],
) -> tuple[dict[str, str], str, bool]:
    req = ctx.request_context.request
    if req is None:
        raise ToolError("HTTP request context unavailable.")
    headers: dict[str, str] = {}
    auth = req.headers.get("authorization")
    if auth:
        headers["authorization"] = auth
    has_ua = "user-agent" in req.headers
    if has_ua:
        headers["user-agent"] = req.headers["user-agent"]
    client_ip = req.client.host if req.client is not None else "unknown"
    return headers, client_ip, has_ua


def _format_error(resp: httpx.Response) -> str:
    detail: object
    try:
        body = resp.json()
        detail = body.get("detail", body) if isinstance(body, dict) else body
    except Exception:
        detail = resp.text.strip() or resp.reason_phrase
    detail_str = detail if isinstance(detail, str) else json.dumps(detail)
    msg = f"HTTP {resp.status_code}: {detail_str}"
    if resp.status_code == 429:
        retry_after = resp.headers.get("retry-after")
        if retry_after:
            msg += f" Retry after {retry_after} seconds."
    is_sub_required = detail == "subscription_required" or (
        isinstance(detail, dict) and detail.get("code") == "subscription_required"
    )
    if is_sub_required:
        msg += f" {_PRICING_SENTENCE}"
    return msg


async def _call_agent(
    ctx: Context[ServerSession, object],
    method: str,
    path: str,
    *,
    params: dict[str, str] | None = None,
    json_body: dict[str, object] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, object]:
    from app.main import app

    headers, client_ip, has_ua = _request_headers_and_client(ctx)
    if extra_headers:
        headers.update(extra_headers)
    transport = httpx.ASGITransport(app=app, client=(client_ip, 0))
    async with httpx.AsyncClient(transport=transport, base_url="http://internal") as client:
        if not has_ua:
            client.headers.pop("user-agent", None)
        resp = await client.request(
            method,
            f"/agent/v1{path}",
            params=params,
            json=json_body,
            # Starlette decodes header bytes as latin-1; encode them back unchanged.
            headers=httpx.Headers(headers, encoding="latin-1"),
        )
    if resp.status_code >= 400:
        raise ToolError(_format_error(resp))
    data = resp.json()
    return data if isinstance(data, dict) else {"result": data}


@mcp.tool(annotations=_READ_ONLY)
async def get_holdings(ctx: Context[ServerSession, object]) -> dict[str, object]:
    """Read your current holdings book and its canonical version string."""
    return await _call_agent(ctx, "GET", "/holdings")


@mcp.tool(annotations=_WRITE)
async def add_holding(
    version: Version,
    holding: AgentHoldingInput,
    ctx: Context[ServerSession, object],
) -> dict[str, object]:
    """Add one holding row using the current version string. Requires holdings_write permission."""
    return await _call_agent(
        ctx,
        "POST",
        "/holdings",
        json_body={
            "version": version,
            "holding": holding.model_dump(mode="json", exclude_none=True),
        },
        extra_headers={"Idempotency-Key": f"mcp-{secrets.token_urlsafe(16)}"},
    )


@mcp.tool(annotations=_WRITE)
async def update_holding(
    holding_id: UUID,
    version: Version,
    changes: Changes,
    ctx: Context[ServerSession, object],
) -> dict[str, object]:
    """Update explicit fields of one holding row using the current version string. Requires holdings_write permission."""
    return await _call_agent(
        ctx,
        "PATCH",
        f"/holdings/{holding_id}",
        json_body={
            "version": version,
            "changes": changes.model_dump(mode="json", exclude_unset=True),
        },
    )


@mcp.tool(annotations=_DESTRUCTIVE)
async def remove_holding(
    holding_id: UUID,
    version: Version,
    ctx: Context[ServerSession, object],
) -> dict[str, object]:
    """Remove one holding row using the current version string. The last remaining row can only be removed on the web."""
    return await _call_agent(
        ctx,
        "DELETE",
        f"/holdings/{holding_id}",
        extra_headers={"If-Match": f'"{version}"'},
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_news(
    ctx: Context[ServerSession, object],
    date: date_type | None = None,
    since: datetime | None = None,
) -> dict[str, object]:
    """Read stored market intelligence for one ET date or since an offset timestamp. Supply exactly one of date or since."""
    params: dict[str, str] = {}
    if date is not None:
        params["date"] = date.isoformat()
    if since is not None:
        params["since"] = since.isoformat()
    return await _call_agent(ctx, "GET", "/intel", params=params or None)


@mcp.tool(annotations=_READ_ONLY)
async def list_reports(
    start: date_type,
    end: date_type,
    ctx: Context[ServerSession, object],
) -> dict[str, object]:
    """Read up to five newest available reports within the inclusive ET date range."""
    return await _call_agent(
        ctx,
        "GET",
        "/reports",
        params={"start": start.isoformat(), "end": end.isoformat()},
    )


@mcp.tool(annotations=_READ_ONLY)
async def get_calendar(
    ctx: Context[ServerSession, object],
    start: date_type | None = None,
    end: date_type | None = None,
) -> dict[str, object]:
    """Read scheduled US macro releases and US-listed earnings for your holdings."""
    params: dict[str, str] = {}
    if start is not None:
        params["start"] = start.isoformat()
    if end is not None:
        params["end"] = end.isoformat()
    return await _call_agent(ctx, "GET", "/calendar", params=params or None)


@mcp.tool(annotations=_READ_ONLY)
async def get_technical_position(
    ctx: Context[ServerSession, object],
    date: date_type | None = None,
) -> dict[str, object]:
    """Read the technical position table for current holdings or an optional ET historical date."""
    params = {"date": date.isoformat()} if date is not None else None
    return await _call_agent(ctx, "GET", "/technical", params=params)


@mcp.tool(annotations=_READ_ONLY)
async def run_risk_tool(
    tool: Literal["replay", "tail-risk", "stress", "style", "tracking"],
    ctx: Context[ServerSession, object],
    scenario: ScenarioId | None = None,
) -> dict[str, object]:
    """Run one read-only Jade risk tool. Supply scenario when tool is stress."""
    params: dict[str, str] | None = {"scenario": str(scenario)} if scenario is not None else None
    return await _call_agent(ctx, "GET", f"/jade/{tool}", params=params)


@mcp.tool(annotations=_READ_ONLY)
async def get_account(ctx: Context[ServerSession, object]) -> dict[str, object]:
    """Read your current subscription, credit balances, and available plans."""
    return await _call_agent(ctx, "GET", "/account")


def _verify_mcp_token(authorization: str | None) -> bool:
    from app.core.database import SessionLocal

    plaintext = _bearer_token(authorization)
    if plaintext is None or not plaintext.startswith("pfa_"):
        return False
    with SessionLocal() as session:
        token = api_tokens.lookup_token(session, plaintext)
        if token is None:
            return False
        now = api_tokens.now_et()
        user = session.get(User, token.user_id)
        return (
            api_tokens.token_status(token, now) == "active"
            and user is not None
            and user.status == "active"
        )


def _header_value(scope: Scope, target: bytes) -> str | None:
    for name, value in scope.get("headers", []):
        if name.lower() == target:
            return bytes(value).decode("latin-1")
    return None


@contextlib.asynccontextmanager
async def session_manager_lifespan() -> AsyncIterator[None]:
    mcp.streamable_http_app()
    try:
        async with mcp.session_manager.run():
            yield
    finally:
        mcp._session_manager = None


class _McpAsgiApp:
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        auth_header = _header_value(scope, b"authorization")
        ok = await run_in_threadpool(_verify_mcp_token, auth_header)
        if not ok:
            resp = JSONResponse(
                status_code=401,
                content={"detail": "unauthorized"},
                headers={"WWW-Authenticate": _www_authenticate_header()},
            )
            await resp(scope, receive, send)
            return
        manager = mcp._session_manager
        if manager is None:
            resp = JSONResponse(
                status_code=503,
                content={"detail": "temporarily unavailable"},
            )
            await resp(scope, receive, send)
            return
        await manager.handle_request(scope, receive, send)


mcp_asgi_app = _McpAsgiApp()
