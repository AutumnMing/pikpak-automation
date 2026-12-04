"""本机 Web UI 路由与安全中间件测试."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from pikpak_automation.api import create_app
from pikpak_automation.core.config import Settings
from pikpak_automation.web.dependencies import (
    get_auth_service,
    get_file_service,
    get_pikpak_client,
)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'web_test.db'}",
        data_dir=tmp_path / "data",
        api_key="test-key",
    )


def _mock_file_service() -> MagicMock:
    service = MagicMock()
    folder = SimpleNamespace(
        id="folder-1",
        name="Movies",
        parent_id="",
        kind="drive#folder",
        size=0,
        modified="2026-11-29T10:00:00Z",
    )
    file_item = SimpleNamespace(
        id="file-1",
        name="demo.mkv",
        parent_id="",
        kind="drive#file",
        size=2048,
        modified="2026-11-29T10:05:00Z",
    )
    service.list_files.return_value = SimpleNamespace(files=[folder, file_item])
    service.get_file.return_value = folder
    service.resolve_path.return_value = "folder-1"
    return service


def _mock_auth_service() -> MagicMock:
    auth = MagicMock()
    auth.get_status.return_value = SimpleNamespace(logged_in=True)
    return auth


def test_web_disabled_by_default(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.get("/")
        assert resp.status_code == 404


def test_pages_and_htmx_partials(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    mock_fs = _mock_file_service()
    app.dependency_overrides[get_file_service] = lambda: mock_fs
    app.dependency_overrides[get_auth_service] = _mock_auth_service

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.get("/")
        assert resp.status_code == 200
        assert "<html" in resp.text
        assert "Movies" in resp.text
        assert "demo.mkv" in resp.text

        frag = client.get("/ui/files?id=folder-1")
        assert frag.status_code == 200
        assert "<html" not in frag.text
        assert "Movies" in frag.text

        jobs_resp = client.get("/jobs")
        assert jobs_resp.status_code == 200
        assert "任务中心" in jobs_resp.text

        jobs_frag = client.get("/ui/jobs")
        assert jobs_frag.status_code == 200
        assert "<html" not in jobs_frag.text


def test_security_host_and_origin(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    app.dependency_overrides[get_file_service] = _mock_file_service

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        bad_host = client.get("/", headers={"Host": "192.168.1.10:8765"})
        assert bad_host.status_code == 403

        cross_origin = client.post(
            "/ui/folders",
            data={"name": "test", "parent_id": ""},
            headers={"Origin": "http://evil.example.com"},
        )
        assert cross_origin.status_code == 403

        same_origin = client.post(
            "/ui/folders",
            data={"name": "test", "parent_id": ""},
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert same_origin.status_code == 200


def test_file_actions_and_jobs(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    mock_fs = _mock_file_service()
    app.dependency_overrides[get_file_service] = lambda: mock_fs

    local_file = tmp_path / "sample.txt"
    local_file.write_text("hello", encoding="utf-8")

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 新建文件夹
        r_mkdir = client.post(
            "/ui/folders",
            data={"name": "NewDir", "parent_id": "p1"},
            headers=headers,
        )
        assert r_mkdir.status_code == 200
        mock_fs.create_folder.assert_called_once_with("NewDir", parent_id="p1")

        # 重命名
        r_rename = client.post(
            "/ui/files/file-1/rename",
            data={"parent_id": "p1"},
            headers={**headers, "HX-Prompt": "renamed.mkv"},
        )
        assert r_rename.status_code == 200
        mock_fs.rename.assert_called_once_with("file-1", "renamed.mkv")

        # 删除
        r_del = client.post(
            "/ui/files/delete",
            data={"ids": ["file-1", "folder-1"], "parent_id": "p1"},
            headers=headers,
        )
        assert r_del.status_code == 200
        mock_fs.delete.assert_called_once_with(["file-1", "folder-1"])

        # 下载提交 Job
        r_dl = client.post(
            "/ui/files/file-1/download",
            data={"output_dir": str(tmp_path / "dl")},
            headers=headers,
        )
        assert r_dl.status_code == 200
        assert "已提交任务" in r_dl.text

        # 上传不存在的本机路径 -> 错误 toast
        r_up_bad = client.post(
            "/ui/upload",
            data={"local_path": str(tmp_path / "missing.bin"), "parent_id": ""},
            headers=headers,
        )
        assert r_up_bad.status_code == 200
        assert r_up_bad.headers.get("HX-Retarget") == "#toast"
        assert "本机路径不存在" in r_up_bad.text

        # 上传存在的本机路径 -> 创建 Job
        r_up_ok = client.post(
            "/ui/upload",
            data={"local_path": str(local_file), "parent_id": "p1"},
            headers=headers,
        )
        assert r_up_ok.status_code == 200
        assert "已提交上传任务" in r_up_ok.text

        # 任务中心列表与取消
        jobs_frag = client.get("/ui/jobs")
        assert jobs_frag.status_code == 200
        assert "download" in jobs_frag.text
        assert "upload" in jobs_frag.text

        # 获取第一个 job id 并取消
        import re

        match = re.search(r'id="job-row-([^"]+)"', jobs_frag.text)
        assert match is not None
        job_id = match.group(1)
        r_cancel = client.post(f"/ui/jobs/{job_id}/cancel", headers=headers)
        assert r_cancel.status_code == 200
        assert "cancelled" in r_cancel.text


def test_fluent_workbench_layout_assets_and_summary(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    app.dependency_overrides[get_file_service] = _mock_file_service
    app.dependency_overrides[get_auth_service] = _mock_auth_service

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 1. 四区工作台与静态资源引用
        resp = client.get("/")
        assert resp.status_code == 200
        assert "/static/theme.css" in resp.text
        assert "/static/app.css" in resp.text
        assert "/static/alpine.min.js" in resp.text
        assert "pico.min.css" not in resp.text
        assert 'class="workbench"' in resp.text
        assert 'id="global-capsule"' in resp.text
        assert 'id="theme-toggle-btn"' in resp.text

        # 2. 静态资源可正常访问
        theme_resp = client.get("/static/theme.css")
        assert theme_resp.status_code == 200
        assert "--bg-sidebar" in theme_resp.text

        alpine_resp = client.get("/static/alpine.min.js")
        assert alpine_resp.status_code == 200
        assert len(alpine_resp.content) > 1000

        # 3. 顶栏状态片段包含登录态与 Worker 徽章
        status_resp = client.get("/ui/status")
        assert status_resp.status_code == 200
        assert "<html" not in status_resp.text
        assert "已登录" in status_resp.text
        assert "Worker:" in status_resp.text

        # 4. 底部传输胶囊摘要：空闲 -> 有排队任务
        idle_summary = client.get("/ui/jobs/summary")
        assert idle_summary.status_code == 200
        assert "<html" not in idle_summary.text
        assert "空闲" in idle_summary.text

        r_dl = client.post(
            "/ui/files/file-1/download",
            data={"output_dir": str(tmp_path / "dl")},
            headers=headers,
        )
        assert r_dl.status_code == 200

        active_summary = client.get("/ui/jobs/summary")
        assert active_summary.status_code == 200
        assert "排队 1" in active_summary.text


def _mock_pikpak_client() -> MagicMock:
    client = MagicMock()
    client.version.return_value = "pikpak v1.2.3"
    client.add_cloud_task.return_value = {"task_id": "cloud-task-1", "file_name": "video.mp4"}
    return client


def test_sidebar_and_tasks_page_dry_run_and_submit(tmp_path: Path) -> None:
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'tasks_test.db'}",
        data_dir=tmp_path / "data",
        api_key="test-key",
        library_roots=["/Pornhub"],
    )
    app = create_app(settings, enable_web=True)
    mock_client = _mock_pikpak_client()
    app.dependency_overrides[get_file_service] = _mock_file_service
    app.dependency_overrides[get_auth_service] = _mock_auth_service
    app.dependency_overrides[get_pikpak_client] = lambda: mock_client

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 侧边栏包含新页面链接
        tasks_resp = client.get("/tasks")
        assert tasks_resp.status_code == 200
        assert 'href="/tasks"' in tasks_resp.text
        assert 'href="/compress"' in tasks_resp.text
        assert 'href="/settings"' in tasks_resp.text
        assert "云下载与批量导入" in tasks_resp.text

        # 单个云下载：无效链接返回错误 toast
        bad_add = client.post(
            "/ui/tasks/add",
            data={"url": "not-a-valid-url"},
            headers=headers,
        )
        assert bad_add.status_code == 200
        assert bad_add.headers.get("HX-Retarget") == "#toast"
        assert "有效的 http/https/magnet 链接" in bad_add.text

        # 单个云下载：有效链接成功提交
        ok_add = client.post(
            "/ui/tasks/add",
            data={"url": "magnet:?xt=urn:btih:abcdef123456"},
            headers=headers,
        )
        assert ok_add.status_code == 200
        assert "cloud-task-1" in ok_add.text
        mock_client.add_cloud_task.assert_called_once_with(
            "magnet:?xt=urn:btih:abcdef123456",
            parent_id="",
        )

        # 批量导入 Dry-Run 预览（含目标目录解析与重复检测）
        links_text = (
            "# 注释行\n"
            "https://example.com/v1 AuthorA\n"
            "https://example.com/v2\n"
            "https://example.com/v1 AuthorA\n"
        )
        preview_resp = client.post(
            "/ui/tasks/import/preview",
            data={
                "links_text": links_text,
                "root": "/Pornhub",
                "author": "DefaultAuthor",
                "skip_existing": "true",
            },
            headers=headers,
        )
        assert preview_resp.status_code == 200
        assert "<html" not in preview_resp.text
        assert "/Pornhub/AuthorA" in preview_resp.text
        assert "/Pornhub/DefaultAuthor" in preview_resp.text
        assert "本批次重复" in preview_resp.text

        # 批量导入作为异步任务提交
        import_resp = client.post(
            "/ui/tasks/import",
            data={
                "links_text": "https://example.com/v1 AuthorA\nhttps://example.com/v2",
                "root": "/Pornhub",
                "author": "DefaultAuthor",
                "skip_existing": "true",
                "as_job": "true",
            },
            headers=headers,
        )
        assert import_resp.status_code == 200
        assert "已提交批量导入任务" in import_resp.text

        jobs_frag = client.get("/ui/jobs")
        assert jobs_frag.status_code == 200
        assert "task_import" in jobs_frag.text


def test_compress_page_and_job_submit_validation(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    app.dependency_overrides[get_file_service] = _mock_file_service
    app.dependency_overrides[get_auth_service] = _mock_auth_service

    source_dir = tmp_path / "to_compress"
    source_dir.mkdir()

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        page = client.get("/compress")
        assert page.status_code == 200
        assert "本地 7z 批量压缩" in page.text
        assert "PIKPAK_AUTOMATION_COMPRESS_PASSWORD" in page.text
        assert "desktop-only-picker" in page.text

        # 不存在的源目录 -> 错误 toast
        bad_resp = client.post(
            "/ui/compress",
            data={"source_dir": str(tmp_path / "missing_dir"), "fmt": "7z", "level": "5"},
            headers=headers,
        )
        assert bad_resp.status_code == 200
        assert bad_resp.headers.get("HX-Retarget") == "#toast"
        assert "源目录不存在或不是目录" in bad_resp.text

        # 存在的源目录 + 有效参数 -> 创建 compress Job
        ok_resp = client.post(
            "/ui/compress",
            data={
                "source_dir": str(source_dir),
                "fmt": "7z",
                "level": "5",
                "volume_size": "500m",
                "parent_id": "folder-1",
                "delete_source": "true",
            },
            headers=headers,
        )
        assert ok_resp.status_code == 200
        assert "已提交压缩任务" in ok_resp.text

        jobs_frag = client.get("/ui/jobs")
        assert jobs_frag.status_code == 200
        assert "compress" in jobs_frag.text


def test_settings_page_and_diagnostics(tmp_path: Path) -> None:
    profiles_dir = tmp_path / "profiles"
    work_profile = profiles_dir / "work"
    work_profile.mkdir(parents=True)
    (work_profile / ".credentials.json").write_text("{}", encoding="utf-8")

    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'settings_test.db'}",
        data_dir=tmp_path / "data",
        profiles_dir=profiles_dir,
        default_profile="work",
        library_roots=["/Pornhub", "/YouTube"],
        api_key="test-key",
    )
    app = create_app(settings, enable_web=True)
    app.dependency_overrides[get_auth_service] = _mock_auth_service
    app.dependency_overrides[get_pikpak_client] = _mock_pikpak_client

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        resp = client.get("/settings")
        assert resp.status_code == 200
        assert "账号与设置" in resp.text
        assert "work" in resp.text
        assert "已登录凭证" in resp.text
        assert "/Pornhub" in resp.text
        assert "/YouTube" in resp.text
        assert "pikpak v1.2.3" in resp.text
        assert "settings_test.db" in resp.text


def test_tasks_import_empty_and_immediate_outcomes(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    mock_client = _mock_pikpak_client()
    app.dependency_overrides[get_file_service] = _mock_file_service
    app.dependency_overrides[get_auth_service] = _mock_auth_service
    app.dependency_overrides[get_pikpak_client] = lambda: mock_client

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        empty_preview = client.post(
            "/ui/tasks/import/preview",
            data={"links_text": "# comment only\n   \n"},
            headers=headers,
        )
        assert empty_preview.status_code == 200
        assert "清单中没有有效链接" in empty_preview.text

        empty_submit = client.post(
            "/ui/tasks/import",
            data={"links_text": "   "},
            headers=headers,
        )
        assert empty_submit.status_code == 200
        assert "清单中没有有效链接" in empty_submit.text

        immediate = client.post(
            "/ui/tasks/import",
            data={
                "links_text": "https://example.com/v1",
                "as_job": "false",
            },
            headers=headers,
        )
        assert immediate.status_code == 200
        assert "cloud-task-1" in immediate.text


def test_compress_invalid_format_level_and_file_source(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), enable_web=True)
    app.dependency_overrides[get_file_service] = _mock_file_service
    app.dependency_overrides[get_auth_service] = _mock_auth_service

    source_dir = tmp_path / "src_dir"
    source_dir.mkdir()
    regular_file = tmp_path / "not_a_dir.txt"
    regular_file.write_text("data", encoding="utf-8")

    headers = {"Origin": "http://127.0.0.1:8765"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        file_resp = client.post(
            "/ui/compress",
            data={"source_dir": str(regular_file), "fmt": "7z", "level": "5"},
            headers=headers,
        )
        assert file_resp.status_code == 200
        assert "源目录不存在或不是目录" in file_resp.text

        bad_fmt = client.post(
            "/ui/compress",
            data={"source_dir": str(source_dir), "fmt": "rar", "level": "5"},
            headers=headers,
        )
        assert bad_fmt.status_code == 200
        assert "不支持的压缩格式" in bad_fmt.text

        bad_level = client.post(
            "/ui/compress",
            data={"source_dir": str(source_dir), "fmt": "7z", "level": "10"},
            headers=headers,
        )
        assert bad_level.status_code == 200
        assert "压缩级别必须在 0-9 之间" in bad_level.text
