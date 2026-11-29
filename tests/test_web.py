"""本机 Web UI 路由与安全中间件测试."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from pikpak_automation.api import create_app
from pikpak_automation.core.config import Settings
from pikpak_automation.web.dependencies import get_auth_service, get_file_service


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
