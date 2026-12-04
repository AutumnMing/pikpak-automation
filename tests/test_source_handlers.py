"""source_fetch / source_sync 异步任务处理器单元测试."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from pikpak_automation.adapters.ytdlp import YtDlpEntry
from pikpak_automation.core.config import Settings, SiteConfig
from pikpak_automation.services.library_service import AddOutcome
from pikpak_automation.services.source_service import ResolvedSource, SourceFetchResult
from pikpak_automation.tasks import JobContext, JobKind, build_builtin_handlers


class SourceHandlersTests(unittest.IsolatedAsyncioTestCase):
    async def test_source_fetch_and_sync_handlers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "jobs.db"
            settings = Settings(
                database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
                ytdlp_sites={
                    "Pornhub": SiteConfig(
                        url_template="https://www.pornhub.com/model/{author}/videos",
                        root="/Pornhub",
                    )
                },
            )
            fake_result = SourceFetchResult(
                source=ResolvedSource(
                    site="Pornhub",
                    author="anastangel",
                    url="https://www.pornhub.com/model/anastangel/videos",
                    root="/Pornhub",
                    target_folder="/Pornhub/anastangel",
                    profile="myuyu",
                    limit=10,
                    max_submit=10,
                    submit_delay=0.0,
                ),
                entries=[YtDlpEntry("pornhub", "v1", "Demo", "https://pornhub.com/v1")],
                outcomes=[AddOutcome(url="https://pornhub.com/v1", status="added", task_id="t1")],
            )
            fake_service = MagicMock()
            fake_service.fetch_and_submit = AsyncMock(return_value=fake_result)
            fake_service.sync_creators = AsyncMock(return_value=[fake_result])

            handlers = build_builtin_handlers(
                settings,
                source_service_factory=lambda: fake_service,
            )
            self.assertIn(JobKind.SOURCE_FETCH.value, handlers)
            self.assertIn(JobKind.SOURCE_SYNC.value, handlers)

            progress_events: list[tuple[float, str | None]] = []

            async def _progress(p: float, msg: str | None) -> None:
                progress_events.append((p, msg))

            async def _not_cancelled() -> bool:
                return False

            ctx = JobContext("job-1", _progress, _not_cancelled)
            fetch_out = await handlers[JobKind.SOURCE_FETCH.value](
                {
                    "site_or_url": "pornhub",
                    "author": "anastangel",
                    "profile": "myuyu",
                    "limit": 10,
                },
                ctx,
            )
            self.assertEqual(fetch_out["summary"]["added"], 1)
            self.assertEqual(progress_events[-1][0], 1.0)
            fake_service.fetch_and_submit.assert_awaited_once()

            sync_out = await handlers[JobKind.SOURCE_SYNC.value](
                {"site": "pornhub", "profile": "myuyu"},
                ctx,
            )
            self.assertEqual(sync_out["creators"], 1)
            self.assertEqual(sync_out["summary"]["added"], 1)
            fake_service.sync_creators.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
