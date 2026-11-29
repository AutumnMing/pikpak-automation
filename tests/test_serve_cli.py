"""pk serve CLI 命令测试."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from typer.testing import CliRunner

from pikpak_automation.cli.main import app


def test_serve_cli_defaults() -> None:
    runner = CliRunner()
    with patch(
        "pikpak_automation.cli.commands.runtime._serve", new_callable=AsyncMock
    ) as mock_serve:
        result = runner.invoke(app, ["serve"])
        assert result.exit_code == 0
        mock_serve.assert_awaited_once()
        _, kwargs = mock_serve.call_args
        assert kwargs["port"] == 8765
        assert kwargs["open_browser"] is True
        assert kwargs["run_worker"] is True


def test_serve_cli_no_browser_and_no_worker() -> None:
    runner = CliRunner()
    with patch(
        "pikpak_automation.cli.commands.runtime._serve", new_callable=AsyncMock
    ) as mock_serve:
        result = runner.invoke(
            app,
            ["serve", "--port", "9000", "--no-browser", "--no-worker", "--workers", "4"],
        )
        assert result.exit_code == 0
        mock_serve.assert_awaited_once()
        _, kwargs = mock_serve.call_args
        assert kwargs["port"] == 9000
        assert kwargs["workers"] == 4
        assert kwargs["open_browser"] is False
        assert kwargs["run_worker"] is False
