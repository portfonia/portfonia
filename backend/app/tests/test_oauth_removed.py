"""Acceptance tests verifying OAuth and MCP removal (#931)."""

from __future__ import annotations

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from alembic import command
from app.core.config import get_settings


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/.well-known/oauth-authorization-server"),
        ("POST", "/oauth/register"),
        ("GET", "/oauth/authorize"),
        ("POST", "/mcp"),
    ],
)
def test_oauth_and_mcp_endpoints_return_404(
    app_client: TestClient, method: str, path: str
) -> None:
    resp = app_client.request(method, path)
    assert resp.status_code == 404


def test_drop_oauth_migration_removes_tables(alembic_cfg: Config) -> None:
    script = ScriptDirectory.from_config(alembic_cfg)
    assert script.get_heads() == ["k93200000001"]
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(get_settings().database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert "oauth_clients" not in tables
        assert "oauth_requests" not in tables
    finally:
        engine.dispose()
