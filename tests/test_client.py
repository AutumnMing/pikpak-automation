"""PikPakClient 单元测试。"""

import json
import os
import tempfile
import unittest
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pikpak_automation.adapters.pikpak.client import (
    PikPakAuthenticationError,
    PikPakClient,
    PikPakError,
)
from pikpak_automation.adapters.pikpak.executor import CommandExecutor, CommandResult


class FakeExecutor(CommandExecutor):
    """记录调用参数并按顺序返回预设结果的执行器。"""

    def __init__(self, responses: Sequence[CommandResult] = ()) -> None:
        super().__init__()
        self.responses = list(responses)
        self.calls: list[tuple[list[str], float | None]] = []

    def execute(
        self,
        args: Sequence[str | os.PathLike[str]],
        timeout: float | None = None,
    ) -> CommandResult:
        self.calls.append(([str(arg) for arg in args], timeout))
        if not self.responses:
            raise AssertionError("FakeExecutor 没有剩余响应")
        return self.responses.pop(0)


def json_result(payload: Any, *, returncode: int = 0, stderr: str = "") -> CommandResult:
    return CommandResult(
        returncode=returncode,
        stdout=json.dumps(payload, ensure_ascii=False),
        stderr=stderr,
    )


def text_result(text: str, *, returncode: int = 0, stderr: str = "") -> CommandResult:
    return CommandResult(returncode=returncode, stdout=text, stderr=stderr)


class ClientTestCase(unittest.TestCase):
    def setUp(self):
        self.executor = FakeExecutor()
        self.client = PikPakClient(self.executor, timeout=30)

    def respond(self, payload: Any) -> None:
        self.executor.responses.append(json_result(payload))


class FileBrowseTests(ClientTestCase):
    def test_list_files_builds_args_and_parses_page(self):
        self.respond(
            {
                "files": [
                    {
                        "id": "f1",
                        "parent_id": "p1",
                        "name": "movie.mp4",
                        "kind": "file",
                        "size": "1.2 GB",
                        "mime_type": "video/mp4",
                        "file_category": "video",
                        "modified": "2026-01-01 10:00",
                        "hash": "abc",
                    }
                ],
                "next_page_token": "next",
            }
        )
        page = self.client.list_files("p1", limit=50, token="tok", kind="file")

        self.assertEqual(page.next_page_token, "next")
        self.assertEqual(len(page.files), 1)
        self.assertEqual(page.files[0].id, "f1")
        self.assertTrue(page.files[0].is_file)
        self.assertEqual(page.files[0].mime_type, "video/mp4")
        self.assertEqual(
            self.executor.calls[0],
            (["ls", "p1", "-l", "50", "-t", "tok", "--type", "file", "-F", "json"], 30),
        )

    def test_list_files_root_uses_empty_parent(self):
        self.respond({"files": []})
        page = self.client.list_files()

        self.assertEqual(page.files, [])
        self.assertEqual(self.executor.calls[0][0], ["ls", "-l", "100", "-F", "json"])

    def test_list_files_raw_passes_raw_flag(self):
        self.respond(
            {
                "files": [
                    {
                        "id": "f1",
                        "name": "clip.mp4",
                        "kind": "drive#file",
                        "size": "2048",
                        "params": {"url": "https://example.com/v1"},
                    }
                ]
            }
        )
        page = self.client.list_files("p1", limit=200, raw=True)

        self.assertEqual(
            self.executor.calls[0][0], ["ls", "p1", "-l", "200", "--raw", "-F", "json"]
        )
        self.assertEqual(page.files[0].model_dump()["params"]["url"], "https://example.com/v1")

    def test_get_file_normalizes_type_and_mime(self):
        self.respond(
            {
                "id": "f1",
                "name": "movie.mp4",
                "type": "file",
                "size": "1 MB",
                "mime": "video/mp4",
                "created": "2026-01-01 10:00:00",
                "modified": "2026-01-01 10:00:00",
                "phase": "PHASE_TYPE_COMPLETE",
            }
        )
        file = self.client.get_file("f1", url_type="download")

        self.assertEqual(file.kind, "file")
        self.assertEqual(file.mime_type, "video/mp4")
        self.assertEqual(
            self.executor.calls[0][0],
            ["get", "f1", "--url-type", "download", "-F", "json"],
        )

    def test_get_file_raw_passes_flag_and_keeps_extra_fields(self):
        self.respond(
            {
                "id": "f1",
                "name": "movie.mp4",
                "kind": "drive#file",
                "size": "1048576",
                "created_time": "2026-07-11T17:23:00Z",
                "modified_time": "2026-07-11T17:23:00Z",
                "params": {"url": "https://example.com/video", "duration": "120"},
            }
        )
        file = self.client.get_file("f1", url_type="download", raw=True)

        self.assertEqual(self.executor.calls[0][0], ["get", "f1", "--raw", "-F", "json"])
        dumped = file.model_dump()
        self.assertEqual(dumped["params"]["url"], "https://example.com/video")
        self.assertEqual(dumped["created_time"], "2026-07-11T17:23:00Z")


