"""compress 任务处理器与派生 upload 流水线测试."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.models import UploadResult
from pikpak_automation.adapters.pikpak.progress import ProgressUpdate
from pikpak_automation.adapters.sevenzip.runner import SevenZipCancelled, SevenZipError
from pikpak_automation.core.config import Settings
from pikpak_automation.services.compress_service import CompressService
from pikpak_automation.services.transfer_service import TransferService
from pikpak_automation.storage.database import Database
from pikpak_automation.storage.repository import JobRepository
from pikpak_automation.tasks import JobKind, JobStatus, TaskManager, build_builtin_handlers


def _make_fake_sevenzip_runner(*, fail_on: str | None = None) -> MagicMock:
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
        if fail_on and fail_on in source.name:
            raise SevenZipError("compress error")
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


async def test_compress_job_derives_upload_and_deletes_source_after_upload(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    f1 = src / "single.txt"
    f1.write_text("one", encoding="utf-8")
    d1 = src / "split_dir"
    d1.mkdir()
    (d1 / "a.bin").write_bytes(b"data")

    sz_runner = _make_fake_sevenzip_runner()
    compress_service = CompressService(sz_runner)

    transfer_service = MagicMock(spec=TransferService)

    def fake_upload(path: Path, **kwargs: object) -> UploadResult:
        on_progress = kwargs.get("on_progress")
        if callable(on_progress):
            on_progress(ProgressUpdate(progress=0.5))
        return UploadResult(file_id=f"fid_{path.name}", name=path.name)

    transfer_service.upload_with_progress.side_effect = fake_upload

    db = Database(f"sqlite+aiosqlite:///{(tmp_path / 'tasks.db').as_posix()}")
    await db.init()
    try:
        repo = JobRepository(db.session_factory)
        handlers = build_builtin_handlers(
            Settings(compress_password="secret-pw"),
            service_factory=lambda: cast(TransferService, transfer_service),
            compress_service_factory=lambda: compress_service,
        )
        manager = TaskManager(repo, handlers, worker_count=1, retry_base_delay=0.0)

        compress_job = await manager.submit(
            JobKind.COMPRESS.value,
            {
                "source_dir": str(src),
                "output_dir": str(out),
                "volume_size": "10m",
                "delete_source": True,
                "upload": {"parent_id": "folder_1", "profile": "work"},
            },
        )

        # First run_once processes compress_job -> derives 2 upload jobs -> processes them too
        processed = await manager.run_once()
        assert processed == 3

        finished_compress = await manager.get(compress_job.id)
        assert finished_compress is not None
        assert finished_compress.status == JobStatus.SUCCEEDED
        assert finished_compress.progress == 1.0
        assert finished_compress.result is not None
        assert len(finished_compress.result["upload_job_ids"]) == 2

        # Password must NOT be in DB payload or result
        assert "secret-pw" not in str(finished_compress.payload)
        assert "secret-pw" not in str(finished_compress.result)

        # Both source items deleted only after upload succeeded
        assert not f1.exists()
        assert not d1.exists()
        # Archives in output_dir remain
        assert (out / "single.txt.7z.001").exists()
        assert (out / "split_dir.7z.002").exists()
    finally:
        await db.dispose()


async def test_compress_job_partial_failure_retries_and_skips_completed(tmp_path: Path) -> None:
    src = tmp_path / "in"
    out = tmp_path / "out"
    src.mkdir()
    (src / "1_bad.txt").write_text("bad", encoding="utf-8")
    (src / "2_good.txt").write_text("good", encoding="utf-8")

    fail_flag = {"fail": True}
    sz_runner = MagicMock()

    def fake_compress(source: Path, archive_path: Path, **kwargs: object) -> list[Path]:
        if fail_flag["fail"] and "bad" in source.name:
            raise SevenZipError("temporary error")
        archive_path.write_bytes(b"ok")
        return [archive_path]

    sz_runner.compress.side_effect = fake_compress
    compress_service = CompressService(sz_runner)

    db = Database(f"sqlite+aiosqlite:///{(tmp_path / 'tasks.db').as_posix()}")
    await db.init()
    try:
        repo = JobRepository(db.session_factory)
        handlers = build_builtin_handlers(
            Settings(),
            compress_service_factory=lambda: compress_service,
        )
        manager = TaskManager(repo, handlers, worker_count=1, retry_base_delay=0.0)
        job = await manager.submit(
            JobKind.COMPRESS.value,
            {"source_dir": str(src), "output_dir": str(out)},
            max_attempts=2,
        )

        # First attempt fails on 1_bad.txt -> re-queued as pending
        claimed = await repo.claim_next()
        assert claimed is not None
        await manager._execute(claimed, apply_backoff=False)
        after_first = await manager.get(job.id)
        assert after_first is not None
        assert after_first.status == JobStatus.PENDING
        assert after_first.error is not None and "1_bad.txt" in after_first.error

        # Second attempt: 1_bad.txt succeeds, 2_good.txt is skipped
        fail_flag["fail"] = False
        await manager.run_once()
        after_second = await manager.get(job.id)
        assert after_second is not None
        assert after_second.status == JobStatus.SUCCEEDED
        assert after_second.result is not None
        assert len(after_second.result["compressed"]) == 1
        assert len(after_second.result["skipped"]) == 1
    finally:
        await db.dispose()


async def test_compress_handler_cancelled(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    (src / "a.txt").write_text("a", encoding="utf-8")

    sz_runner = MagicMock()
    sz_runner.compress.side_effect = SevenZipCancelled("cancelled")
    compress_service = CompressService(sz_runner)

    handlers = build_builtin_handlers(
        Settings(),
        compress_service_factory=lambda: compress_service,
    )

    progress_calls: list[tuple[float, str | None]] = []

    class _FakeCtx:
        job_id = "j1"

        async def report_progress(self, progress: float, message: str | None = None) -> None:
            progress_calls.append((progress, message))

        async def cancelled(self) -> bool:
            return False

        async def submit_job(
            self, kind: str, payload: dict[str, object], *, max_attempts: int = 3
        ) -> object:
            raise AssertionError("should not submit")

    from pikpak_automation.tasks.models import JobContext

    result = await handlers["compress"](
        {"source_dir": str(src)},
        cast(JobContext, _FakeCtx()),
    )
    assert result == {"cancelled": True}
