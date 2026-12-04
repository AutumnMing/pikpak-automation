"""yt-dlp.exe 子进程适配客户端."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from .models import YtDlpEntry, YtDlpError, YtDlpNotFoundError, YtDlpTimeoutError

logger = logging.getLogger(__name__)

_JSONL_TEMPLATE = (
    '{"platform": %(extractor_key)j, "video_id": %(id)j, '
    '"title": %(title)j, "webpage_url": %(webpage_url)j}'
)


def _clean_str(value: Any, *, default: str = "") -> str:
    """将 JSON 字段规范化为字符串, 过滤 None 与 'NA'."""
    if value is None:
        return default
    text = str(value).strip()
    if not text or text == "NA":
        return default
    return text


def parse_jsonl_lines(lines: Iterable[str]) -> list[YtDlpEntry]:
    """解析 yt-dlp 输出的 JSONL 行, 忽略非 JSON 杂音并按 webpage_url 去重."""
    entries: list[YtDlpEntry] = []
    seen_urls: set[str] = set()

    for raw_line in lines:
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("忽略无法解析的 yt-dlp 输出行: %s", line[:200])
            continue
        if not isinstance(payload, dict):
            continue

        webpage_url = _clean_str(payload.get("webpage_url"))
        if not webpage_url:
            continue
        if webpage_url in seen_urls:
            continue
        seen_urls.add(webpage_url)

        platform = _clean_str(payload.get("platform"), default="unknown").lower()
        video_id = _clean_str(payload.get("video_id"))
        title = _clean_str(payload.get("title"))
        entries.append(
            YtDlpEntry(
                platform=platform,
                video_id=video_id,
                title=title,
                webpage_url=webpage_url,
            )
        )

    return entries


class YtDlpClient:
    """通过 subprocess 调用外部 yt-dlp.exe 提取视频列表."""

    def __init__(
        self,
        executable: str | Path | None = None,
        timeout: float | None = 120.0,
    ) -> None:
        self._executable = str(executable) if executable is not None else None
        self._timeout = timeout

    def resolve_executable(self) -> str:
        """定位 yt-dlp 可执行文件, 找不到时抛出 YtDlpNotFoundError."""
        if self._executable:
            candidate = Path(self._executable).expanduser()
            if candidate.is_file():
                return str(candidate)
            found = shutil.which(self._executable)
            if found:
                return found
            raise YtDlpNotFoundError(f"未找到指定的 yt-dlp 可执行文件: {self._executable}")

        for name in ("yt-dlp", "yt-dlp.exe"):
            found = shutil.which(name)
            if found:
                return found
        raise YtDlpNotFoundError("未找到 yt-dlp 可执行文件，请将其加入 PATH 或配置 ytdlp_path")

    def build_flat_args(
        self,
        url: str,
        *,
        limit: int | None = None,
        extra_args: Sequence[str] = (),
    ) -> list[str]:
        """组装用于列表极速扫描的 yt-dlp 参数."""
        target = url.strip()
        if not target:
            raise ValueError("目标 URL 不能为空")
        if limit is not None and limit < 1:
            raise ValueError(f"limit 必须大于等于 1，当前为 {limit}")

        args = [
            self.resolve_executable(),
            "--ignore-errors",
            "--flat-playlist",
            "--skip-download",
            "--encoding",
            "utf-8",
            "--print",
            _JSONL_TEMPLATE,
        ]
        if limit is not None:
            args.extend(["--playlist-end", str(limit)])
        args.extend(extra_args)
        args.append(target)
        return args

    def fetch_playlist(
        self,
        url: str,
        *,
        limit: int | None = None,
        extra_args: Sequence[str] = (),
    ) -> list[YtDlpEntry]:
        """同步调用 yt-dlp.exe 提取列表条目."""
        args = self.build_flat_args(url, limit=limit, extra_args=extra_args)
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise YtDlpNotFoundError(f"无法启动 yt-dlp: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise YtDlpTimeoutError(f"yt-dlp 执行超时（{self._timeout}s）: {url}") from exc

        return self._handle_process_result(url, proc.returncode, proc.stdout, proc.stderr)

    async def afetch_playlist(
        self,
        url: str,
        *,
        limit: int | None = None,
        extra_args: Sequence[str] = (),
    ) -> list[YtDlpEntry]:
        """异步调用 yt-dlp.exe 提取列表条目（支持超时与任务取消时清理子进程）."""
        args = self.build_flat_args(url, limit=limit, extra_args=extra_args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise YtDlpNotFoundError(f"无法启动 yt-dlp: {exc}") from exc

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=self._timeout,
            )
        except TimeoutError as exc:
            await self._terminate_process(proc)
            raise YtDlpTimeoutError(f"yt-dlp 执行超时（{self._timeout}s）: {url}") from exc
        except asyncio.CancelledError:
            await self._terminate_process(proc)
            raise

        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        returncode = proc.returncode if proc.returncode is not None else -1
        return self._handle_process_result(url, returncode, stdout, stderr)

    @staticmethod
    async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()

    @staticmethod
    def _handle_process_result(
        url: str,
        returncode: int,
        stdout: str,
        stderr: str,
    ) -> list[YtDlpEntry]:
        entries = parse_jsonl_lines(stdout.splitlines())
        if returncode != 0:
            err_msg = stderr.strip() or f"exit code {returncode}"
            if entries:
                logger.warning(
                    "yt-dlp 返回非零退出码 (%s)，但已解析 %d 条结果: %s",
                    returncode,
                    len(entries),
                    err_msg[:300],
                )
            else:
                raise YtDlpError(f"yt-dlp 抓取失败 ({url}): {err_msg[:500]}")
        return entries