class FileOperationTests(ClientTestCase):
    def test_move_supports_multiple_ids_and_root_target(self):
        self.respond({"status": "ok"})
        self.client.move(["a", "b"], "")

        self.assertEqual(self.executor.calls[0][0], ["mv", "a", "b", "", "-F", "json"])

    def test_copy_and_rename(self):
        self.executor.responses.extend(
            [json_result({"status": "ok"}), json_result({"status": "ok"})]
        )

        self.client.copy("a", "p1")
        self.client.rename("a", "new-name")

        self.assertEqual(self.executor.calls[0][0], ["cp", "a", "p1", "-F", "json"])
        self.assertEqual(self.executor.calls[1][0], ["rename", "a", "new-name", "-F", "json"])

    def test_mutation_accepts_plain_text_output(self):
        self.executor.responses.append(text_result("Copied"))

        result = self.client.copy("a", "p1")

        self.assertEqual(result, {"status": "ok", "message": "Copied"})
        self.assertEqual(self.executor.calls[0][0], ["cp", "a", "p1", "-F", "json"])

    def test_delete_create_folder_and_star(self):
        self.executor.responses.extend([json_result({"status": "ok"}) for _ in range(4)])

        self.client.delete(["a", "b"])
        self.client.create_folder("Movies", parent_id="p1")
        self.client.star("a")
        self.client.unstar("a")

        self.assertEqual(self.executor.calls[0][0], ["rm", "a", "b", "-F", "json"])
        self.assertEqual(self.executor.calls[1][0], ["mkdir", "Movies", "-p", "p1", "-F", "json"])
        self.assertEqual(self.executor.calls[2][0], ["star", "a", "-F", "json"])
        self.assertEqual(self.executor.calls[3][0], ["unstar", "a", "-F", "json"])

    def test_empty_id_rejected(self):
        with self.assertRaises(ValueError):
            self.client.delete([])


class TransferTests(ClientTestCase):
    def test_upload_builds_all_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "movie.mp4"
            path.write_bytes(b"data")
            self.respond(
                {
                    "file_id": "f1",
                    "name": "renamed.mp4",
                    "phase": "PHASE_TYPE_COMPLETE",
                    "instant_upload": True,
                }
            )
            result = self.client.upload(
                path,
                parent_id="p1",
                name="renamed.mp4",
                wait=True,
                parallel=5,
                part_size="8MB",
            )

        self.assertEqual(result.file_id, "f1")
        self.assertTrue(result.instant_upload)
        self.assertEqual(
            self.executor.calls[0],
            (
                [
                    "upload",
                    str(path),
                    "-p",
                    "p1",
                    "-n",
                    "renamed.mp4",
                    "-w",
                    "--parallel",
                    "5",
                    "--part-size",
                    "8MB",
                    "-F",
                    "json",
                ],
                None,
            ),
        )

    def test_upload_missing_path_raises(self):
        with self.assertRaises(FileNotFoundError):
            self.client.upload("definitely-missing-file.mp4")

    def test_parse_upload_result_skips_progress_lines(self):
        result = self.client.parse_upload_result(
            '10% [==>] 1/10 GiB\n55% [=====>]\n{"file_id": "f1", "name": "a.txt"}\n'
        )

        self.assertEqual(result.file_id, "f1")
        self.assertEqual(result.name, "a.txt")

    def test_error_from_output_maps_auth_errors(self):
        error = self.client.error_from_output(
            "",
            '{"error": {"code": "UNAUTHENTICATED", "message": "login required"}}',
            1,
        )

        self.assertIsInstance(error, PikPakAuthenticationError)

    def test_download_resolves_local_paths(self):
        self.executor.cwd = Path("downloads")
        self.executor.responses.extend(
            [
                text_result(""),
                json_result({"id": "f1", "name": "movie.mp4", "type": "file"}),
            ]
        )

        paths = self.client.download("f1")

        self.assertEqual(paths, [Path("downloads") / "movie.mp4"])
        self.assertEqual(self.executor.calls[0], (["download", "f1", "--parallel", "8"], None))
        self.assertEqual(self.executor.calls[1], (["get", "f1", "-F", "json"], 30))

    def test_download_rejects_output_with_multiple_ids(self):
        with self.assertRaises(ValueError):
            self.client.download(["a", "b"], output="movie.mp4")

    def test_download_urls_and_play_url(self):
        self.executor.responses.extend(
            [
                text_result("https://a\nhttps://b\n"),
                text_result("https://play\n"),
            ]
        )

        urls = self.client.download_urls("f1")
        play_url = self.client.play_url("f1")

        self.assertEqual(urls, ["https://a", "https://b"])
        self.assertEqual(play_url, "https://play")
        self.assertEqual(self.executor.calls[0][0], ["download", "f1", "--url-only"])
        self.assertEqual(self.executor.calls[1][0], ["play", "f1", "--url-only"])


