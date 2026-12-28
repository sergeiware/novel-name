from __future__ import annotations

import asyncio
from unittest.mock import patch

import click
import pytest
from review_app.server import create_app
from typer.testing import CliRunner

from naming_engine.cli import app


def test_nn_starts_member_with_same_port_option_and_disposable_demo():
    with patch("review_app.server.run_member") as run:
        result = CliRunner().invoke(app, ["serve", "--demo", "--port", "8531"])
    assert result.exit_code == 0, result.output
    run.assert_called_once()
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert {r.path for r in run.call_args.args[0].routes} >= {"/healthz", "/api/answer"}


@pytest.mark.parametrize("options", [["--with-loop"], ["--db", "sqlite:///unused.db"]])
def test_demo_refuses_real_storage_and_search_loop(options):
    result = CliRunner().invoke(app, ["serve", "--demo", *options])
    assert result.exit_code != 0
    assert "--demo cannot" in click.unstyle(result.output)


@pytest.mark.tailnet_app_kit_clause("WA-1")
def test_cli_refuses_non_loopback_bind():
    result = CliRunner().invoke(app, ["serve", "--demo", "--host", "0.0.0.0"])
    assert result.exit_code == 2
    assert "refusing to bind non-loopback address 0.0.0.0" in result.output


def test_background_search_lives_for_app_lifespan(store):
    with patch("review_app.server.ContinuousSweepLoop") as loop:
        member = create_app(
            store, with_loop=True, project_slug="demo", min_buffer=12, interval_seconds=30
        )

        async def exercise():
            async with member.router.lifespan_context(member):
                loop.return_value.start.assert_called_once()
                loop.return_value.stop.assert_not_called()

        asyncio.run(exercise())
        loop.return_value.stop.assert_called_once()
    loop.assert_called_once_with(store, project_slug="demo", min_buffer=12, interval_seconds=30)
