"""pk CLI 单元测试。"""

import json
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner, Result

from pikpak_automation.adapters.pikpak.client import (
    PikPakAuthenticationError,
    PikPakClient,
    PikPakError,
)
from pikpak_automation.adapters.pikpak.executor import StreamEvent
from pikpak_automation.adapters.pikpak.models import (
    AccountInfo,
    FilePage,
    PikPakFile,
    PikPakTask,
    RestoreResult,
    ShareFile,
    ShareHistoryPage,
    ShareHistoryRecord,
    ShareInfo,
    SharePage,
    TaskPage,
    UploadResult,
)
from pikpak_automation.cli.main import app
from pikpak_automation.services.auth import (
    AuthStatus,
    LoginSessionView,
    LoginState,
)

runner = CliRunner()


def _pending(interval: int = 1) -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.PENDING,
        verification_uri="https://example.com/activate",
        user_code="ABCD-EFGH",
        interval=interval,
        expires_at=datetime(2026, 1, 1, 12, 5, tzinfo=UTC),
    )


def _authorized() -> LoginSessionView:
    return LoginSessionView(state=LoginState.AUTHORIZED, last_status="success")


def _failed() -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.FAILED,
        error_code="AUTHORIZATION_DENIED",
        error_message="授权被拒绝",
    )


def _expired() -> LoginSessionView:
    return LoginSessionView(
        state=LoginState.EXPIRED,
        error_code="DEVICE_CODE_EXPIRED",
        error_message="设备码已过期",
    )


def _status(name: str = "tester") -> AuthStatus:
    return AuthStatus(
        logged_in=True,
        account=AccountInfo(logged_in=True, name=name),
        session=_authorized(),
    )


def _output(result: Result) -> str:
    return result.output + getattr(result, "stderr", "")


class FakeAuthService:
    def __init__(
        self,
        start_view: LoginSessionView,
        poll_views: Sequence[LoginSessionView] = (),
        status: AuthStatus | None = None,
        start_error: Exception | None = None,
    ) -> None:
        self.start_view = start_view
        self.poll_views = list(poll_views)
        self.status = status or AuthStatus(logged_in=False)
        self.start_error = start_error
        self.start_kwargs: dict[str, Any] | None = None
        self.poll_calls = 0
        self.cancel_calls = 0

    def start_login(
        self,
        *,
        label: str | None = None,
        scopes: Sequence[str] | None = None,
        force: bool = False,
    ) -> LoginSessionView:
        self.start_kwargs = {"label": label, "scopes": scopes, "force": force}
        if self.start_error is not None:
            raise self.start_error
        return self.start_view

    def poll_login(self) -> LoginSessionView:
        self.poll_calls += 1
        if not self.poll_views:
            raise AssertionError("FakeAuthService 没有剩余的轮询响应")
        return self.poll_views.pop(0)

    def get_status(self) -> AuthStatus:
        return self.status

    def cancel_login(self) -> None:
        self.cancel_calls += 1


class FakeStream:
    def __init__(self, events: Sequence[StreamEvent] = ()) -> None:
        self.events = list(events)
        self.returncode = 0
        self.closed = False

    def __iter__(self) -> Any:
        return iter(self.events)

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode

    def close(self) -> None:
        self.closed = True