class TaskTests(ClientTestCase):
    def test_add_and_get_task(self):
        self.respond({"task_id": "t1", "file_name": "movie.mp4"})
        data = self.client.add_cloud_task("magnet:?xt=abc", parent_id="p1")

        self.assertEqual(data["task_id"], "t1")
        self.assertEqual(
            self.executor.calls[0][0],
            ["task", "add", "magnet:?xt=abc", "-p", "p1", "-F", "json"],
        )

    def test_list_tasks_builds_filters(self):
        self.respond(
            {
                "tasks": [{"id": "t1", "name": "Task", "status": "Running", "progress": 10}],
                "next_page_token": "next",
            }
        )
        page = self.client.list_tasks(status="running,pending", limit=5, token="tok")

        self.assertEqual(page.tasks[0].status, "Running")
        self.assertEqual(page.next_page_token, "next")
        self.assertEqual(
            self.executor.calls[0][0],
            [
                "task",
                "ls",
                "-l",
                "5",
                "--type",
                "offline",
                "-s",
                "running,pending",
                "--token",
                "tok",
                "-F",
                "json",
            ],
        )

    def test_delete_tasks_can_delete_files(self):
        self.respond({"status": "ok"})
        self.client.delete_tasks(["t1", "t2"], delete_files=True)

        self.assertEqual(
            self.executor.calls[0][0],
            ["task", "rm", "t1", "t2", "--delete-files", "-F", "json"],
        )


class TrashAndShareTests(ClientTestCase):
    def test_list_trash_and_restore(self):
        self.respond(
            {
                "files": [
                    {
                        "id": "t1",
                        "parent_id": "",
                        "name": "old.mp4",
                        "kind": "file",
                        "size": "10 MB",
                        "delete_time": "2026-02-01",
                    }
                ]
            }
        )
        self.respond({"status": "accepted", "ids": ["t1"]})

        page = self.client.list_trash(limit=50, token="tok")
        restored = self.client.restore_trash("t1")

        self.assertEqual(page.files[0].delete_time, "2026-02-01")
        self.assertEqual(restored.status, "accepted")
        self.assertEqual(restored.ids, ["t1"])
        self.assertEqual(
            self.executor.calls[0][0], ["trash", "ls", "-l", "50", "-t", "tok", "-F", "json"]
        )
        self.assertEqual(self.executor.calls[1][0], ["trash", "restore", "t1", "-F", "json"])

    def test_create_share_with_random_password(self):
        self.respond(
            {
                "share_id": "s1",
                "share_url": "https://mypikpak.com/s/s1",
                "pass_code": "1234",
                "share_text": "https://mypikpak.com/s/s1 1234",
            }
        )
        info = self.client.create_share(
            ["f1", "f2"],
            title="Movie",
            expiration=7,
            random_password=True,
            restore_limit=10,
        )

        self.assertEqual(info.share_id, "s1")
        self.assertEqual(
            self.executor.calls[0][0],
            [
                "share",
                "create",
                "f1",
                "f2",
                "-e",
                "7",
                "-r",
                "10",
                "-t",
                "Movie",
                "-P",
                "-F",
                "json",
            ],
        )

    def test_get_share_and_restore_share(self):
        self.respond(
            {
                "title": "Movie",
                "status": "OK",
                "file_list": [{"id": "f1", "name": "movie.mp4", "kind": "file"}],
                "next_page_token": "next",
            }
        )
        self.respond({"restore_status": "accepted", "file_id": "f1", "restore_task_id": "rt1"})

        share = self.client.get_share("s1", password="pw", parent_id="p1", limit=50, token="tok")
        restored = self.client.restore_share(
            "s1", password="pw", parent_id="p1", file_ids=["f1", "f2"]
        )

        self.assertEqual(share.file_list[0].name, "movie.mp4")
        self.assertEqual(restored.restore_task_id, "rt1")
        self.assertEqual(
            self.executor.calls[0][0],
            [
                "share",
                "get",
                "s1",
                "-l",
                "50",
                "-p",
                "pw",
                "--parent",
                "p1",
                "--token",
                "tok",
                "-F",
                "json",
            ],
        )
        self.assertEqual(
            self.executor.calls[1][0],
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
                "-F",
                "json",
            ],
        )

    def test_create_share_rejects_conflicting_password_flags(self):
        with self.assertRaises(ValueError):
            self.client.create_share("f1", password="pw", random_password=True)

    def test_share_history(self):
        self.respond(
            {
                "records": [
                    {
                        "id": "r1",
                        "share_id": "s1",
                        "title": "T",
                        "created": "2026-01-01",
                    }
                ],
                "next_page_token": "n",
            }
        )

        page = self.client.share_history(limit=5, token="tok")

        self.assertEqual(page.records[0].id, "r1")
        self.assertEqual(page.next_page_token, "n")
        self.assertEqual(
            self.executor.calls[0][0],
            ["share", "history", "-l", "5", "--token", "tok", "-F", "json"],
        )


