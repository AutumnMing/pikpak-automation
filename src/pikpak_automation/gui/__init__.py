"""桌面 GUI 客户端模块（pywebview + pystray）."""

from __future__ import annotations

from .app import main, run_gui
from .bridge import DesktopBridge
from .tray import GuiDependencyError, TrayController

__all__ = [
    "DesktopBridge",
    "GuiDependencyError",
    "TrayController",
    "main",
    "run_gui",
]
