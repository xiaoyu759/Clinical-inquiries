"""MySQL 异步客户端：持有连接池与 sessionmaker，不暴露裸连接。

注意：使用 SQLAlchemy 2.0 异步引擎 + asyncmy 驱动，禁止在 async 上下文调用同步 DBAPI。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.clients.base import BaseAsyncClient, ClientNotConnectedError
from app.conf import MySQLConfig

__all__ = ["MySQLClient"]


class MySQLClient(BaseAsyncClient):
    name = "mysql"

    def __init__(self, config: MySQLConfig) -> None:
        super().__init__()
        self._config = config
        self._engine: AsyncEngine | None = None
        self._sessionmaker: async_sessionmaker[AsyncSession] | None = None

    @property
    def engine(self) -> AsyncEngine:
        """连接池。依赖注入层直接下发它，不要每次请求新建 engine。"""
        self._ensure_connected()
        if self._engine is None:  # 防御：connect() 失败时为 None
            raise ClientNotConnectedError(self.name)
        return self._engine

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        self._ensure_connected()
        if self._sessionmaker is None:
            raise ClientNotConnectedError(self.name)
        return self._sessionmaker

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """短事务上下文：正常退出提交，异常回滚。"""
        async with self.sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def _do_connect(self) -> None:
        self._engine = create_async_engine(
            self._config.sqlalchemy_url,
            echo=self._config.echo,
            pool_size=self._config.pool_size,
            max_overflow=self._config.max_overflow,
            pool_recycle=self._config.pool_recycle,
            pool_pre_ping=True,  # 取连接前探活，规避 MySQL 侧超时断连
        )
        self._sessionmaker = async_sessionmaker(
            self._engine,
            expire_on_commit=False,  # 提交后仍可读 ORM 对象属性
            class_=AsyncSession,
        )

    async def _do_close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
        self._engine = None
        self._sessionmaker = None

    async def ping(self) -> None:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
