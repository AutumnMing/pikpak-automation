"""本地批量压缩服务."""

from __future__ import annotations

import logging
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from ..adapters.sevenzip.runner import (
    SevenZipCancelled,
    SevenZipError,
    SevenZipProgress,
    SevenZipRunner,
    find_archive_outputs,
)

logger = logging.getLogger(__name__)

BatchProgressCallback = Callable[[float, str | None], None]


def default_output_dir(source_dir: Path) -> Path:
    """默认输出目录: <source_dir>_compressed."""
    resolved = source_dir.resolve()
    return resolved.parent / f"{resolved.name}_compressed"


def delete_local_path(path: Path) -> None:
    """安全删除本地文件或目录."""
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


class CompressItemResult(BaseModel):
    """单个压缩项的执行结果."""

    source: str
    archives: list[str] = Field(default_factory=list)
    status: Literal["compressed", "skipped", "failed"]
    verified: bool = False
    deleted_source: bool = False
    error: str | None = None


class CompressResult(BaseModel):
    """批量压缩汇总结果."""

    source_dir: str
    output_dir: str
    format: str
    compressed: list[CompressItemResult] = Field(default_factory=list)
    skipped: list[CompressItemResult] = Field(default_factory=list)
    failed: list[CompressItemResult] = Field(default_factory=list)
    total: int = 0

    @property
    def ok(self) -> bool:
        """无失败项时为 True."""
        return len(self.failed) == 0


class CompressService:
    """扫描源目录第一层子项, 调用 7z 批量压缩、校验并按需清理源文件."""

    def __init__(self, runner: SevenZipRunner) -> None:
        self._runner = runner

    def compress_batch(
        self,
        source_dir: str | os.PathLike[str],
        output_dir: str | os.PathLike[str] | None = None,
        *,
        fmt: str = "7z",
        level: int = 5,
        volume_size: str | None = None,
        password: str | None = None,
        overwrite: bool = False,
        delete_source: bool = False,
        defer_delete_source: bool = False,
        verify: bool = True,
        on_progress: BatchProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> CompressResult:
        """批量压缩源目录第一层的每个文件/子目录."""
        src_root = Path(source_dir)
        if not src_root.is_dir():
            raise ValueError(f"源目录不存在或不是目录: {src_root}")

        out_root = Path(output_dir) if output_dir is not None else default_output_dir(src_root)
        if out_root.resolve() == src_root.resolve():
            raise ValueError("输出目录不能与源目录相同")
        out_root.mkdir(parents=True, exist_ok=True)

        normalized_fmt = fmt.strip().lower()
        items = sorted(src_root.iterdir(), key=lambda p: p.name)
        total = len(items)

        result = CompressResult(
            source_dir=str(src_root),
            output_dir=str(out_root),
            format=normalized_fmt,
            total=total,
        )
        if total == 0:
            if on_progress is not None:
                on_progress(1.0, "源目录为空，无需压缩")
            return result

        for index, item in enumerate(items):
            if cancel_event is not None and cancel_event.is_set():
                raise SevenZipCancelled("压缩已取消")

            archive_path = out_root / f"{item.name}.{normalized_fmt}"
            existing = find_archive_outputs(archive_path)
            if existing and not overwrite:
                logger.info("压缩包已存在, 跳过: %s", archive_path)
                result.skipped.append(
                    CompressItemResult(
                        source=str(item),
                        archives=[str(p) for p in existing],
                        status="skipped",
                    )
                )
                if on_progress is not None:
                    on_progress((index + 1) / total, f"跳过 {item.name} ({index + 1}/{total})")
                continue

            if existing and overwrite:
                for old_path in existing:
                    old_path.unlink(missing_ok=True)

            def _item_progress(
                update: SevenZipProgress,
                *,
                _idx: int = index,
                _name: str = item.name,
            ) -> None:
                if on_progress is None:
                    return
                overall = (_idx + update.progress) / total
                on_progress(overall, f"压缩 {_name} ({_idx + 1}/{total}) {update.progress:.0%}")

            try:
                outputs = self._runner.compress(
                    item,
                    archive_path,
                    fmt=normalized_fmt,
                    level=level,
                    volume_size=volume_size,
                    password=password,
                    on_progress=_item_progress,
                    cancel_event=cancel_event,
                )
                verified = False
                if verify:
                    self._runner.test(outputs[0], password=password)
                    verified = True

                deleted = False
                if delete_source and not defer_delete_source and (not verify or verified):
                    delete_local_path(item)
                    deleted = True

                result.compressed.append(
                    CompressItemResult(
                        source=str(item),
                        archives=[str(p) for p in outputs],
                        status="compressed",
                        verified=verified,
                        deleted_source=deleted,
                    )
                )
                if on_progress is not None:
                    on_progress((index + 1) / total, f"完成 {item.name} ({index + 1}/{total})")
            except SevenZipCancelled:
                raise
            except (SevenZipError, OSError) as exc:
                logger.warning("压缩项失败 %s: %s", item, exc)
                result.failed.append(
                    CompressItemResult(
                        source=str(item),
                        status="failed",
                        error=str(exc),
                    )
                )
                if on_progress is not None:
                    on_progress((index + 1) / total, f"失败 {item.name} ({index + 1}/{total})")

        return result
