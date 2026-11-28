"""7-Zip 子进程执行器：定位 7z、构建命令、解析 -bsp1 进度、支持取消与校验."""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..pikpak.executor import CommandStream

logger = logging.getLogger(__name__)

_PERCENT_RE = re.compile(r"(?:^|\s)(\d{1,3})\s*%")
_VOLUME_SUFFIX_RE = re.compile(r"\.\d{3,}$")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
_READ_POLL_SECONDS = 0.2
_MIN_PROGRESS_STEP = 0.01
_MIN_EMIT_INTERVAL = 1.0


class SevenZipError(RuntimeError):
    """7-Zip 执行错误."""


class SevenZipNotFoundError(SevenZipError):
    """未找到 7z 可执行文件."""


class SevenZipCancelled(SevenZipError):
    """压缩任务被取消, 子进程已终止."""


@dataclass(frozen=True, slots=True)
class SevenZipProgress:
    """7-Zip 进度更新, progress 范围为 0-1."""

    progress: float
    message: str | None = None


ProgressCallback = Callable[[SevenZipProgress], None]


def resolve_sevenzip_executable(explicit: str | os.PathLike[str] | None = None) -> Path:
    """按 显式配置 -> PATH -> 常见安装目录 顺序定位 7z 可执行文件."""
    if explicit is not None and str(explicit).strip():
        candidate = Path(explicit).expanduser()
        if candidate.is_file():
            return candidate
        resolved = shutil.which(str(explicit))
        if resolved is not None:
            return Path(resolved)
        raise SevenZipNotFoundError(f"指定的 7z 可执行文件不存在: {explicit}")

    for name in ("7z", "7zz"):
        resolved = shutil.which(name)
        if resolved is not None:
            return Path(resolved)

    for candidate in _common_sevenzip_paths():
        if candidate.is_file():
            return candidate

    raise SevenZipNotFoundError("未找到 7z 可执行文件，请安装 7-Zip 或在配置中设置 sevenzip_path")


def _common_sevenzip_paths() -> list[Path]:
    if sys.platform != "win32":
        return [
            Path("/usr/bin/7z"),
            Path("/usr/local/bin/7z"),
            Path("/usr/bin/7zz"),
            Path("/usr/local/bin/7zz"),
        ]
    roots = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
    ]
    candidates: list[Path] = []
    for root in roots:
        if root:
            candidates.append(Path(root) / "7-Zip" / "7z.exe")
    return candidates


def parse_sevenzip_progress(text: str) -> SevenZipProgress | None:
    """从 7z -bsp1 的单行输出中解析进度百分比."""
    cleaned = text.strip()
    if not cleaned:
        return None
    match = _PERCENT_RE.search(cleaned)
    if match is None:
        return None
    percent = int(match.group(1))
    if not 0 <= percent <= 100:
        return None
    return SevenZipProgress(progress=percent / 100.0, message=cleaned)


def find_archive_outputs(archive_path: Path) -> list[Path]:
    """查找压缩输出文件, 兼容单文件(.7z/.zip)与分卷(.7z.001...)."""
    if archive_path.is_file():
        return [archive_path]
    parent = archive_path.parent
    if not parent.is_dir():
        return []
    prefix = f"{archive_path.name}."
    volumes = sorted(
        path
        for path in parent.iterdir()
        if path.is_file()
        and path.name.startswith(prefix)
        and _VOLUME_SUFFIX_RE.search(path.name) is not None
    )
    return volumes


def _redact_args(args: Sequence[str]) -> list[str]:
    """隐藏命令行中的 -p 密码参数, 避免泄漏到日志和异常信息."""
    redacted: list[str] = []
    for arg in args:
        if arg.startswith("-p") and len(arg) > 2:
            redacted.append("-p***")
        else:
            redacted.append(arg)
    return redacted


def _cleanup_partial_archives(archive_path: Path) -> None:
    """清理未完成的压缩包及其分卷/临时文件."""
    parent = archive_path.parent
    if not parent.is_dir():
        return
    targets: list[Path] = []
    if archive_path.is_file():
        targets.append(archive_path)
    prefix = f"{archive_path.name}."
    for path in parent.iterdir():
        if not path.is_file():
            continue
        if path.name.startswith(prefix) and (
            _VOLUME_SUFFIX_RE.search(path.name) is not None or path.name.endswith(".tmp")
        ):
            targets.append(path)
    for target in targets:
        with contextlib.suppress(OSError):
            target.unlink()


