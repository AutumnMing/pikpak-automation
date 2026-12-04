"""系统托盘图标与窗口关闭拦截控制器."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class GuiDependencyError(RuntimeError):
    """缺少桌面 GUI 可选依赖时抛出的错误."""


def _import_pystray() -> Any:
    try:
        import pystray
    except ImportError as exc:
        raise GuiDependencyError(
            "缺少桌面 GUI 依赖，请执行: pip install 'pikpak-automation[gui]'"
        ) from exc
    return pystray


def _import_pil() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise GuiDependencyError(
            "缺少桌面 GUI 依赖，请执行: pip install 'pikpak-automation[gui]'"
        ) from exc
    return Image, ImageDraw


def create_tray_icon_image(size: int = 64) -> Any:
    """以编程方式生成简洁的默认托盘图标."""
    image_cls, draw_cls = _import_pil()
    image = image_cls.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = draw_cls.Draw(image)
    margin = max(2, size // 16)
    radius = max(6, size // 5)
    draw.rounded_rectangle(
        (margin, margin, size - margin, size - margin),
        radius=radius,
        fill=(15, 98, 254, 255),
    )
    # 绘制简洁的白色云/箭形几何标识，避免依赖系统字体
    cx = size // 2
    cy = size // 2
    w = size // 4
    draw.polygon(
        [
            (cx, cy - w),
            (cx + w, cy),
            (cx + w // 2, cy),
            (cx + w // 2, cy + w),
            (cx - w // 2, cy + w),
            (cx - w // 2, cy),
            (cx - w, cy),
        ],
        fill=(255, 255, 255, 255),
    )
    return image


class TrayController:
    """管理系统托盘菜单、窗口最小化到托盘与退出流程."""

    def __init__(
        self,
        *,
        window: Any | None = None,
        worker_enabled: bool = True,
        on_exit: Callable[[], None] | None = None,
        pystray_module: Any | None = None,
        icon_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._window = window
        self._worker_enabled = worker_enabled
        self._on_exit = on_exit
        self._pystray = pystray_module
        self._icon_factory = icon_factory or create_tray_icon_image
        self._exiting = False
        self._icon: Any | None = None
        self._thread: threading.Thread | None = None

    @property
    def worker_status_label(self) -> str:
        """返回托盘菜单中展示的 Worker 状态文本."""
        return "Worker 状态: 运行中" if self._worker_enabled else "Worker 状态: 已禁用"

    @property
    def is_exiting(self) -> bool:
        """是否已触发退出应用."""
        return self._exiting

    def attach_window(self, window: Any) -> None:
        """绑定关联的 pywebview 窗口实例."""
        self._window = window

    def show_window(self, *_: Any) -> None:
        """显示并恢复主窗口."""
        if self._window is None:
            return
        restore = getattr(self._window, "restore", None)
        if callable(restore):
            restore()
        self._window.show()

    def on_window_closing(self, *_: Any) -> bool:
        """拦截窗口关闭事件：默认隐藏到托盘，仅退出时允许销毁."""
        if self._exiting:
            return True
        if self._window is not None:
            self._window.hide()
        return False

    def request_exit(self, *_: Any) -> None:
        """从托盘触发完整退出."""
        self._exiting = True
        self.stop()
        if self._on_exit is not None:
            self._on_exit()
        if self._window is not None:
            destroy = getattr(self._window, "destroy", None)
            if callable(destroy):
                destroy()

    def build_menu(self) -> Any:
        """构建系统托盘右键菜单."""
        pystray = self._pystray if self._pystray is not None else _import_pystray()
        return pystray.Menu(
            pystray.MenuItem("显示主窗口", self.show_window, default=True),
            pystray.MenuItem(self.worker_status_label, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出应用", self.request_exit),
        )

    def start(self) -> None:
        """启动系统托盘图标."""
        if self._icon is not None:
            return
        pystray = self._pystray if self._pystray is not None else _import_pystray()
        image = self._icon_factory()
        icon = pystray.Icon(
            "pikpak-automation",
            image,
            "PikPak 桌面工作台",
            menu=self.build_menu(),
        )
        self._icon = icon
        run_detached = getattr(icon, "run_detached", None)
        if callable(run_detached):
            run_detached()
            return
        self._thread = threading.Thread(
            target=icon.run,
            name="pikpak-tray",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """停止并移除系统托盘图标."""
        if self._icon is not None:
            self._icon.stop()
            self._icon = None
