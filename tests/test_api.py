"""最小 HTTP API 测试."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from pikpak_automation.api import create_app
from pikpak_automation.core.config import Settings

API_KEY = "test-api-key"
HEADERS = {"X-API-Key": API_KEY}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        db_path = Path(self.temp.name) / "api.db"
        settings = Settings(
            database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
            api_key=API_KEY,
        )
        self._context = TestClient(create_app(settings))
        self.client = self._context.__enter__()

    def tearDown(self):
        self._context.__exit__(None, None, None)
        self.temp.cleanup()

    def test_health_is_public(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_jobs_require_api_key(self):
        self.assertEqual(self.client.get("/api/v1/jobs").status_code, 401)
        response = self.client.get("/api/v1/jobs", headers={"X-API-Key": "wrong"})
        self.assertEqual(response.status_code, 401)

    def test_submit_get_list_cancel(self):
        response = self.client.post(
            "/api/v1/jobs",
            json={"kind": "upload", "payload": {"path": "a.txt"}},
            headers=HEADERS,
        )
        self.assertEqual(response.status_code, 202, response.text)
        job = response.json()
        job_id = job["id"]
        self.assertEqual(job["status"], "pending")
        self.assertEqual(job["progress"], 0.0)

        response = self.client.get(f"/api/v1/jobs/{job_id}", headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["kind"], "upload")

        response = self.client.get("/api/v1/jobs", headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["id"] for item in response.json()], [job_id])

        response = self.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"cancelled": True, "job_id": job_id})

        response = self.client.get(f"/api/v1/jobs/{job_id}", headers=HEADERS)
        self.assertEqual(response.json()["status"], "cancelled")

        # 已结束任务不能重复取消
        response = self.client.post(f"/api/v1/jobs/{job_id}/cancel", headers=HEADERS)
        self.assertEqual(response.status_code, 409)

    def test_list_filters(self):
        for kind, payload in (
            ("upload", {"path": "a.txt"}),
            ("download", {"file_id": "f1"}),
        ):
            self.client.post(
                "/api/v1/jobs",
                json={"kind": kind, "payload": payload},
                headers=HEADERS,
            )

        response = self.client.get(
            "/api/v1/jobs",
            params={"kind": "download"},
            headers=HEADERS,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["kind"] for item in response.json()], ["download"])

    def test_missing_job_returns_404(self):
        self.assertEqual(
            self.client.get("/api/v1/jobs/missing", headers=HEADERS).status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/v1/jobs/missing/cancel", headers=HEADERS).status_code,
            404,
        )

    def test_invalid_submit_returns_422(self):
        self.assertEqual(
            self.client.post(
                "/api/v1/jobs",
                json={"kind": "download", "payload": {}},
                headers=HEADERS,
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/jobs",
                json={"kind": "share", "payload": {}},
                headers=HEADERS,
            ).status_code,
            422,
        )

    def test_submit_catalog_sync_and_compress_jobs(self):
        sync_res = self.client.post(
            "/api/v1/jobs",
            json={"kind": "catalog_sync", "payload": {"target": "/202601"}},
            headers=HEADERS,
        )
        self.assertEqual(sync_res.status_code, 202, sync_res.text)
        self.assertEqual(sync_res.json()["kind"], "catalog_sync")

        comp_res = self.client.post(
            "/api/v1/jobs",
            json={"kind": "compress", "payload": {"source_dir": "D:/in"}},
            headers=HEADERS,
        )
        self.assertEqual(comp_res.status_code, 202, comp_res.text)
        self.assertEqual(comp_res.json()["kind"], "compress")

        bad_comp = self.client.post(
            "/api/v1/jobs",
            json={"kind": "compress", "payload": {"source_dir": "D:/in", "password": "123"}},
            headers=HEADERS,
        )
        self.assertEqual(bad_comp.status_code, 422)

    def test_catalog_endpoints(self):
        import asyncio
        from typing import cast

        from fastapi import FastAPI

        from pikpak_automation.storage import CatalogEntry

        repo = cast(FastAPI, self.client.app).state.catalog_repository
        asyncio.run(
            repo.upsert_files(
                [
                    CatalogEntry(
                        id="d1",
                        parent_id="",
                        path="/Pornhub",
                        name="Pornhub",
                        kind="folder",
                    ),
                    CatalogEntry(
                        id="f1",
                        parent_id="d1",
                        path="/Pornhub/a.mp4",
                        name="a.mp4",
                        kind="file",
                        size_bytes=1024,
                        hash="h1",
                        source_type="url",
                        source_url="https://example.com/1",
                        raw_data={"id": "f1", "extra": "v"},
                    ),
                ]
            )
        )

        search_res = self.client.get(
            "/api/v1/catalog/search",
            params={"q": "a.mp4", "source_type": "url"},
            headers=HEADERS,
        )
        self.assertEqual(search_res.status_code, 200)
        self.assertEqual(len(search_res.json()), 1)

        tree_res = self.client.get("/api/v1/catalog/tree", headers=HEADERS)
        self.assertEqual(tree_res.status_code, 200)
        self.assertEqual(tree_res.json()[0]["children"][0]["id"], "f1")

        check_res = self.client.get(
            "/api/v1/catalog/check-url",
            params={"url": "https://example.com/1"},
            headers=HEADERS,
        )
        self.assertEqual(check_res.status_code, 200)
        self.assertTrue(check_res.json()["exists"])

        file_res = self.client.get(
            "/api/v1/catalog/files/f1",
            params={"raw": "true"},
            headers=HEADERS,
        )
        self.assertEqual(file_res.status_code, 200)
        self.assertEqual(file_res.json()["raw_data"]["extra"], "v")

        stats_res = self.client.get("/api/v1/catalog/stats", headers=HEADERS)
        self.assertEqual(stats_res.status_code, 200)
        self.assertEqual(stats_res.json()["by_source_type"], {"url": 1})


class ApiWithoutKeyTests(unittest.TestCase):
    def test_protected_routes_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "api.db"
            settings = Settings(database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}")
            with TestClient(create_app(settings)) as client:
                response = client.get("/api/v1/jobs", headers={"X-API-Key": "anything"})
                self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
