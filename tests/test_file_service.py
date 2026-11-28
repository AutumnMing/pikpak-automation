"""FileService 单元测试."""

import unittest
from typing import Any
from unittest.mock import MagicMock, call

from pikpak_automation.adapters.pikpak.client import PikPakClient
from pikpak_automation.adapters.pikpak.models import FilePage, PikPakFile, RestoreResult
from pikpak_automation.services.file_service import FileService, format_bytes, parse_size_bytes


class FileServiceTests(unittest.TestCase):
    def setUp(self):
        self.client: Any = MagicMock(spec=PikPakClient)
        self.service = FileService(self.client)

    def test_list_files_delegates(self):
        page = FilePage()
        self.client.list_files.return_value = page

        result = self.service.list_files("p1", limit=10, token="t", kind="folder")

        self.assertIs(result, page)
        self.client.list_files.assert_called_once_with("p1", limit=10, token="t", kind="folder")

    def test_iter_files_follows_pagination(self):
        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="f1", name="a")], next_page_token="t1"),
            FilePage(files=[PikPakFile(id="f2", name="b")]),
        ]

        files = list(self.service.iter_files("root", kind="file", page_size=50))

        self.assertEqual([item.id for item in files], ["f1", "f2"])
        self.assertEqual(
            self.client.list_files.call_args_list,
            [
                call("root", limit=50, token=None, kind="file"),
                call("root", limit=50, token="t1", kind="file"),
            ],
        )

    def test_mutations_delegate(self):
        self.client.create_folder.return_value = {"id": "new"}
        self.client.move.return_value = {"status": "ok"}
        self.client.copy.return_value = {"status": "ok"}
        self.client.rename.return_value = {"status": "ok"}
        self.client.delete.return_value = {"status": "ok"}

        self.assertEqual(self.service.create_folder("Movies", parent_id="p1"), {"id": "new"})
        self.service.move(["a", "b"], "p2")
        self.service.copy("a", "p3")
        self.service.rename("a", "b")
        self.service.delete(["a", "b"])

        self.client.create_folder.assert_called_once_with("Movies", parent_id="p1")
        self.client.move.assert_called_once_with(["a", "b"], "p2")
        self.client.copy.assert_called_once_with("a", "p3")
        self.client.rename.assert_called_once_with("a", "b")
        self.client.delete.assert_called_once_with(["a", "b"])

    def test_trash_delegates(self):
        self.client.list_trash.return_value = FilePage()
        self.client.restore_trash.return_value = RestoreResult(
            status="accepted",
            ids=["t1"],
        )

        page = self.service.list_trash(limit=10, token="t")
        result = self.service.restore_trash("t1")

        self.assertIsInstance(page, FilePage)
        self.assertEqual(result.status, "accepted")
        self.client.list_trash.assert_called_once_with(limit=10, token="t")
        self.client.restore_trash.assert_called_once_with("t1")

    def test_resolve_target_and_path(self):
        self.assertEqual(self.service.resolve_target(""), "")
        self.assertEqual(self.service.resolve_target("folder123"), "folder123")
        self.assertEqual(self.service.resolve_path("/"), "")

        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="demo.mp4", kind="file")]),
        ]
        resolved = self.service.resolve_path("/Movies/demo.mp4", kind="file")
        self.assertEqual(resolved, "f1")

    def test_resolve_path_errors_on_missing_or_conflict(self):
        self.client.list_files.return_value = FilePage(files=[])
        with self.assertRaisesRegex(ValueError, "云端路径不存在"):
            self.service.resolve_path("/Missing")

        self.client.list_files.return_value = FilePage(
            files=[
                PikPakFile(id="d1", name="Dup", kind="folder"),
                PikPakFile(id="d2", name="Dup", kind="folder"),
            ]
        )
        with self.assertRaisesRegex(ValueError, "同名冲突"):
            self.service.resolve_path("/Dup")

    def test_ensure_folder_path_creates_missing_segments(self):
        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Backup", kind="folder")]),
            FilePage(files=[]),
            FilePage(files=[PikPakFile(id="d2", name="2026", kind="folder")]),
        ]
        self.client.create_folder.return_value = {"status": "ok", "message": "Created"}

        folder_id = self.service.ensure_folder_path("/Backup/2026")

        self.assertEqual(folder_id, "d2")
        self.client.create_folder.assert_called_once_with("2026", parent_id="d1")

    def test_find_recurses_and_matches_wildcard(self):
        self.client.list_files.side_effect = [
            FilePage(
                files=[
                    PikPakFile(id="d1", name="Movies", kind="folder"),
                    PikPakFile(id="f0", name="notes.txt", kind="file"),
                ]
            ),
            FilePage(
                files=[
                    PikPakFile(id="f1", name="demo.mp4", kind="file"),
                    PikPakFile(id="f2", name="cover.jpg", kind="file"),
                ]
            ),
        ]

        hits = self.service.find("*.mp4", kind="file")

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].path, "/Movies/demo.mp4")
        self.assertEqual(hits[0].file.id, "f1")

    def test_resolve_glob_tree_and_du(self):
        self.assertEqual(parse_size_bytes("1024"), 1024)
        self.assertEqual(parse_size_bytes("2 MiB"), 2 * 1024 * 1024)
        self.assertEqual(format_bytes(2048), "2.00 KiB")

        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(
                files=[
                    PikPakFile(id="f1", name="a.mp4", kind="file", size="100"),
                    PikPakFile(id="f2", name="b.txt", kind="file", size="200"),
                ]
            ),
        ]
        self.assertEqual(self.service.resolve_glob("/Movies/*.mp4"), ["f1"])

        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="100")]),
        ]
        nodes = self.service.tree("", max_depth=1)
        self.assertEqual(nodes[0].file.id, "d1")
        self.assertEqual(nodes[0].children[0].file.id, "f1")

        self.client.list_files.side_effect = [
            FilePage(files=[PikPakFile(id="d1", name="Movies", kind="folder")]),
            FilePage(files=[PikPakFile(id="f1", name="a.mp4", kind="file", size="150")]),
        ]
        usage = self.service.du("")
        self.assertEqual(usage.files, 1)
        self.assertEqual(usage.folders, 1)
        self.assertEqual(usage.total_bytes, 150)


if __name__ == "__main__":
    unittest.main()
