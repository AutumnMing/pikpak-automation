"""compress CLI 与 cron compress 调度测试."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from typer.testing import CliRunner

from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.cli.main import app
from pikpak_automation.core.config import Settings
from pikpak_automation.services.compress_service import CompressItemResult, CompressResult

runner = CliRunner()


def test_compress_run_ask_password_and_upload(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    f1 = src / "a.txt"
    f1.write_text("hello", encoding="utf-8")

    fake_service = MagicMock()
    fake_service.compress_batch.return_value = CompressResult(
        source_dir=str(src),
        output_dir=str(out),
        format="7z",
        compressed=[
            CompressItemResult(
                source=str(f1),
                archives=[str(out / "a.txt.7z")],
                status="compressed",
                verified=True,
            )
        ],
        total=1,
    )
    fake_transfer = MagicMock()
    fake_transfer.upload.return_value = UploadResult(file_id="fid1", name="a.txt.7z")

    mp = monkeypatch
    assert hasattr(mp, "setattr")
    mp.setattr(
        "pikpak_automation.cli.commands.compress.CompressService",
        lambda _: fake_service,
    )
    mp.setattr(
        "pikpak_automation.cli.commands.compress.build_transfer_service",
        lambda *args, **kwargs: fake_transfer,
    )
    mp.setattr(
        "pikpak_automation.cli.common.get_settings",
        lambda: Settings(database_url=f"sqlite+aiosqlite:///{(tmp_path / 'db.sqlite').as_posix()}"),
    )

    result = runner.invoke(
        app,
        [
            "compress",
            "run",
            str(src),
            "-o",
            str(out),
            "--ask-password",
            "--delete-source",
            "-p",
            "remote_dir",
            "--json",
        ],
        input="my-pw\nmy-pw\n",
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["total"] == 1
    assert len(data["uploaded"]) == 1
    assert fake_service.compress_batch.call_args.kwargs["password"] == "my-pw"
    assert fake_service.compress_batch.call_args.kwargs["defer_delete_source"] is True
    assert not f1.exists()


def test_compress_submit_does_not_store_password(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    db_path = tmp_path / "jobs.db"
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        compress_password="env-secret-password",
    )
    mp = monkeypatch
    assert hasattr(mp, "setattr")
    mp.setattr("pikpak_automation.cli.common.get_settings", lambda: settings)

    result = runner.invoke(
        app,
        [
            "compress",
            "submit",
            str(src),
            "--format",
            "zip",
            "--level",
            "7",
            "--volume-size",
            "100m",
            "-p",
            "folder_123",
            "--delete-source",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["kind"] == "compress"
    assert data["payload"]["format"] == "zip"
    assert data["payload"]["level"] == 7
    assert data["payload"]["volume_size"] == "100m"
    assert data["payload"]["delete_source"] is True
    assert data["payload"]["upload"]["parent_id"] == "folder_123"
    assert "password" not in data["payload"]
    assert "env-secret-password" not in result.stdout


def test_cron_add_compress(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    db_path = tmp_path / "cron.db"
    settings = Settings(database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}")

    mp = monkeypatch
    assert hasattr(mp, "setattr")
    mp.setattr("pikpak_automation.cli.common.get_settings", lambda: settings)

    result = runner.invoke(
        app,
        [
            "cron",
            "add",
            "nightly-compress",
            "--cron",
            "0 2 * * *",
            "--kind",
            "compress",
            "--path",
            str(src),
            "--output-dir",
            str(tmp_path / "out"),
            "--format",
            "7z",
            "--level",
            "5",
            "--volume-size",
            "500m",
            "--overwrite",
            "--delete-source",
            "-p",
            "p_root",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["id"] == "nightly-compress"
    assert data["kind"] == "compress"
    assert data["payload"]["source_dir"] == str(src)
    assert data["payload"]["overwrite"] is True
    assert data["payload"]["delete_source"] is True
    assert data["payload"]["upload"]["parent_id"] == "p_root"
