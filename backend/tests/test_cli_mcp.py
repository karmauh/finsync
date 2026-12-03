from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer
from mcp.server.mcpserver import MCPServer
from sqlalchemy import Engine
from typer.testing import CliRunner

from finsync.cli import build_app
from finsync.config import Settings
from tests.fakes import FixedClock, InMemorySecretStore
from tests.mcp_client import call, outcome

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)


def make_app(db_path: Path, runs: list[tuple[str, Any]]) -> typer.Typer:
    settings = Settings(database_path=db_path, demo_mode=True)

    def mcp_runner(server: MCPServer) -> None:
        runs.append((server.name, outcome(call(server, "list_categories"))[1]))

    return build_app(
        InMemorySecretStore(),
        settings_factory=lambda: settings,
        clock=FixedClock(NOW),
        mcp_runner=mcp_runner,
    )


def test_mcp_command_runs_server_on_existing_database(db_path: Path, engine: Engine) -> None:
    runs: list[tuple[str, Any]] = []
    app = make_app(db_path, runs)

    result = CliRunner().invoke(app, ["mcp"])

    assert (
        result.exit_code,
        result.stdout,
        [(name, len(data["categories"])) for name, data in runs],
    ) == (
        0,
        "",
        [("finsync", 14)],
    )


def test_mcp_command_requires_database(db_path: Path) -> None:
    runs: list[tuple[str, Any]] = []
    app = make_app(db_path, runs)

    result = CliRunner().invoke(app, ["mcp"])

    assert (result.exit_code, result.stderr, runs) == (
        1,
        f"Error: Database not found at {db_path}. Run 'finsync init-db' first.\n",
        [],
    )
