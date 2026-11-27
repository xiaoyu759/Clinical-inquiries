"""Elasticsearch 异步客户端：字段取值的全文检索底座。

使用 ``elasticsearch[async]`` 的 AsyncElasticsearch；索引名从 ``meta_config`` 读取。
"""

from __future__ import annotations

from elasticsearch import AsyncElasticsearch

from app.clients.base import BaseAsyncClient, ClientNotConnectedError
from app.conf import ElasticsearchConfig

__all__ = ["ElasticsearchClient"]


class ElasticsearchClient(BaseAsyncClient):
    name = "elasticsearch"

    def __init__(self, config: ElasticsearchConfig) -> None:
        super().__init__()
        self._config = config
        self._client: AsyncElasticsearch | None = None

    @property
    def client(self) -> AsyncElasticsearch:
        self._ensure_connected()
        if self._client is None:
            raise ClientNotConnectedError(self.name)
        return self._client

    async def _do_connect(self) -> None:
        # 同样惰性：构造不建连，第一次查询时才握手
        self._client = AsyncElasticsearch(
            hosts=self._config.hosts,
            basic_auth=self._config.effective_auth,
            request_timeout=self._config.timeout_seconds,
            max_retries=self._config.max_retries,
        )

    async def _do_close(self) -> None:
        if self._client is not None:
            await self._client.close()
        self._client = None

    async def ping(self) -> None:
        # 健康检查要快：不吃 max_retries（否则一个死节点要等 6s+），并收紧超时
        await self.client.options(
            max_retries=0,
            request_timeout=min(self._config.timeout_seconds, 5),
        ).info()