class AuthTests(ClientTestCase):
    def test_auth_status_logged_out(self):
        self.respond({"logged_in": False})
        info = self.client.auth_status()

        self.assertFalse(info.logged_in)
        self.assertEqual(self.executor.calls[0][0], ["auth", "status", "-F", "json"])

    def test_ensure_authenticated_raises_when_logged_out(self):
        self.respond({"logged_in": False})
        with self.assertRaises(PikPakAuthenticationError):
            self.client.ensure_authenticated()

    def test_logout_runs_auth_logout(self):
        self.executor.responses.append(text_result("Logged out"))

        result = self.client.logout()

        self.assertTrue(result.ok)
        self.assertEqual(self.executor.calls[0][0], ["auth", "logout"])

    def test_device_login_flow(self):
        self.respond(
            {
                "device_code": "dc",
                "verification_uri": "https://mypikpak.com/device",
                "user_code": "ABCD",
                "expires_in": 600,
                "interval": 5,
            }
        )
        self.respond({"status": "pending"})

        info = self.client.start_device_login(label="test", scope=["files:read", "cloud_download"])
        polled = self.client.poll_device_login("dc")

        self.assertEqual(info["device_code"], "dc")
        self.assertEqual(polled["status"], "pending")
        self.assertEqual(
            self.executor.calls[0][0],
            [
                "auth",
                "login",
                "-m",
                "device",
                "-l",
                "test",
                "--scope",
                "files:read,cloud_download",
                "-F",
                "json",
            ],
        )
        self.assertEqual(
            self.executor.calls[1][0],
            ["auth", "login", "--continue", "dc", "-F", "json"],
        )


class ErrorTests(ClientTestCase):
    def test_json_error_on_stderr_is_mapped(self):
        error = {
            "error": {
                "code": "FILE_NOT_FOUND",
                "message": "Failed to get file info",
                "reason": "File does not exist",
                "hint": "Check the ID",
                "request_id": "req-1",
                "status": 404,
            }
        }
        self.executor.responses.append(text_result("", returncode=1, stderr=json.dumps(error)))

        with self.assertRaises(PikPakError) as ctx:
            self.client.get_file("missing")

        self.assertEqual(ctx.exception.code, "FILE_NOT_FOUND")
        self.assertEqual(ctx.exception.reason, "File does not exist")
        self.assertEqual(ctx.exception.hint, "Check the ID")
        self.assertEqual(ctx.exception.request_id, "req-1")
        self.assertEqual(ctx.exception.status, 404)
        self.assertNotIsInstance(ctx.exception, PikPakAuthenticationError)

    def test_auth_error_code_is_normalized_and_subclassed(self):
        error = {
            "error": {
                "code": "unauthenticated",
                "message": "Failed to get list",
                "reason": "Unauthenticated",
                "hint": "Run 'pikpak auth login'",
                "status": 401,
            }
        }
        self.executor.responses.append(text_result("", returncode=1, stderr=json.dumps(error)))

        with self.assertRaises(PikPakAuthenticationError) as ctx:
            self.client.list_files()

        self.assertEqual(ctx.exception.code, "UNAUTHENTICATED")

    def test_invalid_json_response_raises(self):
        self.executor.responses.append(text_result("not-json"))

        with self.assertRaises(PikPakError) as ctx:
            self.client.list_files()

        self.assertEqual(ctx.exception.code, "INVALID_RESPONSE")

    def test_plain_text_error_falls_back_to_stderr(self):
        self.executor.responses.append(text_result("", returncode=1, stderr="network unreachable"))

        with self.assertRaises(PikPakError) as ctx:
            self.client.list_files()

        self.assertEqual(str(ctx.exception), "network unreachable")


if __name__ == "__main__":
    unittest.main()