class CliTests(unittest.TestCase):
    def invoke_auth(self, args: Sequence[str], fake: FakeAuthService) -> Result:
        with (
            patch("pikpak_automation.cli.common.build_auth_service", return_value=fake),
            patch("pikpak_automation.cli.common.sleep"),
        ):
            return runner.invoke(app, list(args))

    def invoke_client(self, args: Sequence[str], client: Any) -> Result:
        with patch("pikpak_automation.cli.common.build_client", return_value=client):
            return runner.invoke(app, list(args))

    def test_help_lists_commands(self):
        result = runner.invoke(app, ["--help"])

        self.assertEqual(result.exit_code, 0)
        for command in (
            "login",
            "status",
            "file",
            "task",
            "share",
            "catalog",
            "compress",
            "job",
            "server",
            "profile",
        ):
            self.assertIn(command, result.output)

        file_help = runner.invoke(app, ["file", "--help"]).output
        for command in (
            "ls",
            "find",
            "tree",
            "du",
            "sync",
            "upload",
            "download",
            "mkdir",
            "mv",
            "cp",
            "rm",
            "trash",
        ):
            self.assertIn(command, file_help)
        server_help = runner.invoke(app, ["server", "--help"]).output
        for command in ("worker", "api", "serve"):
            self.assertIn(command, server_help)
        self.assertIn("cron", runner.invoke(app, ["job", "--help"]).output)

    def test_login_success(self):
        fake = FakeAuthService(
            _pending(interval=2),
            [_pending(interval=2), _authorized()],
            _status(),
        )

        result = self.invoke_auth(
            [
                "login",
                "--label",
                "test",
                "--scope",
                "files:read",
                "--scope",
                "cloud_download",
            ],
            fake,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("https://example.com/activate", output)
        self.assertIn("ABCD-EFGH", output)
        self.assertIn("登录成功", output)
        self.assertIn("tester", output)
        self.assertEqual(
            fake.start_kwargs,
            {
                "label": "test",
                "scopes": ["files:read", "cloud_download"],
                "force": False,
            },
        )
        self.assertEqual(fake.poll_calls, 2)

    def test_login_already_authorized(self):
        fake = FakeAuthService(_authorized(), [], _status())

        result = self.invoke_auth(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已登录", output)
        self.assertIn("tester", output)
        self.assertEqual(fake.poll_calls, 0)

    def test_login_expired_returns_failure(self):
        fake = FakeAuthService(_pending(), [_expired()], AuthStatus(logged_in=False))

        result = self.invoke_auth(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("设备码已过期", output)
        self.assertEqual(fake.poll_calls, 1)

    def test_login_denied_returns_failure(self):
        fake = FakeAuthService(_pending(), [_failed()], AuthStatus(logged_in=False))

        result = self.invoke_auth(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("授权被拒绝", output)
        self.assertIn("AUTHORIZATION_DENIED", output)

    def test_login_ctrl_c_cancels(self):
        fake = FakeAuthService(_pending(), [_pending()], AuthStatus(logged_in=False))
        with (
            patch("pikpak_automation.cli.common.build_auth_service", return_value=fake),
            patch("pikpak_automation.cli.common.sleep", side_effect=KeyboardInterrupt),
        ):
            result = runner.invoke(app, ["login"])
        output = _output(result)

        self.assertEqual(result.exit_code, 130, output)
        self.assertEqual(fake.cancel_calls, 1)
        self.assertIn("已取消登录", output)

    def test_login_force_flag(self):
        fake = FakeAuthService(_pending(), [_authorized()], _status())

        result = self.invoke_auth(["login", "--force"], fake)

        self.assertEqual(result.exit_code, 0)
        assert fake.start_kwargs is not None
        self.assertTrue(fake.start_kwargs["force"])

    def test_login_error_is_reported(self):
        fake = FakeAuthService(
            _pending(),
            start_error=PikPakError("network down", code="NETWORK_ERROR"),
        )

        result = self.invoke_auth(["login"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("登录失败", output)
        self.assertIn("network down", output)

    def test_status_logged_in(self):
        fake = FakeAuthService(_authorized(), [], _status())

        result = self.invoke_auth(["status"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已登录", output)
        self.assertIn("tester", output)

    def test_status_logged_out_exits_nonzero(self):
        fake = FakeAuthService(_pending(), [], AuthStatus(logged_in=False))

        result = self.invoke_auth(["status"], fake)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("未登录", output)

    def test_status_json(self):
        fake = FakeAuthService(_authorized(), [], _status())

        result = self.invoke_auth(["status", "--json"], fake)

        self.assertEqual(result.exit_code, 0)
        payload = json.loads(result.output)
        self.assertTrue(payload["logged_in"])
        self.assertEqual(payload["account"]["name"], "tester")

    def test_ls_human(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[PikPakFile(id="f1", name="movie.mp4", kind="file", size="1 MB")],
            next_page_token="next",
        )

        result = self.invoke_client(["ls", "folder1", "-l", "50", "--type", "file"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("movie.mp4", output)
        self.assertIn("下一页令牌", output)
        client.list_files.assert_called_once_with("folder1", limit=50, token=None, kind="file")

    def test_ls_json(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[PikPakFile(id="f1", name="movie.mp4", kind="file")]
        )

        result = self.invoke_client(["ls", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        payload = json.loads(result.output)
        self.assertEqual(payload["files"][0]["name"], "movie.mp4")

    def test_ls_auth_error_suggests_login(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = PikPakAuthenticationError(
            "未登录",
            code="UNAUTHENTICATED",
            hint="Run 'pikpak auth login'",
        )

        result = self.invoke_client(["ls"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("错误", output)
        self.assertIn("pk login", output)

    def test_upload_human(self):
        client = MagicMock(spec=PikPakClient)
        client.upload.return_value = UploadResult(
            file_id="f1",
            name="movie.mp4",
            instant_upload=True,
        )

        result = self.invoke_client(["upload", "movie.mp4", "-p", "p1", "-w"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("上传完成", output)
        self.assertIn("秒传", output)
        client.upload.assert_called_once_with(
            Path("movie.mp4"),
            parent_id="p1",
            name=None,
            wait=True,
            parallel=3,
            part_size=None,
            timeout=None,
        )

    def test_upload_json(self):
        client = MagicMock(spec=PikPakClient)
        client.upload.return_value = UploadResult(file_id="f1", name="movie.mp4")

        result = self.invoke_client(["upload", "movie.mp4", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        payload = json.loads(result.output)
        self.assertEqual(payload["file_id"], "f1")

    def test_download_human(self):
        client = MagicMock(spec=PikPakClient)
        client.download.return_value = [Path("downloads/movie.mp4")]

        result = self.invoke_client(["download", "f1"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已保存", output)
        client.download.assert_called_once_with(["f1"], output=None, parallel=8, timeout=None)

    def test_download_json(self):
        client = MagicMock(spec=PikPakClient)
        client.download.return_value = [Path("a.mp4"), Path("b.mp4")]

        result = self.invoke_client(["download", "f1", "f2", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(json.loads(result.output), ["a.mp4", "b.mp4"])

    def test_mkdir(self):
        client = MagicMock(spec=PikPakClient)
        client.create_folder.return_value = {"id": "new"}

        result = self.invoke_client(["mkdir", "Movies", "-p", "p1"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已创建文件夹", output)
        client.create_folder.assert_called_once_with("Movies", parent_id="p1")

    def test_mkdir_json(self):
        client = MagicMock(spec=PikPakClient)
        client.create_folder.return_value = {"id": "new"}

        result = self.invoke_client(["mkdir", "Movies", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(json.loads(result.output), {"id": "new"})

    def test_mv_splits_sources_and_target(self):
        client = MagicMock(spec=PikPakClient)
        client.move.return_value = {"status": "ok"}

        result = self.invoke_client(["mv", "a", "b", "p2"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已移动 2 项", output)
        client.move.assert_called_once_with(["a", "b"], "p2")

    def test_mv_to_root_with_empty_target(self):
        client = MagicMock(spec=PikPakClient)
        client.move.return_value = {"status": "ok"}

        result = self.invoke_client(["mv", "a", ""], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("根目录", output)
        client.move.assert_called_once_with(["a"], "")

    def test_cp(self):
        client = MagicMock(spec=PikPakClient)
        client.copy.return_value = {"status": "ok"}

        result = self.invoke_client(["cp", "a", "p2"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已复制 1 项", output)
        client.copy.assert_called_once_with(["a"], "p2")

    def test_rm(self):
        client = MagicMock(spec=PikPakClient)
        client.delete.return_value = {"status": "ok"}

        result = self.invoke_client(["rm", "a", "b"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("回收站", output)
        client.delete.assert_called_once_with(["a", "b"])

    def test_mv_requires_target(self):
        client = MagicMock(spec=PikPakClient)

        result = self.invoke_client(["mv", "a"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("至少需要一个源 ID", output)
        client.move.assert_not_called()

    def test_task_add(self):
        client = MagicMock(spec=PikPakClient)
        client.add_cloud_task.return_value = {"task_id": "t1", "file_name": "movie.mp4"}

        result = self.invoke_client(["task", "add", "magnet:?xt=abc", "-p", "p1"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已添加任务", output)
        self.assertIn("t1", output)
        self.assertIn("movie.mp4", output)
        client.add_cloud_task.assert_called_once_with("magnet:?xt=abc", parent_id="p1")

    def test_task_add_json(self):
        client = MagicMock(spec=PikPakClient)
        client.add_cloud_task.return_value = {"task_id": "t1", "file_name": "movie.mp4"}

        result = self.invoke_client(["task", "add", "magnet:?xt=abc", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(
            json.loads(result.output),
            {"task_id": "t1", "file_name": "movie.mp4"},
        )

    def test_task_add_rejects_json_with_watch(self):
        client = MagicMock(spec=PikPakClient)

        result = self.invoke_client(
            ["task", "add", "magnet:?xt=abc", "--json", "-w"],
            client,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 1, output)
        self.assertIn("不能同时使用", output)
        client.add_cloud_task.assert_not_called()

    def test_task_add_watch_streams_progress(self):
        client = MagicMock(spec=PikPakClient)
        client.add_cloud_task.return_value = {"task_id": "t1", "file_name": "movie.mp4"}
        stream = FakeStream([StreamEvent("stdout", "progress 100%")])
        client.watch_task.return_value = stream

        result = self.invoke_client(["task", "add", "magnet:?xt=abc", "-w"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已添加任务", output)
        self.assertIn("progress 100%", output)
        self.assertTrue(stream.closed)
        client.watch_task.assert_called_once_with("t1")

    def test_task_ls(self):
        client = MagicMock(spec=PikPakClient)
        client.list_tasks.return_value = TaskPage(
            tasks=[PikPakTask(id="t1", name="Task", status="Running", progress=10)],
            next_page_token="next",
        )

        result = self.invoke_client(["task", "ls", "-s", "running", "-l", "5"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("Running", output)
        self.assertIn("t1", output)
        self.assertIn("下一页令牌", output)
        client.list_tasks.assert_called_once_with(
            status="running",
            limit=5,
            token=None,
            task_type="offline",
        )

    def test_task_ls_json(self):
        client = MagicMock(spec=PikPakClient)
        client.list_tasks.return_value = TaskPage(
            tasks=[PikPakTask(id="t1", name="Task", status="Running")]
        )

        result = self.invoke_client(["task", "ls", "--json"], client)

        self.assertEqual(result.exit_code, 0)
        payload = json.loads(result.output)
        self.assertEqual(payload["tasks"][0]["id"], "t1")

    def test_task_get(self):
        client = MagicMock(spec=PikPakClient)
        client.get_task.return_value = PikPakTask(
            id="t1",
            name="Task",
            status="Running",
            progress=50,
            file_id="f1",
            file_name="movie.mp4",
        )

        result = self.invoke_client(["task", "get", "t1"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("状态：Running", output)
        self.assertIn("文件 ID：f1", output)
        client.get_task.assert_called_once_with("t1")

    def test_task_rm(self):
        client = MagicMock(spec=PikPakClient)
        client.delete_tasks.return_value = {"status": "ok"}

        result = self.invoke_client(["task", "rm", "t1", "t2", "--delete-files"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已删除任务", output)
        client.delete_tasks.assert_called_once_with(["t1", "t2"], delete_files=True)

    def test_task_watch_streams_events(self):
        client = MagicMock(spec=PikPakClient)
        stream = FakeStream(
            [
                StreamEvent("stdout", "progress 10%"),
                StreamEvent("stdout", "progress 100%"),
            ]
        )
        client.watch_task.return_value = stream

        result = self.invoke_client(["task", "watch", "t1"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("progress 10%", output)
        self.assertIn("progress 100%", output)
        self.assertTrue(stream.closed)
        client.watch_task.assert_called_once_with("t1")

    def test_share_create(self):
        client = MagicMock(spec=PikPakClient)
        client.create_share.return_value = ShareInfo(
            share_id="s1",
            share_url="https://example.com/s1",
            pass_code="1234",
            share_text="https://example.com/s1 1234",
        )

        result = self.invoke_client(
            [
                "share",
                "create",
                "f1",
                "f2",
                "-t",
                "Movie",
                "-e",
                "7",
                "-P",
                "-r",
                "10",
            ],
            client,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("s1", output)
        self.assertIn("https://example.com/s1", output)
        self.assertIn("1234", output)
        self.assertIn("分享文本", output)
        client.create_share.assert_called_once_with(
            ["f1", "f2"],
            title="Movie",
            expiration=7,
            password=None,
            random_password=True,
            restore_limit=10,
        )

    def test_share_create_json(self):
        client = MagicMock(spec=PikPakClient)
        client.create_share.return_value = ShareInfo(share_id="s1", pass_code="1234")

        result = self.invoke_client(
            ["share", "create", "f1", "--json"],
            client,
        )

        self.assertEqual(result.exit_code, 0)
        payload = json.loads(result.output)
        self.assertEqual(payload["share_id"], "s1")
        self.assertEqual(payload["pass_code"], "1234")

    def test_share_ls(self):
        client = MagicMock(spec=PikPakClient)
        client.list_shares.return_value = SharePage(
            shares=[ShareInfo(share_id="s1", title="T", status="OK", views=3)],
            next_page_token="next",
        )

        result = self.invoke_client(["share", "ls", "-l", "5"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("s1", output)
        self.assertIn("T", output)
        self.assertIn("下一页令牌", output)
        client.list_shares.assert_called_once_with(limit=5, token=None)

    def test_share_get(self):
        client = MagicMock(spec=PikPakClient)
        client.get_share.return_value = ShareInfo(
            title="T",
            status="OK",
            views=2,
            file_list=[ShareFile(id="f1", name="movie.mp4", kind="file", size="1 MB")],
        )

        result = self.invoke_client(
            ["share", "get", "s1", "-p", "pw", "--parent", "p1"],
            client,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("movie.mp4", output)
        self.assertIn("文件列表", output)
        client.get_share.assert_called_once_with(
            "s1",
            password="pw",
            parent_id="p1",
            limit=100,
            token=None,
        )

    def test_share_restore(self):
        client = MagicMock(spec=PikPakClient)
        client.restore_share.return_value = RestoreResult(
            restore_status="accepted",
            file_id="f1",
            restore_task_id="rt1",
        )

        result = self.invoke_client(
            [
                "share",
                "restore",
                "s1",
                "-p",
                "pw",
                "--parent",
                "p1",
                "-f",
                "f1,f2",
            ],
            client,
        )
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("accepted", output)
        self.assertIn("rt1", output)
        client.restore_share.assert_called_once_with(
            "s1",
            password="pw",
            parent_id="p1",
            file_ids="f1,f2",
        )

    def test_share_rm(self):
        client = MagicMock(spec=PikPakClient)
        client.delete_shares.return_value = {"status": "ok"}

        result = self.invoke_client(["share", "rm", "s1", "s2"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("已删除分享", output)
        client.delete_shares.assert_called_once_with(["s1", "s2"])

    def test_share_history(self):
        client = MagicMock(spec=PikPakClient)
        client.share_history.return_value = ShareHistoryPage(
            records=[
                ShareHistoryRecord(
                    id="r1",
                    share_id="s1",
                    title="T",
                    created="2026-01-01",
                )
            ],
            next_page_token="next",
        )

        result = self.invoke_client(["share", "history", "-l", "5"], client)
        output = _output(result)

        self.assertEqual(result.exit_code, 0, output)
        self.assertIn("s1", output)
        self.assertIn("T", output)
        self.assertIn("下一页令牌", output)
        client.share_history.assert_called_once_with(limit=5, token=None)

    def test_ls_resolves_cloud_path_and_find_and_trash(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="10MB")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="10MB")]),
        ]
        client.list_trash.return_value = FilePage(
            files=[PikPakFile(id="t1", name="old.mp4", kind="file", delete_time="2026-12-01")]
        )
        client.restore_trash.return_value = RestoreResult(status="accepted", ids=["t1"])

        ls_res = self.invoke_client(["ls", "/Movies", "--json"], client)
        self.assertEqual(ls_res.exit_code, 0, ls_res.output)
        self.assertEqual(json.loads(ls_res.output)["files"][0]["id"], "f1")

        find_res = self.invoke_client(["find", "*.mp4", "--json"], client)
        self.assertEqual(find_res.exit_code, 0, find_res.output)
        self.assertEqual(json.loads(find_res.output)[0]["path"], "/a.mp4")

        trash_ls = self.invoke_client(["trash", "ls", "--json"], client)
        self.assertEqual(trash_ls.exit_code, 0, trash_ls.output)
        self.assertEqual(json.loads(trash_ls.output)["files"][0]["id"], "t1")

        trash_restore = self.invoke_client(["trash", "restore", "t1", "--json"], client)
        self.assertEqual(trash_restore.exit_code, 0, trash_restore.output)
        self.assertEqual(json.loads(trash_restore.output)["ids"], ["t1"])

    def test_mkdir_parents_creates_nested_path(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(files=[]),
            FilePage(files=[PikPakFile(id="d1", name="A", kind="folder")]),
        ]
        client.create_folder.return_value = {"status": "ok"}

        res = self.invoke_client(["mkdir", "/A", "--parents", "--json"], client)
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(json.loads(res.output), {"id": "d1", "path": "/A"})

    def test_tree_du_and_ls_short_id_only(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="100")]
        )

        short_res = self.invoke_client(["ls", "--short"], client)
        self.assertEqual(short_res.exit_code, 0, short_res.output)
        self.assertNotIn("f1", short_res.output)
        self.assertIn("a.mp4", short_res.output)

        id_res = self.invoke_client(["ls", "--id-only"], client)
        self.assertEqual(id_res.exit_code, 0, id_res.output)
        self.assertEqual(id_res.output.strip(), "f1")

        tree_res = self.invoke_client(["tree", "--depth", "0"], client)
        self.assertEqual(tree_res.exit_code, 0, tree_res.output)
        self.assertIn("a.mp4", tree_res.output)

        du_res = self.invoke_client(["du", "--json"], client)
        self.assertEqual(du_res.exit_code, 0, du_res.output)
        self.assertEqual(json.loads(du_res.output)["total_bytes"], 100)

    def test_get_and_rename(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file")]),
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file")]),
        ]
        client.get_file.return_value = PikPakFile.model_validate(
            {
                "id": "f1",
                "name": "a.mp4",
                "kind": "file",
                "size": "10 MB",
                "parent_id": "d1",
                "created": "2026-07-11 17:23",
                "modified": "2026-07-11 17:23",
                "params": {"url": "https://example.com/video", "duration": "90"},
            }
        )
        client.rename.return_value = {"status": "ok"}

        get_res = self.invoke_client(["get", "/Movies/a.mp4", "--raw"], client)
        output = _output(get_res)
        self.assertEqual(get_res.exit_code, 0, output)
        self.assertIn("a.mp4", output)
        self.assertIn("https://example.com/video", output)
        self.assertIn("90s", output)
        client.get_file.assert_called_once_with("f1", url_type=None, raw=True)

        get_json_res = self.invoke_client(["get", "f1", "--url-type", "download", "--json"], client)
        self.assertEqual(get_json_res.exit_code, 0, get_json_res.output)
        self.assertEqual(json.loads(get_json_res.output)["id"], "f1")

        rename_res = self.invoke_client(["rename", "/Movies/a.mp4", "b.mp4"], client)
        self.assertEqual(rename_res.exit_code, 0, rename_res.output)
        self.assertIn("已重命名为：b.mp4", rename_res.output)
        client.rename.assert_called_once_with("f1", "b.mp4")

        rename_json_res = self.invoke_client(["rename", "f1", "c.mp4", "--json"], client)
        self.assertEqual(rename_json_res.exit_code, 0, rename_json_res.output)
        self.assertEqual(json.loads(rename_json_res.output)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
