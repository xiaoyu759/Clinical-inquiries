"""Qdrant 仓储：字段 / 指标两路语义召回。

两点必须注意：

1. ``AsyncQdrantClient`` 在 1.20 已**移除** ``search()``，只能用 ``query_points()``；
   写 ``search()`` 在静态检查阶段不会报错，但运行时是 ``AttributeError``。
2. collection 名从 ``meta_config.collections.qdrant`` 读取，不硬编码；payload 字段
   做了兼容映射（``column``/``column_name`` 等），因为知识库构建脚本可能来自不同版本。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from app.agent.state import RecalledField, RecalledMetric
from app.conf import MetaConfig, get_app_config, get_meta_config
from app.core import logger
from app.repositories.base import BaseRepository, RetrievalError

__all__ = ["QdrantRepository"]

_MAX_LIMIT = 100
_DEFAULT_PAYLOAD_INDEX = ("table",)


def _first_str(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


class QdrantRepository(BaseRepository[AsyncQdrantClient]):
    """三路召回中的两路（字段、指标）。"""

    name = "qdrant"

    def __init__(
        self,
        client: AsyncQdrantClient,
        *,
        meta: MetaConfig | None = None,
        score_threshold: float | None = None,
    ) -> None:
        super().__init__(client)
        self._meta = meta or get_meta_config()
        cfg = get_app_config()
        self._fields_collection = self._meta.collections.qdrant.fields
        self._metrics_collection = self._meta.collections.qdrant.metrics
        self._score_threshold = (
            cfg.retrieval.score_threshold if score_threshold is None else score_threshold
        )

    @property
    def fields_collection(self) -> str:
        return self._fields_collection

    @property
    def metrics_collection(self) -> str:
        return self._metrics_collection

    async def search_fields(
        self,
        vector: Sequence[float],
        limit: int,
        *,
        score_threshold: float | None = None,
    ) -> list[RecalledField]:
        """字段语义召回，供节点 2 ``recall_fields`` 使用。"""
        points = await self._query(
            self._fields_collection,
            vector,
            limit,
            score_threshold,
        )
        fields: list[RecalledField] = []
        for point in points:
            payload = point.get("payload") or {}
            column = _first_str(payload, "column", "column_name", "field")
            if not column:
                # 没有列名的召回项进不了 schema 上下文，直接丢弃
                logger.debug("字段召回项缺少 column，已忽略 | payload={}", payload)
                continue
            fields.append(
                RecalledField(
                    table=_first_str(payload, "table", "table_name"),
                    column=column,
                    data_type=_first_str(payload, "data_type", "type"),
                    description=_first_str(payload, "description", "comment"),
                    score=point["score"],
                )
            )
        logger.debug("字段召回完成 | collection={} hits={}", self._fields_collection, len(fields))
        return fields

    async def search_metrics(
        self,
        vector: Sequence[float],
        limit: int,
        *,
        score_threshold: float | None = None,
    ) -> list[RecalledMetric]:
        """指标语义召回，供节点 3 ``recall_metrics`` 使用。"""
        points = await self._query(
            self._metrics_collection,
            vector,
            limit,
            score_threshold,
        )
        metrics: list[RecalledMetric] = []
        for point in points:
            payload = point.get("payload") or {}
            name = _first_str(payload, "name", "metric_name")
            if not name:
                logger.debug("指标召回项缺少 name，已忽略 | payload={}", payload)
                continue
            metrics.append(
                RecalledMetric(
                    name=name,
                    expression=_first_str(payload, "expression", "formula"),
                    caliber=_first_str(payload, "caliber", "calibre", "definition"),
                    unit=_first_str(payload, "unit"),
                    table=_first_str(payload, "table", "table_name"),
                    score=point["score"],
                )
            )
        logger.debug("指标召回完成 | collection={} hits={}", self._metrics_collection, len(metrics))
        return metrics

    # --- 知识库写入（仅 app/services/meta_kb 调用，运行时不走这些方法） ---

    async def collection_exists(self, collection: str) -> bool:
        try:
            return bool(await self._client.collection_exists(collection_name=collection))
        except Exception as exc:
            logger.warning("Qdrant 查询集合是否存在失败 | collection={} error={}", collection, exc)
            raise RetrievalError(f"Qdrant 查询集合失败({collection}): {exc}") from exc

    async def ensure_collection(
        self,
        collection: str,
        dimension: int,
        *,
        recreate: bool = False,
        payload_index: Sequence[str] = _DEFAULT_PAYLOAD_INDEX,
    ) -> bool:
        """确保集合存在且维度正确；``recreate=True`` 时先删再建。

        返回 ``True`` 表示本次真的建了集合（新建或重建），``False`` 表示复用已有集合。

        维度必须与 ``embedding.dimension`` 一致：Qdrant 的向量维度是**建集合时固定**
        的，写错维度不是「查询变差」，而是每次 upsert 都被服务端拒绝。
        """
        if dimension <= 0:
            raise RetrievalError(f"集合 {collection} 的向量维度非法: {dimension}")

        exists = await self.collection_exists(collection)
        if exists and not recreate:
            await self._assert_dimension(collection, dimension)
            logger.info("复用已有集合 | collection={} dimension={}", collection, dimension)
            return False

        try:
            if exists:
                await self._client.delete_collection(collection_name=collection)
                logger.info("已删除旧集合 | collection={}", collection)
            await self._client.create_collection(
                collection_name=collection,
                vectors_config=VectorParams(size=dimension, distance=Distance.COSINE),
            )
            for field in payload_index:
                # payload 索引让「按 table 过滤」不必全量扫描；建集合时顺手建，失败不致命
                try:
                    await self._client.create_payload_index(
                        collection_name=collection, field_name=field, field_schema="keyword"
                    )
                except Exception as exc:
                    logger.warning(
                        "payload 索引创建失败（不影响检索，仅影响过滤性能） | "
                        "collection={} field={} error={}",
                        collection,
                        field,
                        exc,
                    )
        except Exception as exc:
            logger.error("Qdrant 建集合失败 | collection={} error={}", collection, exc)
            raise RetrievalError(f"Qdrant 建集合失败({collection}): {exc}") from exc

        logger.info("集合已就绪 | collection={} dimension={}", collection, dimension)
        return True

    async def _assert_dimension(self, collection: str, dimension: int) -> None:
        """复用集合前校验维度。

        向量维度是建集合时固定的：如果 ``embedding.dimension`` 改了却没重建，
        upsert 会被服务端逐条拒绝——错误信息藏在批量响应里，很不好排查，
        所以这里提前拦一道。
        """
        try:
            info = await self._client.get_collection(collection_name=collection)
        except Exception as exc:
            logger.debug("读取集合配置失败，跳过维度校验 | collection={} error={}", collection, exc)
            return

        params = getattr(getattr(info, "config", None), "params", None)
        vectors = getattr(params, "vectors", None)
        if isinstance(vectors, dict):
            size = vectors.get("size")
        else:
            size = getattr(vectors, "size", None)
        if isinstance(size, int) and size != dimension:
            raise RetrievalError(
                f"集合 {collection} 现有向量维度 {size} 与 embedding.dimension "
                f"{dimension} 不一致；请用 --recreate 重建集合，或修正配置"
            )

    async def upsert_points(
        self,
        collection: str,
        points: Sequence[Mapping[str, Any]],
        *,
        wait: bool = True,
    ) -> int:
        """写入一批点，``points`` 每项为 ``{"id", "vector", "payload"}``。

        批量切分由调用方（:class:`app.services.meta_kb.MetaKBBuilder`）负责，
        这里只管一次网络往返——这样「每 100 条一批」的语义在服务层可观测、可测。
        """
        if not points:
            return 0
        structs: list[PointStruct] = []
        for point in points:
            vector = point.get("vector")
            if not vector:
                raise RetrievalError(f"写入 {collection} 的点缺少 vector")
            structs.append(
                PointStruct(
                    id=point["id"],
                    vector=list(vector),
                    payload=dict(point.get("payload") or {}),
                )
            )
        try:
            await self._client.upsert(collection_name=collection, points=structs, wait=wait)
        except Exception as exc:
            logger.error("Qdrant 写入失败 | collection={} points={}", collection, len(structs))
            raise RetrievalError(f"Qdrant 写入失败({collection}): {exc}") from exc
        logger.debug("Qdrant 写入一批 | collection={} points={}", collection, len(structs))
        return len(structs)

    async def count_points(self, collection: str) -> int:
        """精确计数，供构建脚本校验「写进去的条数 == 期望条数」。"""
        try:
            result = await self._client.count(collection_name=collection, exact=True)
        except Exception as exc:
            raise RetrievalError(f"Qdrant 计数失败({collection}): {exc}") from exc
        return int(getattr(result, "count", 0) or 0)

    async def _query(
        self,
        collection: str,
        vector: Sequence[float],
        limit: int,
        score_threshold: float | None,
    ) -> list[dict[str, Any]]:
        if not vector:
            raise RetrievalError("查询向量为空，无法检索")
        top_k = max(1, min(int(limit), _MAX_LIMIT))
        threshold = self._score_threshold if score_threshold is None else score_threshold

        try:
            response = await self._client.query_points(
                collection_name=collection,
                query=list(vector),
                limit=top_k,
                with_payload=True,
                with_vectors=False,
                score_threshold=threshold,
            )
        except Exception as exc:
            logger.warning("Qdrant 检索失败 | collection={} error={}", collection, exc)
            raise RetrievalError(f"Qdrant 检索失败({collection}): {exc}") from exc

        points = getattr(response, "points", None)
        if points is None:  # 兼容直接返回列表的旧版本
            points = response
        return [
            {
                "payload": getattr(point, "payload", None) or {},
                "score": float(getattr(point, "score", 0.0) or 0.0),
            }
            for point in points
        ]
