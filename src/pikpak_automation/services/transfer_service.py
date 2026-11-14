"""PikPak 上传下载服务."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from ..adapters.pikpak.client import PikPakClient
from ..adapters.pikpak.executor import CommandStream, StreamEvent
from ..adapters.pikpak.models import UploadResult
from ..adapters.pikpak.progress import ProgressUpdate, parse_progress_line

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
