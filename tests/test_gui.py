"""桌面 GUI 模块、桥接、托盘与 `pk gui` CLI 单元测试."""

from __future__ import annotations

import builtins
import http.server
import re
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pikpak_automation.api import create_app
from pikpak_automation.cli.main import app as cli_app
from pikpak_automation.core.config import Settings
from pikpak_automation.gui.app import (
    EmbeddedServerRunner,
    find_free_port,
    run_gui,
    wait_for_health,
)
from pikpak_automation.gui.bridge import DesktopBridge
from pikpak_automation.gui.tray import (
    GuiDependencyError,
    TrayController,
    create_tray_icon_image,
)
from pikpak_automation.web.dependencies import get_auth_service, get_file_service


def _fake_webview_module() -> SimpleNamespace:
    return SimpleNamespace(
        OPEN_DIALOG=10,
        FOLDER_DIALOG=20,
        FileDialog=SimpleNamespace(OPEN=10, FOLDER=20),
    )


def _fake_pystray_module() -> SimpleNamespace:
    class FakeMenu:
        SEPARATOR = "---"

        def __init__(self, *items: Any) -> None:
            self.items = items

    class FakeMenuItem:
        def __init__(
            self,
            text: str,
            action: Any = None,
            *,
            default: bool = False,
            enabled: bool = True,
        ) -> None:
            self.text = text
            self.action = action
            self.default = default
            self.enabled = enabled

    class FakeIcon:
        def __init__(self, name: str, icon: Any, title: str, menu: Any = None) -> None:
            self.name = name
            self.icon = icon
            self.title = title
            self.menu = menu
            self.started = False
            self.stopped = False

        def run_detached(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

    return SimpleNamespace(Menu=FakeMenu, MenuItem=FakeMenuItem, Icon=FakeIcon)


# ---- DesktopBridge ----


def test_bridge_without_window_returns_empty() -> None:
    bridge = DesktopBridge(webview_module=_fake_webview_module())
    assert bridge.pick_files() == []
    assert bridge.pick_folder() is None


def test_bridge_pick_files_and_folder() -> None:
    window = MagicMock()
    window.create_file_dialog.side_effect = [
        ("C:/a.mkv", "C:/b.mkv"),
        ["C:/folder"],
        None,
    ]
    wv = _fake_webview_module()
    bridge = DesktopBridge(window, webview_module=wv)

    files = bridge.pick_files(multiple=True)
    assert files == ["C:/a.mkv", "C:/b.mkv"]
    window.create_file_dialog.assert_any_call(wv.FileDialog.OPEN, allow_multiple=True)

    folder = bridge.pick_folder()
    assert folder == "C:/folder"
    window.create_file_dialog.assert_any_call(wv.FileDialog.FOLDER)

    assert bridge.pick_folder() is None


def test_bridge_pick_files_str_whitespace_and_legacy_constants() -> None:
    window = MagicMock()
    window.create_file_dialog.side_effect = [
        "C:/single.mkv",
        "   ",
        ("  ", "C:/valid.mkv"),
        "C:/legacy_dir",
    ]
    legacy_wv = SimpleNamespace(OPEN_DIALOG=99, FOLDER_DIALOG=88)
    bridge = DesktopBridge(window, webview_module=legacy_wv)

    assert bridge.pick_files(multiple=False) == ["C:/single.mkv"]
    window.create_file_dialog.assert_any_call(99, allow_multiple=False)
    assert bridge.pick_files(multiple=False) == []
    assert bridge.pick_files(multiple=True) == ["C:/valid.mkv"]
    assert bridge.pick_folder() == "C:/legacy_dir"
    window.create_file_dialog.assert_any_call(88)


def test_bridge_open_local_path_handles_missing_and_existing(tmp_path: Path) -> None:
    bridge = DesktopBridge()
    bridge.open_local_path("")
    bridge.open_local_path(str(tmp_path / "does_not_exist"))

    target = tmp_path / "sample.txt"
    target.write_text("hello", encoding="utf-8")

    if sys.platform == "win32":
        with patch("pikpak_automation.gui.bridge.os.startfile", create=True) as mock_start:
            bridge.open_local_path(str(target))
            mock_start.assert_called_once_with(str(target))
    else:
        with patch("pikpak_automation.gui.bridge.subprocess.Popen") as mock_popen:
            bridge.open_local_path(str(target))
            mock_popen.assert_called_once()


# ---- TrayController ----


def test_tray_controller_closing_hides_until_exit() -> None:
    window = MagicMock()
    on_exit = MagicMock()
    pystray_mod = _fake_pystray_module()

    tray = TrayController(
        window=window,
        worker_enabled=True,
        on_exit=on_exit,
        pystray_module=pystray_mod,
        icon_factory=lambda: object(),
    )
    assert tray.worker_status_label == "Worker 状态: 运行中"

    tray.start()
    assert tray._icon is not None
    assert tray._icon.started is True

    # 普通关闭只隐藏窗口，阻止销毁
    assert tray.on_window_closing() is False
    window.hide.assert_called_once()

    # 显示主窗口
    tray.show_window()
    window.restore.assert_called_once()
    window.show.assert_called_once()

    # 从托盘触发退出
    tray.request_exit()
    assert tray.is_exiting is True
    on_exit.assert_called_once()
    window.destroy.assert_called_once()
    assert tray.on_window_closing() is True


def test_tray_controller_menu_and_worker_disabled() -> None:
    pystray_mod = _fake_pystray_module()
    tray = TrayController(
        worker_enabled=False,
        pystray_module=pystray_mod,
        icon_factory=lambda: object(),
    )
    menu = tray.build_menu()
    labels = [getattr(item, "text", item) for item in menu.items]
    assert labels == ["显示主窗口", "Worker 状态: 已禁用", "---", "退出应用"]


def test_tray_missing_dependency_error() -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pystray":
            raise ImportError("no pystray")
        return real_import(name, *args, **kwargs)

    tray = TrayController(icon_factory=lambda: object())
    with (
        patch("builtins.__import__", side_effect=fake_import),
        pytest.raises(GuiDependencyError, match="pikpak-automation\\[gui\\]"),
    ):
        tray.build_menu()


def test_create_tray_icon_image_with_pillow() -> None:
    pytest.importorskip("PIL")
    img = create_tray_icon_image(size=64)
    assert img.mode == "RGBA"
    assert img.size == (64, 64)
    pixels = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
    assert any(px[3] > 0 for px in pixels)


def test_tray_edge_cases() -> None:

    # window=None / on_exit=None / stop before start
    tray_none = TrayController(pystray_module=_fake_pystray_module(), icon_factory=lambda: object())
    tray_none.show_window()
    assert tray_none.on_window_closing() is False
    tray_none.stop()
    tray_none.request_exit()
    assert tray_none.is_exiting is True
    assert tray_none.on_window_closing() is True

    # Fallback thread path when icon lacks run_detached, plus start idempotency
    ran = threading.Event()

    class ThreadOnlyIcon:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.stopped = False

        def run(self) -> None:
            ran.set()

        def stop(self) -> None:
            self.stopped = True

    pystray_thread_mod = _fake_pystray_module()
    pystray_thread_mod.Icon = ThreadOnlyIcon
    tray_thread = TrayController(pystray_module=pystray_thread_mod, icon_factory=lambda: object())
    tray_thread.start()
    first_icon = tray_thread._icon
    tray_thread.start()
    assert tray_thread._icon is first_icon
    assert ran.wait(timeout=2.0)
    tray_thread.stop()
    assert first_icon is not None and first_icon.stopped is True


# ---- gui.app helpers & lifecycle ----


def test_find_free_port() -> None:
    port = find_free_port()
    assert isinstance(port, int)
    assert port > 0


def test_wait_for_health_success_and_timeout() -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        wait_for_health(f"http://127.0.0.1:{port}", timeout=2.0)
    finally:
        server.shutdown()
        server.server_close()

    unused_port = find_free_port()
    with pytest.raises(TimeoutError):
        wait_for_health(f"http://127.0.0.1:{unused_port}", timeout=0.15, interval=0.03)

    with pytest.raises(RuntimeError, match="本地服务启动失败: boom"):
        wait_for_health(
            f"http://127.0.0.1:{unused_port}",
            timeout=5.0,
            error_check=lambda: RuntimeError("boom"),
        )


def test_embedded_server_runner_start_and_stop(tmp_path: Path) -> None:
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'gui.db'}")
    called = threading.Event()

    async def fake_serve(*args: Any, **kwargs: Any) -> None:
        called.set()

    with patch("pikpak_automation.gui.app.serve_web_stack", side_effect=fake_serve):
        runner = EmbeddedServerRunner(settings, port=18080, workers=1, run_worker=False)
        runner.start()
        assert called.wait(timeout=2.0)
        runner.stop(timeout=2.0)
        assert runner.error is None


