"""Qdrant 异步客户端：字段 / 指标两路语义召回的底座。

只负责连接与探活；collection 名从 ``meta_config`` 读取，不在此硬编码。
"""

from __future__ import annotations

from qdrant_client import AsyncQdrantClient

from app.clients.base import BaseAsyncClient, ClientNotConnectedError
from app.conf import QdrantConfig

__all__ = ["QdrantClientWrapper"]


class QdrantClientWrapper(BaseAsyncClient):
    name = "qdrant"

    def __init__(self, config: QdrantConfig) -> None:
        super().__init__()
        self._config = config
        self._client: AsyncQdrantClient | None = None

    @property
    def client(self) -> AsyncQdrantClient:
        self._ensure_connected()
        if self._client is None:
            raise ClientNotConnectedError(self.name)
        return self._client

    async def _do_connect(self) -> None:
        # 构造是惰性的：此处不发起网络请求，真正连接发生在首次调用时
        self._client = AsyncQdrantClient(
            host=self._config.host,
            port=self._config.http_port,
            grpc_port=self._config.grpc_port,
            prefer_grpc=self._config.prefer_grpc,
            api_key=self._config.effective_api_key,
            timeout=self._config.timeout_seconds,
            # 构造期不做版本探测：避免 connect() 时隐式发请求，也省掉兼容性告警
            check_compatibility=False,
        )

    async def _do_close(self) -> None:
        if self._client is not None:
            await self._client.close()
        self._client = None

    async def ping(self) -> None:
        await self.client.get_collections()
