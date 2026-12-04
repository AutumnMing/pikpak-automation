"""pywebview JS ↔ Python 原生桌面桥接."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from loguru import logger


def _normalize_paths(result: Any) -> list[str]:
    """将 pywebview 文件对话框返回值规范化为路径字符串列表."""
    if result is None:
        return []
    if isinstance(result, str):
        cleaned = result.strip()
        return [cleaned] if cleaned else []
    if isinstance(result, Sequence):
        return [str(item) for item in result if isinstance(item, str) and item.strip()]
    return []


class DesktopBridge:
    """暴露给前端页面的桌面原生能力桥接对象 (`window.pywebview.api`)."""

    def __init__(
        self,
        window: Any | None = None,
        *,
        webview_module: Any | None = None,
    ) -> None:
        self._window = window
        self._webview = webview_module

    def attach_window(self, window: Any) -> None:
        """绑定关联的 pywebview 窗口实例."""
        self._window = window

    def _resolve_webview(self) -> Any:
        if self._webview is not None:
            return self._webview
        import webview

        return webview

    def pick_files(self, multiple: bool = True) -> list[str]:
        """弹出系统原生文件选择对话框."""
        if self._window is None:
            return []
        webview = self._resolve_webview()
        dialog_enum = getattr(webview, "FileDialog", None)
        dialog_type = dialog_enum.OPEN if dialog_enum is not None else webview.OPEN_DIALOG
        result = self._window.create_file_dialog(dialog_type, allow_multiple=multiple)
        return _normalize_paths(result)

    def pick_folder(self) -> str | None:
        """弹出系统原生目录选择对话框."""
        if self._window is None:
            return None
        webview = self._resolve_webview()
        dialog_enum = getattr(webview, "FileDialog", None)
        dialog_type = dialog_enum.FOLDER if dialog_enum is not None else webview.FOLDER_DIALOG
        result = self._window.create_file_dialog(dialog_type)
        paths = _normalize_paths(result)
        return paths[0] if paths else None

    def open_local_path(self, path: str) -> None:
        """在系统文件管理器中打开已存在的本地文件或目录."""
        cleaned = path.strip()
        if not cleaned:
            return
        target = Path(cleaned)
        if not target.exists():
            logger.warning("忽略打开不存在的本地路径: {}", target)
            return

        if sys.platform == "win32":
            startfile = getattr(os, "startfile", None)
            if startfile is not None:
                startfile(str(target))
            return
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
            return
        subprocess.Popen(["xdg-open", str(target)])