def test_embedded_server_runner_startup_error_and_forced_stop(tmp_path: Path) -> None:
    import asyncio

    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'gui_err.db'}")

    async def failing_serve(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("bind failed")

    with patch("pikpak_automation.gui.app.serve_web_stack", side_effect=failing_serve):
        err_runner = EmbeddedServerRunner(settings, port=18081, workers=1, run_worker=False)
        err_runner.start()
        err_runner.stop(timeout=2.0)
        assert isinstance(err_runner.error, RuntimeError)
        assert "bind failed" in str(err_runner.error)

    started = threading.Event()

    async def hanging_serve(*args: Any, **kwargs: Any) -> None:
        started.set()
        await asyncio.sleep(60.0)

    with patch("pikpak_automation.gui.app.serve_web_stack", side_effect=hanging_serve):
        hang_runner = EmbeddedServerRunner(settings, port=18082, workers=1, run_worker=False)
        hang_runner.start()
        assert started.wait(timeout=2.0)
        hang_runner.stop(timeout=0.1)
        assert hang_runner.error is None


def test_embedded_server_runner_live_http_and_clean_stop(tmp_path: Path) -> None:
    import httpx2

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'live_gui.db'}",
        data_dir=tmp_path / "data",
        profiles_dir=tmp_path / "profiles",
        api_key="test-key",
    )
    port = find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    runner = EmbeddedServerRunner(settings, port=port, workers=1, run_worker=False)
    runner.start()
    try:
        wait_for_health(base_url, timeout=10.0, error_check=lambda: runner.error)
        with httpx2.Client(base_url=base_url, timeout=5.0) as client:
            resp = client.get("/health")
            assert resp.status_code == 200
            assert resp.json()["status"] == "ok"
    finally:
        runner.stop(timeout=5.0)
    assert runner.error is None


