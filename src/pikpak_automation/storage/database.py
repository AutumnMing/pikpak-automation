"""异步数据库初始化与会话管理."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from .models import Base


class Database:
    """封装异步引擎, 会话工厂与建表."""

    def __init__(self, url: str) -> None:
        self.url = url
        self._is_file_sqlite = self._check_file_sqlite(url)
        self.engine: AsyncEngine = self._create_engine(url)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _check_file_sqlite(url: str) -> bool:
        parsed = make_url(url)
        return (
            parsed.get_backend_name() == "sqlite"
            and bool(parsed.database)
            and parsed.database != ":memory:"
        )

    @staticmethod
    def _create_engine(url: str) -> AsyncEngine:
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name() == "sqlite"
        if not is_sqlite:
            return create_async_engine(url)

        database = parsed.database
        is_file = bool(database) and database != ":memory:"
        if is_file and database is not None:
            Path(database).expanduser().parent.mkdir(parents=True, exist_ok=True)
            engine = create_async_engine(url, connect_args={"timeout": 5.0})
        else:
            engine = create_async_engine(
                url,
                poolclass=StaticPool,
                connect_args={"check_same_thread": False, "timeout": 5.0},
            )

        @event.listens_for(engine.sync_engine, "connect")
        def _configure_sqlite(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
                if is_file:
                    cursor.execute("PRAGMA synchronous=NORMAL")
            finally:
                cursor.close()

        return engine

    async def init(self) -> None:
        """创建所有表; 文件 SQLite 启用 WAL 并使用 BEGIN IMMEDIATE 避免并发建表竞争."""
        if not self._is_file_sqlite:
            async with self.engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await self._ensure_fts_table(conn)
            return

        async with self.engine.connect() as conn:
            autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await self._enable_wal(autocommit_conn)
            await autocommit_conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                await autocommit_conn.run_sync(Base.metadata.create_all)
                await self._ensure_sqlite_columns(autocommit_conn)
                await self._ensure_fts_table(autocommit_conn)
                await autocommit_conn.exec_driver_sql("COMMIT")
            except Exception:
                await autocommit_conn.exec_driver_sql("ROLLBACK")
                raise

    @staticmethod
    async def _ensure_sqlite_columns(autocommit_conn: Any) -> None:
        rows = (await autocommit_conn.exec_driver_sql("PRAGMA table_info(jobs)")).fetchall()
        columns = {row[1] for row in rows}
        if "next_run_at" not in columns:
            await autocommit_conn.exec_driver_sql(
                "ALTER TABLE jobs ADD COLUMN next_run_at DATETIME"
            )

    @staticmethod
    async def _ensure_fts_table(conn: Any) -> None:
        with suppress(OperationalError):
            await conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE IF NOT EXISTS cloud_files_fts "
                "USING fts5(profile UNINDEXED, id UNINDEXED, name, path, source_url, "
                "tokenize='unicode61')"
            )

    @staticmethod
    async def _enable_wal(autocommit_conn: Any) -> None:
        for attempt in range(5):
            try:
                current = (await autocommit_conn.exec_driver_sql("PRAGMA journal_mode")).scalar()
                if str(current).lower() != "wal":
                    await autocommit_conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                return
            except OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 4:
                    raise
                await asyncio.sleep(0.05 * (attempt + 1))

    async def dispose(self) -> None:
        """释放连接池."""
        await self.engine.dispose()

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """提供一个异步会话."""
        async with self.session_factory() as session:
            yield session