class SevenZipRunner:
    """封装 7z 压缩与校验命令."""

    def __init__(self, executable: str | os.PathLike[str] | None = None) -> None:
        self._explicit_executable = executable
        self._executable: Path | None = None

    @property
    def executable(self) -> Path:
        """延迟解析并缓存 7z 可执行文件路径."""
        if self._executable is None:
            self._executable = resolve_sevenzip_executable(self._explicit_executable)
        return self._executable

    def build_compress_args(
        self,
        source: Path,
        archive_path: Path,
        *,
        fmt: str = "7z",
        level: int = 5,
        volume_size: str | None = None,
        password: str | None = None,
    ) -> list[str]:
        """构建 7z a 压缩命令参数."""
        normalized_fmt = fmt.strip().lower()
        if normalized_fmt not in {"7z", "zip"}:
            raise ValueError(f"不支持的压缩格式: {fmt!r}")
        if not 0 <= level <= 9:
            raise ValueError(f"压缩级别必须在 0-9 之间: {level}")

        args = [
            str(self.executable),
            "a",
            f"-t{normalized_fmt}",
            f"-mx={level}",
            "-bsp1",
            "-y",
        ]
        if volume_size:
            args.append(f"-v{volume_size}")
        if password:
            args.append(f"-p{password}")
        args.extend(["--", str(archive_path), str(source)])
        return args

    def build_test_args(
        self,
        archive_path: Path,
        *,
        password: str | None = None,
    ) -> list[str]:
        """构建 7z t 校验命令参数."""
        args = [str(self.executable), "t", "-y"]
        if password:
            args.append(f"-p{password}")
        args.extend(["--", str(archive_path)])
        return args

    def compress(
        self,
        source: Path,
        archive_path: Path,
        *,
        fmt: str = "7z",
        level: int = 5,
        volume_size: str | None = None,
        password: str | None = None,
        on_progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> list[Path]:
        """执行 7z 压缩并返回生成的压缩包路径列表."""
        if cancel_event is not None and cancel_event.is_set():
            raise SevenZipCancelled("压缩已取消")

        archive_path.parent.mkdir(parents=True, exist_ok=True)
        args = self.build_compress_args(
            source,
            archive_path,
            fmt=fmt,
            level=level,
            volume_size=volume_size,
            password=password,
        )
        logger.debug("执行 7z 压缩: %s", _redact_args(args))

        process = self._spawn(args)
        stream = CommandStream(process)
        stdout, stderr, returncode = self._consume(
            stream,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

        if cancel_event is not None and cancel_event.is_set():
            _cleanup_partial_archives(archive_path)
            raise SevenZipCancelled("压缩已取消")

        if returncode != 0:
            _cleanup_partial_archives(archive_path)
            detail = (stderr or stdout).strip()
            raise SevenZipError(f"7z 压缩失败 (exit={returncode}): {detail or '未知错误'}")

        outputs = find_archive_outputs(archive_path)
        if not outputs:
            raise SevenZipError(f"7z 压缩完成但未找到输出文件: {archive_path}")
        return outputs

    def test(
        self,
        archive_path: Path,
        *,
        password: str | None = None,
    ) -> None:
        """执行 7z t 校验压缩包完整性."""
        args = self.build_test_args(archive_path, password=password)
        logger.debug("执行 7z 校验: %s", _redact_args(args))

        completed = subprocess.run(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise SevenZipError(
                f"7z 校验失败 (exit={completed.returncode}): {detail or '未知错误'}"
            )

    def _spawn(self, args: list[str]) -> subprocess.Popen[str]:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if _CREATE_NO_WINDOW:
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        return subprocess.Popen(args, **kwargs)

    def _consume(
        self,
        stream: CommandStream,
        *,
        on_progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> tuple[str, str, int]:
        stdout_lines: list[str] = []
        stderr_lines: list[str] = []
        last_progress = -1.0
        last_emit_at = 0.0

        try:
            while not stream.ended:
                if cancel_event is not None and cancel_event.is_set():
                    stream.close()
                    break
                event = stream.read_event(timeout=_READ_POLL_SECONDS)
                if event is None:
                    continue
                if event.stream == "stdout":
                    stdout_lines.append(event.text)
                else:
                    stderr_lines.append(event.text)

                if on_progress is None:
                    continue
                update = parse_sevenzip_progress(event.text)
                if update is None:
                    continue
                now = time.monotonic()
                if (
                    update.progress - last_progress >= _MIN_PROGRESS_STEP
                    or now - last_emit_at >= _MIN_EMIT_INTERVAL
                ):
                    last_progress = max(last_progress, update.progress)
                    last_emit_at = now
                    on_progress(update)
            returncode = stream.wait()
        finally:
            stream.close()

        return "\n".join(stdout_lines), "\n".join(stderr_lines), returncode
