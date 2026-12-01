"""CatalogService 单元测试."""

import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from pikpak_automation.adapters.pikpak.client import PikPakClient, PikPakError
from pikpak_automation.adapters.pikpak.models import FilePage, PikPakFile
from pikpak_automation.core.config import Settings
from pikpak_automation.services import CatalogService, CatalogSyncCancelled
from pikpak_automation.storage import CatalogEntry, CatalogRepository, Database, JobRepository
from pikpak_automation.tasks import JobKind, TaskManager, build_builtin_handlers


def _raw_item(
    item_id: str,
    name: str,
    *,
    kind: str = "drive#file",
    parent_id: str = "",
    size: str | None = "1024",
    file_hash: str | None = None,
    url: str | None = None,
    duration: str | None = None,
    width: str | None = None,
    height: str | None = None,
) -> PikPakFile:
    params: dict[str, str] = {}
    if url:
        params["url"] = url
    if duration:
        params["duration"] = duration
    if width:
        params["width"] = width
    if height:
        params["height"] = height
    return PikPakFile.model_validate(
        {
            "id": item_id,
            "name": name,
            "kind": kind,
            "parent_id": parent_id,
            "size": size,
            "hash": file_hash,
            "created_time": "2026-07-11T17:23:00Z",
            "modified_time": "2026-07-11T18:00:00+08:00",
            "params": params,
        }
    )


class CatalogServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.database = Database("sqlite+aiosqlite:///:memory:")
        await self.database.init()
        self.repo = CatalogRepository(self.database.session_factory)

    async def asyncTearDown(self):
        await self.database.dispose()

    async def test_full_sync_bfs_pagination_and_pruning(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(
                files=[_raw_item("d1", "Pornhub", kind="drive#folder", size=None)],
                next_page_token="p2",
            ),
            FilePage(
                files=[
                    _raw_item(
                        "f1",
                        "root.mp4",
                        size="2048",
                        file_hash="h1",
                        url="https://example.com/root",
                        duration="95",
                        width="1920",
                        height="1080",
                    )
                ]
            ),
            FilePage(
                files=[
                    _raw_item(
                        "f2",
                        "nested.mp4",
                        parent_id="d1",
                        size="4096",
                        file_hash="h1",
                        url="https://example.com/nested",
                    )
                ]
            ),
        ]
        # 预先插入一条已不存在的历史文件，验证全盘同步后会被标记为 trashed
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="stale",
                    parent_id="",
                    path="/stale.mp4",
                    name="stale.mp4",
                    kind="file",
                    last_seen_at=datetime.now(UTC) - timedelta(hours=1),
                )
            ]
        )

        progress_events: list[tuple[int, int, str]] = []
        service = CatalogService(self.repo, client)
        result = await service.sync(
            on_progress=lambda files, folders, path: progress_events.append((files, folders, path)),
        )

        self.assertEqual(result.scanned_files, 2)
        self.assertEqual(result.scanned_folders, 1)
        self.assertEqual(result.marked_trashed, 1)
        self.assertEqual(len(progress_events), 3)

        f1 = await self.repo.get_file("f1")
        f2 = await self.repo.get_file("f2")
        stale = await self.repo.get_file("stale")
        assert f1 is not None and f2 is not None and stale is not None
        self.assertEqual(f1.path, "/root.mp4")
        self.assertEqual(f1.duration_sec, 95)
        self.assertEqual(f1.width, 1920)
        self.assertEqual(f1.height, 1080)
        self.assertEqual(f2.path, "/Pornhub/nested.mp4")
        self.assertEqual(f2.source_url, "https://example.com/nested")
        self.assertTrue(stale.trashed)

        # 验证查询接口
        self.assertEqual([x.id for x in await service.search("nested")], ["f2"])
        self.assertEqual(
            [x.id for x in await service.check_url("https://example.com/root")],
            ["f1"],
        )
        dups = await service.find_duplicates(by="hash")
        self.assertEqual([x.id for x in dups["h1"]], ["f2", "f1"])
        stats = await service.get_stats()
        self.assertEqual(stats.files, 2)
        self.assertEqual(stats.total_bytes, 6144)

    async def test_sync_failure_does_not_prune_existing_records(self):
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="keep",
                    parent_id="",
                    path="/keep.mp4",
                    name="keep.mp4",
                    kind="file",
                    last_seen_at=datetime.now(UTC) - timedelta(hours=1),
                )
            ]
        )
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = RuntimeError("network error")

        service = CatalogService(self.repo, client)
        with self.assertRaises(RuntimeError):
            await service.sync()

        keep = await self.repo.get_file("keep")
        assert keep is not None
        self.assertFalse(keep.trashed)

    async def test_sync_cancelled_raises_and_preserves_data(self):
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="keep",
                    parent_id="",
                    path="/keep.mp4",
                    name="keep.mp4",
                    kind="file",
                    last_seen_at=datetime.now(UTC) - timedelta(hours=1),
                )
            ]
        )
        client = MagicMock(spec=PikPakClient)
        service = CatalogService(self.repo, client)

        async def cancel_now() -> bool:
            return True

        with self.assertRaises(CatalogSyncCancelled):
            await service.sync(cancel_check=cancel_now)

        keep = await self.repo.get_file("keep")
        assert keep is not None
        self.assertFalse(keep.trashed)

    async def test_sync_subpath_only_prunes_target_prefix(self):
        old_time = datetime.now(UTC) - timedelta(hours=1)
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="other",
                    parent_id="",
                    path="/Other/a.mp4",
                    name="a.mp4",
                    kind="file",
                    last_seen_at=old_time,
                ),
                CatalogEntry(
                    id="old_target",
                    parent_id="d1",
                    path="/Movies/old.mp4",
                    name="old.mp4",
                    kind="file",
                    last_seen_at=old_time,
                ),
            ]
        )
        client = MagicMock(spec=PikPakClient)
        # resolve_path("/Movies") 调一次 list_files("", kind="folder")，随后 sync("/Movies") 调 list_files("d1", raw=True)
        client.list_files.side_effect = [
            FilePage(files=[_raw_item("d1", "Movies", kind="folder")]),
            FilePage(files=[_raw_item("f_new", "new.mp4", parent_id="d1", size="500")]),
        ]

        service = CatalogService(self.repo, client)
        result = await service.sync("/Movies")

        self.assertEqual(result.root_path, "/Movies")
        self.assertEqual(result.marked_trashed, 1)
        other = await self.repo.get_file("other")
        old_target = await self.repo.get_file("old_target")
        f_new = await self.repo.get_file("f_new")
        assert other is not None and old_target is not None and f_new is not None
        self.assertFalse(other.trashed)
        self.assertTrue(old_target.trashed)
        self.assertEqual(f_new.path, "/Movies/new.mp4")

    async def test_catalog_sync_job_handler_runs_with_task_manager(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[_raw_item("f1", "demo.mp4", size="1024", url="https://example.com/demo")]
        )
        job_repo = JobRepository(self.database.session_factory)
        handlers = build_builtin_handlers(
            Settings(),
            catalog_service_factory=lambda _profile: CatalogService(self.repo, client),
        )
        manager = TaskManager(job_repo, handlers)
        job = await manager.submit(JobKind.CATALOG_SYNC.value, {"target": ""})

        processed = await manager.run_once()
        self.assertEqual(processed, 1)

        finished = await job_repo.get(job.id)
        assert finished is not None
        self.assertEqual(finished.status, "succeeded")
        assert finished.result is not None
        self.assertEqual(finished.result["scanned_files"], 1)
        stored = await self.repo.get_file("f1")
        assert stored is not None
        self.assertEqual(stored.source_url, "https://example.com/demo")

    async def test_tree_builds_nested_structure_and_respects_depth(self):
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="d1",
                    parent_id="",
                    path="/Pornhub",
                    name="Pornhub",
                    kind="folder",
                ),
                CatalogEntry(
                    id="d2",
                    parent_id="d1",
                    path="/Pornhub/20260711",
                    name="20260711",
                    kind="folder",
                ),
                CatalogEntry(
                    id="f1",
                    parent_id="d2",
                    path="/Pornhub/20260711/clip.mp4",
                    name="clip.mp4",
                    kind="file",
                    size_bytes=2048,
                ),
            ]
        )
        service = CatalogService(self.repo)

        full_tree = await service.tree()
        self.assertEqual(len(full_tree), 1)
        self.assertEqual(full_tree[0].id, "d1")
        self.assertEqual(full_tree[0].children[0].id, "d2")
        self.assertEqual(full_tree[0].children[0].children[0].id, "f1")

        sub_tree = await service.tree("/Pornhub", max_depth=0)
        self.assertEqual(len(sub_tree), 1)
        self.assertEqual(sub_tree[0].id, "d2")
        self.assertEqual(sub_tree[0].children, [])

    async def test_source_type_classification_and_filtering(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.return_value = FilePage(
            files=[
                _raw_item(
                    "f_url", "web.mp4", url="https://www.pornhub.com/view_video.php?viewkey=1"
                ),
                _raw_item("f_mag", "bt.zip", url="magnet:?xt=urn:btih:abc"),
                PikPakFile.model_validate(
                    {
                        "id": "f_share",
                        "name": "shared.mp4",
                        "kind": "drive#file",
                        "size": "100",
                        "params": {
                            "platform": "Share",
                            "original_share_id": "s123",
                            "url": "https://mypikpak.com/s/s123",
                        },
                    }
                ),
                _raw_item("f_up", "local.mp4"),
            ]
        )
        service = CatalogService(self.repo, client)
        await service.sync()

        self.assertEqual([x.id for x in await service.search("web", source_type="url")], ["f_url"])
        self.assertEqual(
            [x.id for x in await service.search("bt", source_type="magnet")], ["f_mag"]
        )
        self.assertEqual(
            [x.id for x in await service.search("shared", source_type="share")],
            ["f_share"],
        )
        self.assertEqual(
            [x.id for x in await service.search("local", source_type="upload")],
            ["f_up"],
        )
        stats = await service.get_stats()
        self.assertEqual(
            stats.by_source_type,
            {"url": 1, "magnet": 1, "share": 1, "upload": 1},
        )

    async def test_tree_works_for_partially_synced_subpath_without_root_node(self):
        await self.repo.upsert_files(
            [
                CatalogEntry(
                    id="f1",
                    parent_id="remote_dir_id",
                    path="/202601/raikun325/a.mp4",
                    name="a.mp4",
                    kind="file",
                    size_bytes=512,
                ),
                CatalogEntry(
                    id="d_sub",
                    parent_id="remote_dir_id",
                    path="/202601/raikun325/sub",
                    name="sub",
                    kind="folder",
                ),
                CatalogEntry(
                    id="f2",
                    parent_id="d_sub",
                    path="/202601/raikun325/sub/b.mp4",
                    name="b.mp4",
                    kind="file",
                    size_bytes=1024,
                ),
            ]
        )
        nodes = await CatalogService(self.repo).tree("/202601/raikun325")
        self.assertEqual([n.id for n in nodes], ["f1", "d_sub"])
        self.assertEqual([c.id for c in nodes[1].children], ["f2"])

    async def test_sync_retries_on_rate_limit_error(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            PikPakError("rate limit exceeded", code="RATE_LIMITED"),
            FilePage(files=[_raw_item("f1", "ok.mp4", size="100")]),
        ]
        result = await CatalogService(self.repo, client).sync(
            max_retries=2,
            backoff_base=0.0,
        )
        self.assertEqual(result.scanned_files, 1)
        self.assertEqual(client.list_files.call_count, 2)

    async def test_sync_resume_skips_already_scanned_folders(self):
        client = MagicMock(spec=PikPakClient)
        client.list_files.side_effect = [
            FilePage(
                files=[
                    _raw_item("d_done", "Done", kind="drive#folder", size=None),
                    _raw_item("d_todo", "Todo", kind="drive#folder", size=None),
                ]
            ),
            FilePage(files=[_raw_item("f_done", "done.mp4", parent_id="d_done", size="50")]),
            RuntimeError("interrupted"),
        ]
        service = CatalogService(self.repo, client)
        with self.assertRaises(RuntimeError):
            await service.sync()

        # 断点续传时 d_done 已有子节点落库，应跳过 d_done 只拉根目录和 d_todo
        client.list_files.side_effect = [
            FilePage(
                files=[
                    _raw_item("d_done", "Done", kind="drive#folder", size=None),
                    _raw_item("d_todo", "Todo", kind="drive#folder", size=None),
                ]
            ),
            FilePage(files=[_raw_item("f_todo", "todo.mp4", parent_id="d_todo", size="100")]),
        ]
        resumed = await service.sync(resume=True)
        self.assertEqual(resumed.scanned_files, 1)
        self.assertEqual(client.list_files.call_count, 5)

    async def _sync_library(self) -> CatalogService:
        client = MagicMock(spec=PikPakClient)
        folder = "drive#folder"
        client.list_files.side_effect = [
            FilePage(
                files=[
                    _raw_item("d1", "Pornhub", kind=folder, size=None),
                    _raw_item("d2", "YouTube", kind=folder, size=None),
                ]
            ),
            FilePage(
                files=[
                    _raw_item("d3", "model-a", kind=folder, size=None, parent_id="d1"),
                    _raw_item("d4", "model-b", kind=folder, size=None, parent_id="d1"),
                    _raw_item("x", "loose.mp4", parent_id="d1", size="10"),
                ]
            ),
            FilePage(files=[_raw_item("y1", "yt.mp4", parent_id="d2", size="500")]),
            FilePage(
                files=[
                    _raw_item("a1", "a1.mp4", parent_id="d3", size="1000", file_hash="H"),
                    _raw_item("a2", "a2.mp4", parent_id="d3", size="2000"),
                ]
            ),
            FilePage(files=[_raw_item("b1", "b1.mp4", parent_id="d4", size="300", file_hash="H")]),
        ]
        service = CatalogService(self.repo, client)
        await service.sync()
        return service

    async def test_folder_stats_by_author_depth_and_sort(self):
        service = await self._sync_library()

        authors = await service.folder_stats("/Pornhub", sort="size")
        self.assertEqual(
            [(x.name, x.files, x.total_bytes) for x in authors],
            [("model-a", 2, 3000), ("model-b", 1, 300), ("Pornhub", 1, 10)],
        )
        self.assertEqual(authors[0].path, "/Pornhub/model-a")
        self.assertEqual(authors[2].path, "/Pornhub")  # 直属文件归入根目录自身

        by_name = await service.folder_stats("/Pornhub", sort="name", top=2)
        self.assertEqual([x.name for x in by_name], ["model-a", "model-b"])
        by_count = await service.folder_stats("/Pornhub", sort="count", top=1)
        self.assertEqual(by_count[0].name, "model-a")

        top_level = await service.folder_stats("/", depth=1)
        self.assertEqual({x.path for x in top_level}, {"/Pornhub", "/YouTube"})
        deep = await service.folder_stats("/", depth=2)
        self.assertIn("/Pornhub/model-a", {x.path for x in deep})
        with self.assertRaises(ValueError):
            await service.folder_stats("/", depth=0)

    async def test_under_scopes_search_and_dupes(self):
        service = await self._sync_library()

        hits = await service.search("mp4", under="/Pornhub/model-a")
        self.assertEqual(sorted(x.id for x in hits), ["a1", "a2"])
        self.assertEqual(len(await service.search("mp4", under="/Pornhub")), 4)
        # 前缀不应误匹配同名前缀目录
        self.assertEqual(await service.search("mp4", under="/Pornhub/model"), [])

        self.assertEqual(len(await service.find_duplicates()), 1)
        self.assertEqual(len(await service.find_duplicates(under="/Pornhub")), 1)
        self.assertEqual(await service.find_duplicates(under="/Pornhub/model-a"), {})


if __name__ == "__main__":
    unittest.main()
