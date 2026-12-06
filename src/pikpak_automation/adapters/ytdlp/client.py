"""yt-dlp.exe 子进程适配客户端."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
import subprocess
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import (
    YtDlpEntry,
    YtDlpError,
    YtDlpNotFoundError,
    YtDlpTimeoutError,
    YtDlpVideoDetail,
)

logger = logging.getLogger(__name__)

_JSONL_TEMPLATE = (
    '{"platform": %(extractor_key)j, "video_id": %(id)j, '
    '"title": %(title)j, "webpage_url": %(webpage_url)j}'
)
_DETAIL_JSONL_TEMPLATE = (
    '{"platform": %(extractor_key)j, "video_id": %(id)j, "title": %(title)j, '
    '"webpage_url": %(webpage_url)j, "uploader": %(uploader)j, '
    '"upload_date": %(upload_date)j, "timestamp": %(timestamp)j, "duration": %(duration|0)d, '
    '"view_count": %(view_count|0)d, "like_count": %(like_count|0)d, '
    '"comment_count": %(comment_count|0)d, "tags": %(tags)j, '
    '"categories": %(categories)j, "thumbnail": %(thumbnail)j}'
)

_INVALID_ID_CHARS_RE = re.compile(r'[\\/:*?"<>|\s]+')
_STANDARD_NAME_RE = re.compile(r"^\d{8}_\d{6}_([^/\\]+?)(?:\.[^./\\]+)?$")
_TITLE_NORM_RE = re.compile(r"[\W_]+", re.UNICODE)


def _clean_str(value: Any, *, default: str = "") -> str:
    """将 JSON 字段规范化为字符串, 过滤 None 与 'NA'."""
    if value is None:
        return default
    text = str(value).strip()
    if not text or text == "NA":
        return default
    return text


def _clean_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _clean_optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = int(float(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def sanitize_video_id(video_id: str) -> str:
    """将平台视频 ID 清洗为安全的文件名片段."""
    cleaned = _INVALID_ID_CHARS_RE.sub("_", video_id.strip()).strip("_")
    return cleaned or "unknown"


def format_video_stem(
    *,
    video_id: str,
    upload_timestamp: int | None = None,
    upload_date: str | None = None,
) -> str:
    """生成 `<YYYYMMDD>_<HHMMSS>_<video_id>` 标准文件主名（不含扩展名）."""
    ts_part = "00000000_000000"
    if upload_timestamp is not None and upload_timestamp > 0:
        try:
            ts_part = datetime.fromtimestamp(upload_timestamp).strftime("%Y%m%d_%H%M%S")
        except (OSError, OverflowError, ValueError):
            ts_part = "00000000_000000"
    elif upload_date and len(upload_date.strip()) == 8 and upload_date.strip().isdigit():
        ts_part = f"{upload_date.strip()}_000000"
    return f"{ts_part}_{sanitize_video_id(video_id)}"


def extract_standard_video_id(filename: str) -> str | None:
    """从规范命名的文件名中提取 video_id, 不匹配返回 None."""
    match = _STANDARD_NAME_RE.match(filename.strip())
    return match.group(1) if match else None


def normalize_title_for_match(title: str) -> str:
    """将视频标题或旧文件名主干归一化, 用于存量文件精确反查匹配."""
    return _TITLE_NORM_RE.sub("", title.strip().lower())


def _clean_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if item is not None and str(item).strip()]


def _iter_json_dicts(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    for raw_line in lines:
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("忽略无法解析的 yt-dlp 输出行: %s", line[:200])
            continue
        if isinstance(payload, dict):
            yield payload


def parse_jsonl_lines(lines: Iterable[str]) -> list[YtDlpEntry]:
    """解析 yt-dlp 输出的 JSONL 行, 忽略非 JSON 杂音并按 webpage_url 去重."""
    entries: list[YtDlpEntry] = []
    seen_urls: set[str] = set()

    for payload in _iter_json_dicts(lines):
        webpage_url = _clean_str(payload.get("webpage_url"))
        if not webpage_url or webpage_url in seen_urls:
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


def parse_detail_lines(lines: Iterable[str]) -> list[YtDlpVideoDetail]:
    """解析 yt-dlp 单视频详情输出的 JSONL 行."""
    details: list[YtDlpVideoDetail] = []
    for payload in _iter_json_dicts(lines):
        webpage_url = _clean_str(payload.get("webpage_url"))
        video_id = _clean_str(payload.get("video_id"))
        if not webpage_url or not video_id:
            continue
        platform = _clean_str(payload.get("platform"), default="unknown").lower()
        upload_date = _clean_str(payload.get("upload_date")) or None
        upload_timestamp = _clean_optional_int(payload.get("timestamp"))
        thumbnail = _clean_str(payload.get("thumbnail")) or None
        details.append(
            YtDlpVideoDetail(
                platform=platform,
                video_id=video_id,
                title=_clean_str(payload.get("title")),
                webpage_url=webpage_url,
                uploader=_clean_str(payload.get("uploader")),
                upload_date=upload_date,
                upload_timestamp=upload_timestamp,
                duration=_clean_int(payload.get("duration")),
                view_count=_clean_int(payload.get("view_count")),
                like_count=_clean_int(payload.get("like_count")),
                comment_count=_clean_int(payload.get("comment_count")),
                tags=_clean_str_list(payload.get("tags")),
                categories=_clean_str_list(payload.get("categories")),
                thumbnail=thumbnail,
            )
        )
    return details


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

    def build_detail_args(
        self,
        url: str,
        *,
        extra_args: Sequence[str] = (),
    ) -> list[str]:
        """组装用于单视频完整元数据抓取的 yt-dlp 参数."""
        target = url.strip()
        if not target:
            raise ValueError("目标 URL 不能为空")
        args = [
            self.resolve_executable(),
            "--ignore-errors",
            "--skip-download",
            "--encoding",
            "utf-8",
            "--print",
            _DETAIL_JSONL_TEMPLATE,
        ]
        args.extend(extra_args)
        args.append(target)
        return args

    async def _arun_subprocess(
        self,
        args: Sequence[str],
        *,
        label: str,
    ) -> tuple[int, str, str]:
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
            raise YtDlpTimeoutError(f"yt-dlp 执行超时（{self._timeout}s）: {label}") from exc
        except asyncio.CancelledError:
            await self._terminate_process(proc)
            raise

        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        returncode = proc.returncode if proc.returncode is not None else -1
        return returncode, stdout, stderr

    async def afetch_playlist(
        self,
        url: str,
        *,
        limit: int | None = None,
        extra_args: Sequence[str] = (),
    ) -> list[YtDlpEntry]:
        """异步调用 yt-dlp.exe 提取列表条目（支持超时与任务取消时清理子进程）."""
        args = self.build_flat_args(url, limit=limit, extra_args=extra_args)
        returncode, stdout, stderr = await self._arun_subprocess(args, label=url)
        return self._handle_process_result(url, returncode, stdout, stderr)

    async def afetch_video_detail(
        self,
        url: str,
        *,
        extra_args: Sequence[str] = (),
    ) -> YtDlpVideoDetail | None:
        """异步抓取单视频完整元数据与热度指标."""
        args = self.build_detail_args(url, extra_args=extra_args)
        returncode, stdout, stderr = await self._arun_subprocess(args, label=url)
        details = parse_detail_lines(stdout.splitlines())
        if returncode != 0 and not details:
            err_msg = stderr.strip() or f"exit code {returncode}"
            raise YtDlpError(f"yt-dlp 详情抓取失败 ({url}): {err_msg[:500]}")
        return details[0] if details else None

    async def aupdate_self(self) -> str:
        """异步执行 yt-dlp -U 进行自我热更新."""
        args = [self.resolve_executable(), "-U"]
        returncode, stdout, stderr = await self._arun_subprocess(args, label="yt-dlp -U")
        output = (stdout or stderr).strip()
        if returncode != 0:
            raise YtDlpError(f"yt-dlp 更新失败: {output[:500] or f'exit code {returncode}'}")
        return output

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
