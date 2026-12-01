"""Web UI 作者库页面(/library)测试."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pikpak_automation.api import create_app
from pikpak_automation.core.config import Settings
from pikpak_automation.storage import CatalogEntry


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'lib.db'}",
        data_dir=tmp_path / "data",
        api_key="k",
        library_roots=["/Pornhub"],
    )


def _file(fid: str, parent: str, path: str, size: int) -> CatalogEntry:
    return CatalogEntry(
        id=fid,
        parent_id=parent,
        path=path,
        name=path.rsplit("/", 1)[-1],
        kind="file",
        size_bytes=size,
    )


def test_library_page_lists_authors_and_searches(tmp_path: Path) -> None:
    app = create_app(_settings(tmp_path), enable_web=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        import asyncio

        entries = [
            _file("1", "m1", "/Pornhub/model-a/v1.mp4", 3000),
            _file("2", "m1", "/Pornhub/model-a/v2.mp4", 1000),
            _file("3", "m2", "/Pornhub/model-b/clip.mp4", 500),
            _file("4", "y", "/YouTube/up/other.mp4", 100),
        ]
        asyncio.run(app.state.catalog_repository.upsert_files(entries))

        resp = client.get("/library")  # 默认取 library_roots[0]
        assert resp.status_code == 200
        assert "model-a" in resp.text and "model-b" in resp.text
        assert "YouTube" not in resp.text.split("<table>")[1]
        assert resp.text.index("model-a") < resp.text.index("model-b")  # 默认按大小降序

        by_name = client.get("/library?root=/Pornhub&sort=name")
        assert by_name.status_code == 200

        found = client.get("/library?root=/Pornhub/model-a&q=v2")
        assert found.status_code == 200
        assert "/Pornhub/model-a/v2.mp4" in found.text

        scoped = client.get("/library?root=/Pornhub/model-b&q=v2")
        assert "/Pornhub/model-a/v2.mp4" not in scoped.text

        bad_sort = client.get("/library?root=/YouTube&sort=bogus")
        assert bad_sort.status_code == 200
        assert "up" in bad_sort.text

        nav = client.get("/jobs")
        assert 'href="/library"' in nav.text
