"""Embedding 客户端：TEI（Text Embeddings Inference）HTTP 调用，带批量切分与维度校验。

只做「文本 -> 向量」的传输层封装；不负责 Qdrant 写入，也不缓存向量。
"""

from __future__ import annotations

from collections.abc import Sequence

import httpx

from app.clients.base import BaseAsyncClient, ClientError, ClientNotConnectedError
from app.conf import EmbeddingConfig

__all__ = ["EmbeddingClient"]

EMBED_PATH = "/embed"
HEALTH_PATH = "/health"


class EmbeddingClient(BaseAsyncClient):
    name = "embedding"

    def __init__(
        self,
        config: EmbeddingConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """``transport`` 仅用于测试注入 MockTransport，生产保持 None。"""
        super().__init__()
        self._config = config
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def client(self) -> httpx.AsyncClient:
        self._ensure_connected()
        if self._client is None:
            raise ClientNotConnectedError(self.name)
        return self._client

    async def _do_connect(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self._config.base_url,
            timeout=self._config.timeout_seconds,
            transport=self._transport,
        )

    async def _do_close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
        self._client = None

    async def ping(self) -> None:
        response = await self.client.get(HEALTH_PATH)
        response.raise_for_status()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """按 ``embedding.batch_size`` 分批请求，返回顺序与入参一致。"""
        if not texts:
            return []

        batch_size = max(1, self._config.batch_size)
        expected_dim = self._config.dimension
        vectors: list[list[float]] = []

        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            response = await self.client.post(EMBED_PATH, json={"inputs": batch, "truncate": True})
            response.raise_for_status()
            payload = response.json()

            if not isinstance(payload, list) or len(payload) != len(batch):
                raise ClientError(
                    f"Embedding 返回条数与入参不符: 期望 {len(batch)}，实际 "
                    f"{len(payload) if isinstance(payload, list) else type(payload).__name__}"
                )
            for vector in payload:
                if not isinstance(vector, list) or len(vector) != expected_dim:
                    raise ClientError(
                        f"Embedding 维度与配置不一致: 期望 {expected_dim}，"
                        f"实际 {len(vector) if isinstance(vector, list) else '非数组'}"
                    )
            vectors.extend(payload)

        return vectors

    async def embed_one(self, text: str) -> list[float]:
        vectors = await self.embed([text])
        return vectors[0]
