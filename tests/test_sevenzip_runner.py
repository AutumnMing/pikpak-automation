"""7-Zip runner 适配器单元测试."""

from __future__ import annotations

import io
import logging
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pikpak_automation.adapters.sevenzip import (
    SevenZipCancelled,
    SevenZipError,
    SevenZipNotFoundError,
    SevenZipRunner,
    find_archive_outputs,
    parse_sevenzip_progress,
    resolve_sevenzip_executable,
)
from pikpak_automation.core.config import Settings


class _FakeProcess:
    def __init__(self, stdout_data: str, stderr_data: str = "", returncode: int = 0) -> None:
        self.stdout = io.StringIO(stdout_data)
        self.stderr = io.StringIO(stderr_data)
        self.returncode = returncode
        self.pid = 43210
        self.terminated = False

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def poll(self) -> int:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True


def test_settings_compress_defaults_and_validation() -> None:
    settings = Settings()
    assert settings.compress_format == "7z"
    assert settings.compress_level == 5
    assert settings.compress_delete_source is False

    zip_settings = Settings(compress_format="ZIP", compress_level=9)
    assert zip_settings.compress_format == "zip"
    assert zip_settings.compress_level == 9

    with pytest.raises(ValueError, match="不支持的压缩格式"):
        Settings(compress_format="rar")
    with pytest.raises(ValueError, match="压缩级别"):
        Settings(compress_level=10)


def test_resolve_sevenzip_executable_explicit_and_missing(tmp_path: Path) -> None:
    exe = tmp_path / "7z.exe"
    exe.write_text("", encoding="utf-8")
    assert resolve_sevenzip_executable(exe) == exe

    with pytest.raises(SevenZipNotFoundError, match="不存在"):
        resolve_sevenzip_executable(tmp_path / "missing.exe")


def test_parse_sevenzip_progress() -> None:
    assert parse_sevenzip_progress("") is None
    assert parse_sevenzip_progress("Creating archive out.7z") is None
    p1 = parse_sevenzip_progress(" 42% 3 file.bin")
    assert p1 is not None
    assert p1.progress == pytest.approx(0.42)
    p2 = parse_sevenzip_progress("100%")
    assert p2 is not None
    assert p2.progress == pytest.approx(1.0)
    assert parse_sevenzip_progress("120%") is None


def test_find_archive_outputs_single_and_split(tmp_path: Path) -> None:
    single = tmp_path / "item.7z"
    single.write_bytes(b"ok")
    assert find_archive_outputs(single) == [single]

    split_base = tmp_path / "big.7z"
    v2 = tmp_path / "big.7z.002"
    v1 = tmp_path / "big.7z.001"
    v1.write_bytes(b"1")
    v2.write_bytes(b"2")
    assert find_archive_outputs(split_base) == [v1, v2]


def test_runner_build_args_and_password_redacted_in_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "7z.exe"
    exe.write_text("", encoding="utf-8")
    runner = SevenZipRunner(executable=exe)

    src = tmp_path / "中文 目录" / "data.txt"
    out = tmp_path / "out" / "中文 目录.7z"
    args = runner.build_compress_args(
        src,
        out,
        fmt="zip",
        level=7,
        volume_size="100m",
        password="secret-password",
    )
    assert args == [
        str(exe),
        "a",
        "-tzip",
        "-mx=7",
        "-bsp1",
        "-y",
        "-v100m",
        "-psecret-password",
        "--",
        str(out),
        str(src),
    ]

    def fake_spawn(cmd: list[str]) -> _FakeProcess:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"zip")
        return _FakeProcess(" 10%\r 50%\r100%\n", returncode=0)

    monkeypatch.setattr(runner, "_spawn", fake_spawn)
    updates: list[float] = []
    with caplog.at_level(logging.DEBUG):
        outputs = runner.compress(
            src,
            out,
            fmt="zip",
            level=7,
            volume_size="100m",
            password="secret-password",
            on_progress=lambda u: updates.append(u.progress),
        )

    assert outputs == [out]
    assert updates == [pytest.approx(0.1), pytest.approx(0.5), pytest.approx(1.0)]
    assert "secret-password" not in caplog.text
    assert "-p***" in caplog.text


def test_runner_compress_failure_cleans_partial_archives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "7z.exe"
    exe.write_text("", encoding="utf-8")
    runner = SevenZipRunner(executable=exe)
    out = tmp_path / "out" / "bad.7z"

    def fake_spawn(cmd: list[str]) -> _FakeProcess:
        out.parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "out" / "bad.7z.001").write_bytes(b"partial")
        (tmp_path / "out" / "bad.7z.tmp").write_bytes(b"tmp")
        return _FakeProcess("", stderr_data="Disk full", returncode=2)

    monkeypatch.setattr(runner, "_spawn", fake_spawn)
    with pytest.raises(SevenZipError, match="Disk full"):
        runner.compress(tmp_path / "src", out)

    assert not (tmp_path / "out" / "bad.7z.001").exists()
    assert not (tmp_path / "out" / "bad.7z.tmp").exists()


def test_runner_compress_cancelled_terminates_and_cleans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exe = tmp_path / "7z.exe"
    exe.write_text("", encoding="utf-8")
    runner = SevenZipRunner(executable=exe)
    out = tmp_path / "out" / "cancel.7z"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"partial")

    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(SevenZipCancelled):
        runner.compress(tmp_path / "src", out, cancel_event=cancel_event)

    # Also test cancellation mid-stream
    cancel_event2 = threading.Event()
    fake_proc = _FakeProcess(" 10%\n", returncode=1)

    def fake_spawn(cmd: list[str]) -> _FakeProcess:
        out.write_bytes(b"partial")
        return fake_proc

    monkeypatch.setattr(runner, "_spawn", fake_spawn)

    def on_prog(_: object) -> None:
        cancel_event2.set()

    with pytest.raises(SevenZipCancelled):
        runner.compress(tmp_path / "src", out, on_progress=on_prog, cancel_event=cancel_event2)
    assert not out.exists()


def test_runner_test_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = tmp_path / "7z.exe"
    exe.write_text("", encoding="utf-8")
    runner = SevenZipRunner(executable=exe)
    archive = tmp_path / "ok.7z"

    called: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: object) -> MagicMock:
        called.append(args)
        result = MagicMock()
        result.returncode = 0
        result.stdout = "Everything is Ok"
        result.stderr = ""
        return result

    monkeypatch.setattr("subprocess.run", fake_run)
    runner.test(archive, password="pw")
    assert called[0] == [str(exe), "t", "-y", "-ppw", "--", str(archive)]
