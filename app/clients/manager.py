"""客户端生命周期管理器 + FastAPI 依赖注入入口。

- 由 lifespan 挂到 ``app.state.clients``，启动统一 ``connect``、关闭统一 ``close``；
- API / 仓储层只通过 ``Depends(get_mysql)`` 等拿到**连接池或客户端实例**，
  每个请求复用同一份资源，不会新建连接；
- 不做模块级全局单例：唯一入口是 ``app.state``，便于测试替换与多实例隔离。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Annotated

from elasticsearch import AsyncElasticsearch
from fastapi import Depends, Request
from qdrant_client import AsyncQdrantClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.clients.base import BaseAsyncClient
from app.clients.elasticsearch import ElasticsearchClient
from app.clients.embedding import EmbeddingClient
from app.clients.mysql import MySQLClient
from app.clients.qdrant import QdrantClientWrapper
from app.conf import AppConfig, get_app_config
from app.core import logger

__all__ = [
    "CLIENTS_STATE_KEY",
    "ClientConnectError",
    "ClientManager",
    "get_app_settings",
    "get_clients",
    "get_elasticsearch",
    "get_embeddings",
    "get_mysql",
    "get_mysql_sessionmaker",
    "get_qdrant",
]

CLIENTS_STATE_KEY = "clients"


class ClientConnectError(RuntimeError):
    """一个或多个客户端初始化 / 探活失败。"""

    def __init__(self, failures: dict[str, BaseException]) -> None:
        detail = "; ".join(f"{name}: {type(exc).__name__}: {exc}" for name, exc in failures.items())
        super().__init__(f"客户端初始化失败 -> {detail}")
        self.failures = failures


class ClientManager:
    """持有全部客户端，统一 connect / close。构造阶段不建连。"""

    def __init__(self, config: AppConfig | None = None, *, verify: bool = True) -> None:
        """``verify`` 决定 ``async with`` 进入时是否执行真实探活。"""
        self._config = config or get_app_config()
        self._verify = verify
        self.mysql = MySQLClient(self._config.mysql)
        self.qdrant = QdrantClientWrapper(self._config.qdrant)
        self.elasticsearch = ElasticsearchClient(self._config.elasticsearch)
        self.embedding = EmbeddingClient(self._config.embedding)

    @property
    def clients(self) -> tuple[BaseAsyncClient, ...]:
        return (self.mysql, self.qdrant, self.elasticsearch, self.embedding)

    async def connect(self, verify: bool = True) -> None:
        """并行初始化；任一失败则回滚已建资源再抛错，避免半开状态。

        ``verify=True`` 时额外执行 ping，启动即暴露不可用依赖。
        """
        started = time.perf_counter()

        failures = await self._gather(lambda c: c.connect())
        if failures:
            await self.close()
            raise ClientConnectError(failures)

        if verify:
            failures = await self._gather(lambda c: c.ping())
            if failures:
                await self.close()
                raise ClientConnectError(failures)

        logger.info(
            "客户端初始化完成 | 耗时 {}ms | verify={} | {}",
            int((time.perf_counter() - started) * 1000),
            verify,
            {c.name: c.is_connected for c in self.clients},
        )

    async def close(self) -> None:
        """并行关闭；单个失败只告警，不阻断其余资源释放。"""
        failures = await self._gather(lambda c: c.close())
        for name, exc in failures.items():
            logger.warning("关闭客户端失败 | name={} error={}", name, exc)
        logger.info("客户端已全部关闭")

    async def check_health(self) -> dict[str, str]:
        """逐客户端探活，返回 name -> ``"ok"`` / ``"error: <类型>: <原因>"``。

        与 :meth:`ping` 的区别：保留失败原因，供 ``/health`` 的 details 直接展示。
        """
        results = await asyncio.gather(*(c.ping() for c in self.clients), return_exceptions=True)
        details: dict[str, str] = {}
        for client, result in zip(self.clients, results, strict=True):
            if isinstance(result, BaseException):
                # gRPC/ES 的异常可能带多行堆栈摘要，只保留首行并截断，保证 /health 体可读
                reason = str(result).splitlines()[0][:200] if str(result) else ""
                details[client.name] = f"error: {type(result).__name__}: {reason}"
                logger.warning(
                    "客户端探活失败 | name={} error={}: {}",
                    client.name,
                    type(result).__name__,
                    reason,
                )
            else:
                details[client.name] = "ok"
        return details

    async def ping(self) -> dict[str, bool]:
        """健康检查用的布尔视图，不抛异常。"""
        details = await self.check_health()
        return {name: value == "ok" for name, value in details.items()}

    async def _gather(
        self, action: Callable[[BaseAsyncClient], Awaitable[None]]
    ) -> dict[str, BaseException]:
        """对所有客户端并行执行同一动作，按 name 收集异常。"""
        results = await asyncio.gather(*(action(c) for c in self.clients), return_exceptions=True)
        return {
            client.name: result
            for client, result in zip(self.clients, results, strict=True)
            if isinstance(result, BaseException)
        }

    async def __aenter__(self) -> ClientManager:
        await self.connect(verify=self._verify)
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


# --- FastAPI 依赖注入 ---------------------------------------------------------


def get_app_settings() -> AppConfig:
    """配置对象（lru_cache 懒加载单例，非客户端单例）。"""
    return get_app_config()


def get_clients(request: Request) -> ClientManager:
    """从 app.state 取管理器；未初始化说明 lifespan 没跑。"""
    manager = getattr(request.app.state, CLIENTS_STATE_KEY, None)
    if manager is None:
        raise RuntimeError(
            "ClientManager 未初始化：请在 FastAPI lifespan 启动阶段挂载 "
            f"app.state.{CLIENTS_STATE_KEY}"
        )
    return manager


def get_mysql(clients: Annotated[ClientManager, Depends(get_clients)]) -> AsyncEngine:
    """返回 MySQL 连接池（AsyncEngine），不是连接、也不新建 engine。"""
    return clients.mysql.engine


def get_mysql_sessionmaker(
    clients: Annotated[ClientManager, Depends(get_clients)],
) -> async_sessionmaker[AsyncSession]:
    return clients.mysql.sessionmaker


def get_qdrant(clients: Annotated[ClientManager, Depends(get_clients)]) -> AsyncQdrantClient:
    return clients.qdrant.client


def get_elasticsearch(
    clients: Annotated[ClientManager, Depends(get_clients)],
) -> AsyncElasticsearch:
    return clients.elasticsearch.client


def get_embeddings(
    clients: Annotated[ClientManager, Depends(get_clients)],
) -> EmbeddingClient:
    """Embedding 是带批量切分逻辑的封装，直接下发封装对象。"""
    return clients.embedding
