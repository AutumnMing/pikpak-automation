"""PikPak 上传下载服务."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from pydantic import BaseModel, Field

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandExecutorError, CommandStream, StreamEvent
from ..adapters.pikpak.models import PikPakFile, UploadResult
from ..adapters.pikpak.progress import ProgressUpdate, parse_progress_line
from .file_service import FileService, parse_size_bytes

logger = logging.getLogger(__name__)

ProgressListener = Callable[[ProgressUpdate], None]

# 进度条刷新很频繁, 只有变化达到这个比例才写库
_MIN_PROGRESS_STEP = 0.01
# 百分比不变时, 至少间隔这么久才再次上报
_MIN_EMIT_INTERVAL = 1.0
# 运行中的任务最多上报到 99%, 100% 留给任务完成
_MAX_RUNNING_PROGRESS = 0.99


class TransferCancelled(RuntimeError):
    """传输被用户取消, 子进程已终止."""


class SyncResult(BaseModel):
    """增量目录同步结果."""

    uploaded: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    failed: list[dict[str, str]] = Field(default_factory=list)
    dry_run: bool = False


class TransferService:
    """封装上传, 下载与链接获取."""

    def __init__(self, client: PikPakClient) -> None:
        self._client = client

    def upload(
        self,
        path: str | os.PathLike[str],
        *,
        parent_id: str = "",
        name: str | None = None,
        wait: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
        timeout: float | None = None,
    ) -> UploadResult:
        """上传本地文件或目录."""
        logger.info("开始上传: %s", path)
        result = self._client.upload(
            path,
            parent_id=parent_id,
            name=name,
            wait=wait,
            parallel=parallel,
            part_size=part_size,
            timeout=timeout,
        )
        logger.info("上传完成: %s", result.name or path)
        return result

    def upload_with_progress(
        self,
        path: str | os.PathLike[str],
        *,
        parent_id: str = "",
        name: str | None = None,
        wait: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
        on_progress: ProgressListener | None = None,
        cancel_event: threading.Event | None = None,
    ) -> UploadResult:
        """流式上传, 实时解析进度条.

        on_progress 在工作线程中被调用; cancel_event 置位后终止子进程。
        """
        logger.info("开始上传(流式): %s", path)
        stream = self._client.upload_stream(
            path,
            parent_id=parent_id,
            name=name,
            wait=wait,
            parallel=parallel,
            part_size=part_size,
        )
        stdout, stderr, returncode = self._consume(
            stream,
            on_progress=on_progress,
            cancel_event=cancel_event,
            cancel_message="上传已取消",
        )
        if cancel_event is not None and cancel_event.is_set():
            raise TransferCancelled("上传已取消")
        if returncode != 0:
            raise self._client.error_from_output(stdout, stderr, returncode)
        result = self._client.parse_upload_result(stdout)
        logger.info("上传完成: %s", result.name or path)
        return result

    def download(
        self,
        file_ids: str | Sequence[str],
        *,
        output: str | os.PathLike[str] | None = None,
        parallel: int = 8,
        timeout: float | None = None,
    ) -> list[Path]:
        """下载文件到本地."""
        logger.info("开始下载: %s", file_ids)
        paths = self._client.download(
            file_ids,
            output=output,
            parallel=parallel,
            timeout=timeout,
        )
        logger.info("下载完成: %s", paths)
        return paths

    def download_with_progress(
        self,
        file_ids: str | Sequence[str],
        *,
        output: str | os.PathLike[str] | None = None,
        parallel: int = 8,
        on_progress: ProgressListener | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[Path]:
        """流式下载, 实时解析进度条."""
        ids = [file_ids] if isinstance(file_ids, str) else list(file_ids)
        logger.info("开始下载(流式): %s", ids)
        stream = self._client.download_stream(ids, output=output, parallel=parallel)
        stdout, stderr, returncode = self._consume(
            stream,
            on_progress=on_progress,
            cancel_event=cancel_event,
            cancel_message="下载已取消",
        )
        if cancel_event is not None and cancel_event.is_set():
            raise TransferCancelled("下载已取消")
        if returncode != 0:
            raise self._client.error_from_output(stdout, stderr, returncode)

        if output is not None:
            paths = [Path(output)]
        else:
            base = self._client.executor.cwd or Path.cwd()
            paths = [base / self._client.get_file(file_id).name for file_id in ids]
        logger.info("下载完成: %s", paths)
        return paths

    def download_urls(
        self,
        file_ids: str | Sequence[str],
        *,
        timeout: float | None = None,
    ) -> list[str]:
        """获取下载直链, 不下载文件."""
        return self._client.download_urls(file_ids, timeout=timeout)

    def play_url(self, file_id: str) -> str:
        """获取流媒体播放地址."""
        return self._client.play_url(file_id)

    def sync(
        self,
        local_dir: str | os.PathLike[str],
        remote_target: str = "",
        *,
        dry_run: bool = False,
        parallel: int = 3,
        part_size: str | None = None,
    ) -> SyncResult:
        """增量同步本地目录到云端（对比文件名与大小, 跳过已存在文件）."""
        root = Path(local_dir)
        if not root.is_dir():
            raise ValueError(f"本地目录不存在: {root}")

        file_service = FileService(self._client)
        base_remote_id: str | None = ""
        if remote_target.startswith("/"):
            if dry_run:
                try:
                    base_remote_id = file_service.resolve_path(remote_target, kind="folder")
                except ValueError:
                    base_remote_id = None
            else:
                base_remote_id = file_service.ensure_folder_path(remote_target)
        elif remote_target:
            base_remote_id = remote_target

        folder_id_by_rel: dict[Path, str | None] = {Path("."): base_remote_id}
        listing_cache: dict[str, dict[str, PikPakFile]] = {}

        def list_folder(fid: str) -> dict[str, PikPakFile]:
            if fid not in listing_cache:
                listing_cache[fid] = {item.name: item for item in file_service.iter_files(fid)}
            return listing_cache[fid]

        def resolve_remote_folder(rel_dir: Path) -> str | None:
            if rel_dir in folder_id_by_rel:
                return folder_id_by_rel[rel_dir]
            parent_id = resolve_remote_folder(rel_dir.parent)
            if parent_id is None:
                folder_id_by_rel[rel_dir] = None
                return None
            existing = list_folder(parent_id).get(rel_dir.name)
            if existing is not None and existing.kind == "folder":
                folder_id_by_rel[rel_dir] = existing.id
                return existing.id
            if dry_run:
                folder_id_by_rel[rel_dir] = None
                return None
            sub_path = "/" + rel_dir.as_posix()
            # 在已解析的 parent_id 下创建单级目录
            created = file_service.create_folder(rel_dir.name, parent_id=parent_id)
            created_id = created.get("id") if isinstance(created.get("id"), str) else None
            if not created_id:
                listing_cache.pop(parent_id, None)
                refreshed = list_folder(parent_id).get(rel_dir.name)
                created_id = refreshed.id if refreshed is not None else None
            if not created_id:
                raise ValueError(f"创建远端目录失败: {sub_path}")
            listing_cache[created_id] = {}
            folder_id_by_rel[rel_dir] = created_id
            return created_id

        result = SyncResult(dry_run=dry_run)
        local_files = sorted(
            (p for p in root.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(root).as_posix(),
        )
        for local_file in local_files:
            rel = local_file.relative_to(root)
            rel_posix = rel.as_posix()
            try:
                remote_folder_id = resolve_remote_folder(rel.parent)
                if remote_folder_id is not None:
                    remote_item = list_folder(remote_folder_id).get(local_file.name)
                    if (
                        remote_item is not None
                        and remote_item.kind != "folder"
                        and _is_same_file(remote_item, local_file.stat().st_size)
                    ):
                        result.skipped.append(rel_posix)
                        continue
                if not dry_run:
                    assert remote_folder_id is not None
                    self.upload(
                        local_file,
                        parent_id=remote_folder_id,
                        parallel=parallel,
                        part_size=part_size,
                    )
                result.uploaded.append(rel_posix)
            except CommandExecutorError as exc:
                result.failed.append({"path": rel_posix, "error": str(exc)})
        return result

    @staticmethod
    def _consume(
        stream: CommandStream,
        *,
        on_progress: ProgressListener | None,
        cancel_event: threading.Event | None,
        cancel_message: str,
    ) -> tuple[str, str, int]:
        """消费命令流, 返回 (stdout, stderr, 退出码)."""
        stdout: list[str] = []
        stderr: list[str] = []
        last_progress = -1.0
        last_emit = 0.0
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TransferCancelled(cancel_message)
                event = stream.read_event(timeout=0.5)
                if event is None:
                    if stream.ended:
                        break
                    continue
                _collect(event, stdout, stderr)
                if on_progress is None:
                    continue
                update = parse_progress_line(event.text)
                if update is None:
                    continue
                progress = min(update.progress, _MAX_RUNNING_PROGRESS)
                now = time.monotonic()
                if (
                    progress - last_progress < _MIN_PROGRESS_STEP
                    and now - last_emit < _MIN_EMIT_INTERVAL
                ):
                    continue
                last_progress = progress
                last_emit = now
                on_progress(ProgressUpdate(progress=progress, message=update.message))
            return "\n".join(stdout), "\n".join(stderr), stream.wait()
        finally:
            stream.close()


def _collect(event: StreamEvent, stdout: list[str], stderr: list[str]) -> None:
    """按来源收集输出行."""
    (stdout if event.stream == "stdout" else stderr).append(event.text)


def _is_same_file(remote_item: PikPakFile, local_size: int) -> bool:
    raw = (remote_item.size or "").strip()
    if not raw or raw == "-":
        return False
    if raw.isdigit():
        return int(raw) == local_size
    parsed = parse_size_bytes(raw)
    tolerance = max(1024, int(local_size * 0.01))
    return abs(parsed - local_size) <= tolerance