def test_run_gui_lifecycle_with_mocked_webview(tmp_path: Path) -> None:
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'gui_run.db'}")
    fake_window = MagicMock()
    fake_window.events = SimpleNamespace(closing=MagicMock())
    fake_window.events.closing.__iadd__ = MagicMock(return_value=fake_window.events.closing)

    fake_webview = _fake_webview_module()
    fake_webview.create_window = MagicMock(return_value=fake_window)
    fake_webview.start = MagicMock()

    with (
        patch("pikpak_automation.gui.app._import_webview", return_value=fake_webview),
        patch("pikpak_automation.gui.app.find_free_port", return_value=19999),
        patch("pikpak_automation.gui.app.wait_for_health") as mock_wait,
        patch("pikpak_automation.gui.app.EmbeddedServerRunner") as mock_runner_cls,
        patch("pikpak_automation.gui.app.TrayController") as mock_tray_cls,
    ):
        runner_inst = mock_runner_cls.return_value
        tray_inst = mock_tray_cls.return_value
        run_gui(settings, workers=2, run_worker=False, debug=True)

        runner_inst.start.assert_called_once()
        mock_wait.assert_called_once()
        assert mock_wait.call_args.args == ("http://127.0.0.1:19999",)
        fake_webview.create_window.assert_called_once()
        tray_inst.start.assert_called_once()
        fake_webview.start.assert_called_once_with(debug=True)
        tray_inst.stop.assert_called_once()
        runner_inst.stop.assert_called_once()


# ---- CLI `pk gui` ----


def test_cli_gui_help() -> None:
    runner = CliRunner()
    result = runner.invoke(cli_app, ["gui", "--help"])
    assert result.exit_code == 0
    plain = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", result.output)
    assert "--no-worker" in plain
    assert "--workers" in plain
    assert "--profile" in plain


def test_cli_gui_invokes_run_gui() -> None:
    runner = CliRunner()
    with patch("pikpak_automation.gui.app.run_gui") as mock_run_gui:
        result = runner.invoke(
            cli_app,
            ["gui", "--no-worker", "--workers", "3", "--profile", "work", "--debug"],
        )
        assert result.exit_code == 0
        mock_run_gui.assert_called_once()
        args, kwargs = mock_run_gui.call_args
        assert args[0].default_profile == "work"
        assert kwargs["workers"] == 3
        assert kwargs["run_worker"] is False
        assert kwargs["debug"] is True


def test_cli_gui_missing_deps_exits_nonzero() -> None:
    runner = CliRunner()
    with patch(
        "pikpak_automation.gui.app.run_gui",
        side_effect=GuiDependencyError("缺少桌面 GUI 依赖"),
    ):
        result = runner.invoke(cli_app, ["gui"])
        assert result.exit_code == 1
        assert "缺少桌面 GUI 依赖" in result.output


# ---- Web template desktop picker integration ----


def test_web_templates_include_hidden_desktop_pickers(tmp_path: Path) -> None:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'web_gui.db'}",
        data_dir=tmp_path / "data",
        api_key="test-key",
    )
    app = create_app(settings, enable_web=True)
    mock_fs = MagicMock()
    mock_fs.list_files.return_value = SimpleNamespace(files=[])
    mock_auth = MagicMock()
    mock_auth.get_status.return_value = SimpleNamespace(logged_in=True)
    app.dependency_overrides[get_file_service] = lambda: mock_fs
    app.dependency_overrides[get_auth_service] = lambda: mock_auth

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "desktop-only-picker" in resp.text
        assert "选择文件" in resp.text
        assert "选择下载目录" in resp.text
        assert "window.pywebview" in resp.text
