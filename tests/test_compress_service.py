"""CompressService 单元测试."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pikpak_automation.adapters.sevenzip.runner import (
    SevenZipCancelled,
    SevenZipError,
    SevenZipProgress,
)
from pikpak_automation.services.compress_service import (
    CompressService,
    default_output_dir,
)


def _make_fake_runner() -> MagicMock:
    runner = MagicMock()

    def fake_compress(
        source: Path,
        archive_path: Path,
        *,
        fmt: str = "7z",
        level: int = 5,
        volume_size: str | None = None,
        password: str | None = None,
        on_progress: object = None,
        cancel_event: threading.Event | None = None,
    ) -> list[Path]:
        if callable(on_progress):
            on_progress(SevenZipProgress(progress=0.5))
            on_progress(SevenZipProgress(progress=1.0))
        if volume_size:
            p1 = archive_path.parent / f"{archive_path.name}.001"
            p2 = archive_path.parent / f"{archive_path.name}.002"
            p1.write_bytes(b"v1")
            p2.write_bytes(b"v2")
            return [p1, p2]
        archive_path.write_bytes(b"archive")
        return [archive_path]

    runner.compress.side_effect = fake_compress
    return runner


def test_default_output_dir(tmp_path: Path) -> None:
    src = tmp_path / "inbox"
    assert default_output_dir(src) == tmp_path / "inbox_compressed"


def test_compress_batch_first_layer_and_progress(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")
    sub = src / "folder"
    sub.mkdir()
    (sub / "nested.txt").write_text("b", encoding="utf-8")

    runner = _make_fake_runner()
    service = CompressService(runner)
    progress_events: list[float] = []

    result = service.compress_batch(
        src,
        out,
        on_progress=lambda p, _: progress_events.append(p),
    )

    assert result.ok
    assert result.total == 2
    assert len(result.compressed) == 2
    assert runner.test.call_count == 2
    assert progress_events[-1] == pytest.approx(1.0)
    assert any(0.0 < p < 1.0 for p in progress_events)


def test_compress_batch_skip_and_overwrite(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    out.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")
    existing = out / "a.txt.7z"
    existing.write_bytes(b"old")

    runner = _make_fake_runner()
    service = CompressService(runner)

    skipped_res = service.compress_batch(src, out, overwrite=False)
    assert skipped_res.ok
    assert len(skipped_res.skipped) == 1
    assert runner.compress.call_count == 0

    overwrite_res = service.compress_batch(src, out, overwrite=True)
    assert overwrite_res.ok
    assert len(overwrite_res.compressed) == 1
    assert runner.compress.call_count == 1


def test_compress_batch_partial_failure_continues(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    (src / "1_bad.txt").write_text("bad", encoding="utf-8")
    (src / "2_good.txt").write_text("good", encoding="utf-8")

    runner = MagicMock()

    def fake_compress(source: Path, archive_path: Path, **kwargs: object) -> list[Path]:
        if "bad" in source.name:
            raise SevenZipError("corrupt")
        archive_path.write_bytes(b"ok")
        return [archive_path]

    runner.compress.side_effect = fake_compress
    service = CompressService(runner)
    result = service.compress_batch(src, out)

    assert not result.ok
    assert len(result.failed) == 1
    assert len(result.compressed) == 1
    assert result.failed[0].error == "corrupt"


def test_compress_batch_delete_source_rules(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    f1 = src / "f1.txt"
    f1.write_text("1", encoding="utf-8")

    runner = _make_fake_runner()
    runner.test.side_effect = SevenZipError("verify failed")
    service = CompressService(runner)

    # Verification fails -> source must NOT be deleted
    res_fail = service.compress_batch(src, out, delete_source=True)
    assert not res_fail.ok
    assert f1.exists()

    # Verification succeeds, defer_delete_source=True -> source must NOT be deleted yet
    runner.test.side_effect = None
    res_defer = service.compress_batch(
        src, out, overwrite=True, delete_source=True, defer_delete_source=True
    )
    assert res_defer.ok
    assert res_defer.compressed[0].verified is True
    assert res_defer.compressed[0].deleted_source is False
    assert f1.exists()

    # Verification succeeds, defer_delete_source=False -> source IS deleted
    res_del = service.compress_batch(
        src, out, overwrite=True, delete_source=True, defer_delete_source=False
    )
    assert res_del.ok
    assert res_del.compressed[0].deleted_source is True
    assert not f1.exists()


def test_compress_batch_cancelled_propagates(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")

    runner = MagicMock()
    runner.compress.side_effect = SevenZipCancelled("cancelled")
    service = CompressService(runner)

    with pytest.raises(SevenZipCancelled):
        service.compress_batch(src, out)
