"""桌面 GUI 主入口：内嵌 FastAPI + Worker 与 pywebview 窗口生命周期管理."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from loguru import logger

from ..core.config import Settings, get_settings
from ..core.logging import configure_logging
from ..web.server import serve_web_stack
from .bridge import DesktopBridge
from .tray import GuiDependencyError, TrayController

if TYPE_CHECKING:
    import uvicorn


def find_free_port(host: str = "127.0.0.1") -> int:
    """绑定 ephemeral 端口并返回可用空闲端口号."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def wait_for_health(
    base_url: str,
    *,
    timeout: float = 15.0,
    interval: float = 0.05,
    error_check: Callable[[], BaseException | None] | None = None,
) -> None:
    """轮询 `/health` 直到本地服务就绪或超时."""
    health_url = f"{base_url.rstrip('/')}/health"
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if error_check is not None:
            err = error_check()
            if err is not None:
                raise RuntimeError(f"本地服务启动失败: {err}") from err
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except (OSError, urllib.error.URLError) as exc:
            last_error = exc
        time.sleep(interval)
    raise TimeoutError(f"等待本地服务就绪超时: {health_url} ({last_error})")


def _import_webview() -> Any:
    try:
        import webview
    except ImportError as exc:
        raise GuiDependencyError(
            "缺少桌面 GUI 依赖，请执行: pip install 'pikpak-automation[gui]'"
        ) from exc
    return webview


class EmbeddedServerRunner:
    """在后台守护线程中运行 FastAPI + 内嵌 Worker/Cron."""

    def __init__(
        self,
        settings: Settings,
        *,
        port: int,
        workers: int,
        run_worker: bool = True,
        host: str = "127.0.0.1",
    ) -> None:
        self._settings = settings
        self._port = port
        self._workers = workers
        self._run_worker = run_worker
        self._host = host
        self._server: uvicorn.Server | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._stop_requested = False

    @property
    def error(self) -> BaseException | None:
        """后台服务线程捕获的异常（如有）."""
        return self._error

    def start(self) -> None:
        """启动后台服务线程."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run_thread,
            name="pikpak-web-server",
            daemon=True,
        )
        self._thread.start()

    def _on_server_created(self, server: uvicorn.Server) -> None:
        self._server = server

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(
                serve_web_stack(
                    self._settings,
                    port=self._port,
                    workers=self._workers,
                    run_worker=self._run_worker,
                    host=self._host,
                    on_server_created=self._on_server_created,
                )
            )
        except asyncio.CancelledError as exc:
            if not self._stop_requested:
                self._error = exc
                logger.exception("桌面内嵌 Web 服务异常取消")
        except BaseException as exc:  # noqa: BLE001
            self._error = exc
            logger.exception("桌面内嵌 Web 服务异常退出")
        finally:
            loop.close()

    def _cancel_loop_tasks(self) -> None:
        if self._loop is not None and self._loop.is_running():
            for task in asyncio.all_tasks(self._loop):
                self._loop.call_soon_threadsafe(task.cancel)

    def stop(self, timeout: float = 5.0) -> None:
        """通知 Uvicorn 与 Worker 优雅退出并等待线程结束."""
        self._stop_requested = True
        if self._server is not None:
            self._server.should_exit = True
        else:
            self._cancel_loop_tasks()

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                self._cancel_loop_tasks()
                self._thread.join(timeout=1.0)


def run_gui(
    settings: Settings | None = None,
    *,
    workers: int | None = None,
    run_worker: bool = True,
    debug: bool = False,
) -> None:
    """启动桌面 GUI 窗口、内嵌 Web 服务与系统托盘."""
    webview = _import_webview()
    resolved = settings or get_settings()
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    runner = EmbeddedServerRunner(
        resolved,
        port=port,
        workers=workers if workers is not None else resolved.worker_concurrency,
        run_worker=run_worker,
    )
    runner.start()
    try:
        wait_for_health(base_url, error_check=lambda: runner.error)
    except BaseException:
        runner.stop()
        raise

    bridge = DesktopBridge(webview_module=webview)
    window = webview.create_window(
        "PikPak 桌面工作台",
        url=base_url,
        js_api=bridge,
        width=1200,
        height=780,
        min_size=(960, 640),
    )
    bridge.attach_window(window)

    tray = TrayController(
        window=window,
        worker_enabled=run_worker,
        on_exit=runner.stop,
    )
    with contextlib.suppress(AttributeError):
        window.events.closing += tray.on_window_closing

    tray.start()
    try:
        webview.start(debug=debug)
    finally:
        tray.stop()
        runner.stop()


def main() -> None:
    """`pikpak-gui` GUI 脚本入口."""
    settings = get_settings()
    configure_logging(settings)
    run_gui(settings)
