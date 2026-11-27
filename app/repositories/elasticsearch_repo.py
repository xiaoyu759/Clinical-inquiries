"""Elasticsearch 仓储：字段取值的全文检索。

第三路召回把「用户口述的取值」对齐到「数仓里的真实取值」——例如用户说
「心内科」，索引里可能存的是「心血管内科」，需要靠全文检索召回并给出候选。

DSL 构造集中在 :func:`build_values_query`，纯函数、可离线断言；查询本身不拼接
任何字符串，全部走结构化 JSON。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from elasticsearch import AsyncElasticsearch

from app.agent.state import RecalledValue
from app.conf import MetaConfig, get_meta_config
from app.core import logger
from app.repositories.base import BaseRepository, RetrievalError, chunked

__all__ = [
    "VALUES_INDEX_MAPPING",
    "VALUES_INDEX_SETTINGS",
    "ElasticsearchRepository",
    "build_values_query",
    "values_doc_id",
]

_MAX_LIMIT = 100
_SOURCE_FIELDS = ("field", "value", "alias")

#: ``meta_values`` 索引映射（契约的唯一定义处）。
#:
#: - ``field`` 用 keyword：过滤时按字段名精确匹配，不需要分词；
#: - ``value`` 用 text + keyword 子字段：text 供中文分词召回，keyword 供精确去重/聚合；
#: - ``alias`` 用 text：别名是一串同义词，分词后命中率更高；
#: - ``table`` 用 keyword：留作「按表缩小取值范围」的过滤维度。
VALUES_INDEX_MAPPING: dict[str, Any] = {
    "properties": {
        "field": {"type": "keyword"},
        "value": {
            "type": "text",
            "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
        },
        "alias": {"type": "text"},
        "table": {"type": "keyword"},
    }
}

#: 元数据索引是小索引，单分片零副本足够；副本会导致单机 ES 一直 yellow。
VALUES_INDEX_SETTINGS: dict[str, Any] = {"number_of_shards": 1, "number_of_replicas": 0}

#: 文档 ID 的命名空间：固定值保证「同一字段同一取值」在多次重建后 ID 不变
_VALUES_ID_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")


def values_doc_id(field_name: str, value: str) -> str:
    """确定性文档 ID。重建知识库时同一行会覆盖而非重复，天然幂等。"""
    return str(uuid.uuid5(_VALUES_ID_NAMESPACE, f"{field_name}\x00{value}"))


def _is_ascii(text: str) -> bool:
    return text.isascii()


def build_values_query(
    field_name: str | None,
    keyword: str,
    limit: int,
) -> dict[str, Any]:
    """构造取值召回 DSL。

    - ``match_phrase`` 权重最高：完整命中「心血管内科」这类连续词；
    - ``multi_match`` 覆盖 value 与别名（用户可能说旧科室名）；
    - 纯英文关键字追加 ``fuzziness=AUTO``，中文按字符切分后改用
      ``minimum_should_match`` 控制召回率——对中文开 fuzziness 会把整库都召回。
    """
    top_k = max(1, min(int(limit), _MAX_LIMIT))

    should: list[dict[str, Any]] = [
        {"match_phrase": {"value": {"query": keyword, "boost": 5}}},
        {
            "multi_match": {
                "query": keyword,
                "fields": ["value^3", "alias^2"],
                "operator": "and",
                "boost": 2,
            }
        },
    ]
    if _is_ascii(keyword):
        should.append({"match": {"value": {"query": keyword, "fuzziness": "AUTO"}}})
    else:
        should.append({"match": {"value": {"query": keyword, "minimum_should_match": "60%"}}})

    bool_query: dict[str, Any] = {
        "should": should,
        "minimum_should_match": 1,
    }
    if field_name:
        # 用 match 而不是 term：索引里 field 字段可能是 text 也可能是 keyword
        bool_query["filter"] = [{"match": {"field": field_name}}]

    return {
        "size": top_k,
        "query": {"bool": bool_query},
        "_source": list(_SOURCE_FIELDS),
    }


class ElasticsearchRepository(BaseRepository[AsyncElasticsearch]):
    """三路召回中的取值召回。"""

    name = "elasticsearch"

    def __init__(
        self,
        client: AsyncElasticsearch,
        *,
        meta: MetaConfig | None = None,
        index: str | None = None,
    ) -> None:
        super().__init__(client)
        self._meta = meta or get_meta_config()
        self._index = index or self._meta.collections.elasticsearch.values

    @property
    def index(self) -> str:
        return self._index

    async def search_values(
        self,
        field_name: str | None,
        keyword: str,
        limit: int,
    ) -> list[RecalledValue]:
        """按字段名 + 关键词召回真实取值，供节点 4 ``recall_values`` 使用。

        ``field_name`` 传 ``None`` 时不限制字段（用户只说了取值、没说落在哪个字段）。
        """
        text = (keyword or "").strip()
        if not text:
            return []

        body = build_values_query(field_name, text, limit)
        try:
            response = await self._client.search(
                index=self._index,
                query=body["query"],
                size=body["size"],
                source=body["_source"],
            )
        except Exception as exc:
            logger.warning("ES 取值检索失败 | index={} error={}", self._index, exc)
            raise RetrievalError(f"ES 取值检索失败({self._index}): {exc}") from exc

        hits = response["hits"]["hits"]
        values: list[RecalledValue] = []
        for hit in hits:
            source = hit.get("_source") or {}
            value = str(source.get("value") or "").strip()
            if not value:
                continue
            values.append(
                RecalledValue(
                    field=str(source.get("field") or field_name or ""),
                    value=value,
                    alias=str(source.get("alias") or ""),
                    score=float(hit.get("_score") or 0.0),
                )
            )
        logger.debug("取值召回完成 | index={} keyword={} hits={}", self._index, text, len(values))
        return values

    # --- 知识库写入（仅 app/services/meta_kb 调用，运行时不走这些方法） ---

    async def index_exists(self) -> bool:
        try:
            return bool(await self._client.indices.exists(index=self._index))
        except Exception as exc:
            logger.warning("ES 查询索引是否存在失败 | index={} error={}", self._index, exc)
            raise RetrievalError(f"ES 查询索引失败({self._index}): {exc}") from exc

    async def ensure_index(self, *, recreate: bool = False) -> bool:
        """确保索引存在且映射正确；``recreate=True`` 时删除重建。

        返回 ``True`` 表示本次真的建了索引。**映射只能在建索引时定型**，
        所以改了 :data:`VALUES_INDEX_MAPPING` 就必须 ``--recreate``，
        否则老索引继续按旧映射解析，新字段会变成 dynamic mapping 被当成 text。
        """
        exists = await self.index_exists()
        if exists and not recreate:
            logger.info("复用已有索引 | index={}", self._index)
            return False
        try:
            if exists:
                await self._client.indices.delete(index=self._index, ignore_unavailable=True)
                logger.info("已删除旧索引 | index={}", self._index)
            await self._client.indices.create(
                index=self._index,
                mappings=VALUES_INDEX_MAPPING,
                settings=VALUES_INDEX_SETTINGS,
            )
        except Exception as exc:
            logger.error("ES 建索引失败 | index={} error={}", self._index, exc)
            raise RetrievalError(f"ES 建索引失败({self._index}): {exc}") from exc
        logger.info("索引已就绪 | index={}", self._index)
        return True

    async def bulk_index(
        self,
        docs: Sequence[Mapping[str, Any]],
        *,
        chunk_size: int = 100,
        refresh: bool = True,
    ) -> tuple[int, int]:
        """批量写入文档，返回 ``(成功条数, 失败条数)``。

        文档 ID 由 :func:`values_doc_id` 生成，因此重复执行是覆盖而非追加；
        ``refresh=True`` 让随后的 :meth:`count` 立刻看到数据（否则要等 1s 刷新周期，
        构建脚本会误报「写入 0 条」）。
        """
        if not docs:
            return 0, 0

        succeeded = failed = 0
        for batch in chunked([dict(doc) for doc in docs], chunk_size):
            operations: list[dict[str, Any]] = []
            for doc in batch:
                doc_id = values_doc_id(str(doc.get("field") or ""), str(doc.get("value") or ""))
                operations.append({"index": {"_index": self._index, "_id": doc_id}})
                operations.append(doc)
            try:
                response = await self._client.bulk(operations=operations)
            except Exception as exc:
                logger.error(
                    "ES 批量写入失败 | index={} docs={} error={}", self._index, len(batch), exc
                )
                raise RetrievalError(f"ES 批量写入失败({self._index}): {exc}") from exc

            items = response.get("items") or []
            batch_failed = sum(1 for item in items if (item.get("index") or {}).get("error"))
            succeeded += len(batch) - batch_failed
            failed += batch_failed
            logger.debug(
                "ES 写入一批 | index={} docs={} failed={}", self._index, len(batch), batch_failed
            )

        if refresh:
            await self.refresh()

        if failed:
            logger.warning("ES 部分文档写入失败 | index={} failed={}", self._index, failed)
        return succeeded, failed

    async def refresh(self) -> None:
        """立即刷新索引，让随后的 ``count()``/查询看到刚写入的数据。

        刷新失败只告警不抛：数据已经写进去了，等 ES 自己的刷新周期也会可见，
        不该因为一次 refresh 失败就让整次构建回滚。
        """
        try:
            await self._client.indices.refresh(index=self._index)
        except Exception as exc:
            logger.warning("ES 刷新索引失败 | index={} error={}", self._index, exc)

    async def count(self) -> int:
        try:
            response = await self._client.count(index=self._index)
        except Exception as exc:
            raise RetrievalError(f"ES 计数失败({self._index}): {exc}") from exc
        return int(response.get("count", 0) or 0)
