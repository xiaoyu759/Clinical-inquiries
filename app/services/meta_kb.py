"""元数据知识库构建服务。

把 MySQL 里的权威元数据搬进两个检索索引，是「三路召回有东西可召回」的前提：

```
meta_field   --embed--> Qdrant meta_fields   （payload: table/column/data_type/description）
meta_metric  --embed--> Qdrant meta_metrics  （payload: name/expression/caliber/unit/table）
meta_value   ---------> Elasticsearch meta_values（doc: field/value/alias/table）
```

四个设计决定：

1. **payload 契约只在本文件定义**。``app/repositories`` 里的 tolerant 映射（
   ``column``/``column_name`` 兼容）是给「历史索引」留的余量，新写入一律用本文件
   定义的键，避免契约随实现漂移。
2. **点 ID / 文档 ID 都是确定性的**（``uuid5`` 自然键）。同一行数据重复构建会覆盖
   同一个点，因此 ``--no-recreate`` 也是幂等的，不会出现重复条目。
3. **每 ``batch_size`` 条做一次「embedding + upsert」**，而不是先算全量向量再写。
   元数据规模不大，但一次 3 万条全量向量在内存里是 3 万 × 1024 × 4B ≈ 120MB，
   没有理由这么干；分批还让进度日志能反映真实推进。
4. **口径是硬门槛**。``metric_rules.require_caliber=True`` 时，没有口径的指标不入库
   ——没有口径的指标一旦被生成 SQL，等于让模型按字面猜业务含义，比召回不到更危险。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.conf import MetaConfig, get_app_config, get_meta_config
from app.core import logger
from app.models import assert_schema_matches_config, split_aliases
from app.repositories import (
    ElasticsearchRepository,
    MySQLRepository,
    QdrantRepository,
    chunked,
)

__all__ = [
    "KBBuildError",
    "KBBuildReport",
    "KBDocuments",
    "MetaKBBuilder",
    "field_payload",
    "field_text",
    "metric_payload",
    "metric_text",
    "value_document",
]

#: 点 ID 命名空间：固定常量，保证同一自然键在任意机器上生成同一 ID
_POINT_NAMESPACE = uuid.UUID("a3f1c2d4-5e6b-4f7a-8c9d-0e1f2a3b4c5d")


class KBBuildError(RuntimeError):
    """构建过程中的不可恢复错误（向量条数不符、维度不符等）。"""


class Embedder(Protocol):
    """只依赖 ``embed()``，不绑定具体客户端实现，便于测试注入假件。"""

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def field_point_id(row: Mapping[str, Any]) -> str:
    key = f"{row.get('table_name') or ''}.{row.get('column_name') or ''}"
    return str(uuid.uuid5(_POINT_NAMESPACE, f"field:{key}"))


def metric_point_id(row: Mapping[str, Any]) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"metric:{row.get('metric_name') or ''}"))


def _clean(row: Mapping[str, Any], key: str) -> str:
    value = row.get(key)
    return str(value).strip() if value is not None else ""


# --- 文档构造（纯函数，可离线断言） -------------------------------------------


def field_text(row: Mapping[str, Any]) -> str:
    """字段的 embedding 文本：``表.列 中文描述 别名...``。

    刻意**不含** ``data_type``：``varchar(64)`` 这种类型串没有语义信息，
    混进去只会稀释「科室名称」这类关键描述的权重。
    """
    table = _clean(row, "table_name")
    column = _clean(row, "column_name")
    qualified = f"{table}.{column}" if table else column
    parts = [qualified, _clean(row, "description"), " ".join(split_aliases(_clean(row, "aliases")))]
    return " ".join(part for part in parts if part)


def metric_text(row: Mapping[str, Any]) -> str:
    """指标的 embedding 文本：``指标名 别名... 口径 单位``。

    刻意**不含** ``expression``：``COUNT(DISTINCT visit_id)`` 里的 SQL 符号
    对中文语义向量是噪声，表达式只进 payload 供生成 SQL 时使用。
    """
    parts = [
        _clean(row, "metric_name"),
        " ".join(split_aliases(_clean(row, "aliases"))),
        _clean(row, "caliber"),
        _clean(row, "unit"),
    ]
    return " ".join(part for part in parts if part)


def field_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Qdrant ``meta_fields`` 的 payload，与 :mod:`app.repositories.qdrant_repo` 读取键一致。"""
    return {
        "table": _clean(row, "table_name"),
        "column": _clean(row, "column_name"),
        "data_type": _clean(row, "data_type"),
        "description": _clean(row, "description"),
        "aliases": split_aliases(_clean(row, "aliases")),
        "is_dimension": bool(row.get("is_dimension")),
        "source_id": row.get("id"),
    }


def metric_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    """Qdrant ``meta_metrics`` 的 payload。"""
    return {
        "name": _clean(row, "metric_name"),
        "expression": _clean(row, "expression"),
        "caliber": _clean(row, "caliber"),
        "unit": _clean(row, "unit"),
        "table": _clean(row, "table_name"),
        "aliases": split_aliases(_clean(row, "aliases")),
        "source_id": row.get("id"),
    }


def value_document(row: Mapping[str, Any]) -> dict[str, Any]:
    """ES ``meta_values`` 的文档，与 :data:`VALUES_INDEX_MAPPING` 的字段一一对应。

    ``alias`` 用空格把多个别名拼成一段文本：ES 的 text 字段会分词，
    空格分隔既保留每个别名的独立性，又让 ``minimum_should_match`` 生效。
    """
    return {
        "field": _clean(row, "field_name"),
        "value": _clean(row, "field_value"),
        "alias": " ".join(split_aliases(_clean(row, "aliases"))),
        "table": _clean(row, "table_name"),
    }


# --- 结果对象 ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KBDocuments:
    """从 MySQL 读出的、已过滤好的待写入数据。"""

    fields: list[dict[str, Any]] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    values: list[dict[str, Any]] = field(default_factory=list)
    skipped_fields: int = 0
    skipped_metrics: int = 0
    skipped_values: int = 0

    @property
    def total(self) -> int:
        return len(self.fields) + len(self.metrics) + len(self.values)


@dataclass(frozen=True, slots=True)
class KBBuildReport:
    """构建结果；``verified`` 为 False 表示写入条数与索引实际条数不符。"""

    fields: int = 0
    metrics: int = 0
    values: int = 0
    field_batches: int = 0
    metric_batches: int = 0
    value_batches: int = 0
    recreated: bool = False
    index_fields: int = 0
    index_metrics: int = 0
    index_values: int = 0

    @property
    def verified(self) -> bool:
        return (
            self.fields == self.index_fields
            and self.metrics == self.index_metrics
            and self.values == self.index_values
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "fields": self.fields,
            "metrics": self.metrics,
            "values": self.values,
            "field_batches": self.field_batches,
            "metric_batches": self.metric_batches,
            "value_batches": self.value_batches,
            "recreated": self.recreated,
            "qdrant_fields": self.index_fields,
            "qdrant_metrics": self.index_metrics,
            "es_values": self.index_values,
            "verified": self.verified,
        }


# --- 构建器 ------------------------------------------------------------------


class MetaKBBuilder:
    """把元数据搬进 Qdrant / Elasticsearch 的服务对象。

    依赖全部由外部注入（MySQL 仓储 + 两套检索仓储 + embedding 客户端），
    自身不建连、不读配置里的凭据，因此可以在测试里整体替换成假件。
    """

    def __init__(
        self,
        mysql: MySQLRepository,
        qdrant: QdrantRepository,
        elasticsearch: ElasticsearchRepository,
        embedder: Embedder,
        *,
        meta: MetaConfig | None = None,
        dimension: int | None = None,
        batch_size: int = 100,
        recreate: bool = True,
    ) -> None:
        cfg = get_app_config()
        self._mysql = mysql
        self._qdrant = qdrant
        self._es = elasticsearch
        self._embedder = embedder
        self._meta = meta or get_meta_config()
        # 注意用 is None 而非 or：显式传 0 是配置错误，必须报错而不是回落到默认维度
        self._dimension = dimension if dimension is not None else cfg.embedding.dimension
        self._batch_size = max(1, batch_size)
        self._recreate = recreate
        if self._dimension <= 0:
            raise ValueError(f"embedding.dimension 非法: {self._dimension}")

        self.fields_collection = self._meta.collections.qdrant.fields
        self.metrics_collection = self._meta.collections.qdrant.metrics
        self.values_index = self._meta.collections.elasticsearch.values

    # --- 读 + 过滤 ---

    async def collect(self) -> KBDocuments:
        """读元数据并过滤掉「入库也没有用」的行。"""
        raw_fields = await self._mysql.fetch_meta_fields()
        raw_metrics = await self._mysql.fetch_meta_metrics()
        raw_values = await self._mysql.fetch_meta_values()

        # 没有列名的字段进不了 schema 上下文（payload 的 column 为空会被仓储丢弃），
        # 只有描述没有列名 = 无效元数据，直接跳过
        fields = [row for row in raw_fields if _clean(row, "column_name") and field_text(row)]
        metrics = [row for row in raw_metrics if self._metric_usable(row)]
        values = [row for row in raw_values if self._value_usable(row)]

        docs = KBDocuments(
            fields=fields,
            metrics=metrics,
            values=values,
            skipped_fields=len(raw_fields) - len(fields),
            skipped_metrics=len(raw_metrics) - len(metrics),
            skipped_values=len(raw_values) - len(values),
        )
        logger.info(
            "元数据读取完成 | fields={} metrics={} values={} | 跳过 fields={} metrics={} values={}",
            len(docs.fields),
            len(docs.metrics),
            len(docs.values),
            docs.skipped_fields,
            docs.skipped_metrics,
            docs.skipped_values,
        )
        return docs

    def _metric_usable(self, row: Mapping[str, Any]) -> bool:
        if not metric_text(row):
            return False
        if self._meta.metric_rules.require_caliber and not _clean(row, "caliber"):
            logger.warning(
                "指标缺少口径，已跳过 | metric={} （metric_rules.require_caliber=True）",
                row.get("metric_name"),
            )
            return False
        return True

    @staticmethod
    def _value_usable(row: Mapping[str, Any]) -> bool:
        return bool(_clean(row, "field_name") and _clean(row, "field_value"))

    # --- 写 ---

    async def build(self) -> KBBuildReport:
        """全量构建：建集合/索引 -> 分批 embedding + 写入 -> 校验条数。"""
        assert_schema_matches_config(self._meta)
        docs = await self.collect()

        created_fields = await self._qdrant.ensure_collection(
            self.fields_collection, self._dimension, recreate=self._recreate
        )
        created_metrics = await self._qdrant.ensure_collection(
            self.metrics_collection, self._dimension, recreate=self._recreate
        )
        created_index = await self._es.ensure_index(recreate=self._recreate)
        recreated = created_fields or created_metrics or created_index

        field_written, field_batches = await self._write_vectors(
            self.fields_collection, docs.fields, field_text, field_payload, field_point_id
        )
        metric_written, metric_batches = await self._write_vectors(
            self.metrics_collection, docs.metrics, metric_text, metric_payload, metric_point_id
        )
        value_written, value_batches = await self._write_values(docs.values)

        report = KBBuildReport(
            fields=field_written,
            metrics=metric_written,
            values=value_written,
            field_batches=field_batches,
            metric_batches=metric_batches,
            value_batches=value_batches,
            recreated=recreated,
            index_fields=await self._qdrant.count_points(self.fields_collection),
            index_metrics=await self._qdrant.count_points(self.metrics_collection),
            index_values=await self._es.count(),
        )
        self._log_report(report)
        return report

    async def _write_vectors(
        self,
        collection: str,
        rows: Sequence[Mapping[str, Any]],
        text_fn: Callable[[Mapping[str, Any]], str],
        payload_fn: Callable[[Mapping[str, Any]], dict[str, Any]],
        id_fn: Callable[[Mapping[str, Any]], str],
    ) -> tuple[int, int]:
        written = batches = 0
        for batch in chunked([dict(row) for row in rows], self._batch_size):
            vectors = await self._embedder.embed([text_fn(row) for row in batch])
            if len(vectors) != len(batch):
                raise KBBuildError(
                    f"{collection}: embedding 返回 {len(vectors)} 条，期望 {len(batch)} 条"
                )
            points = []
            for row, vector in zip(batch, vectors, strict=True):
                if len(vector) != self._dimension:
                    raise KBBuildError(
                        f"{collection}: 向量维度 {len(vector)} 与 embedding.dimension "
                        f"{self._dimension} 不一致（Qdrant 建集合时已按该维度创建）"
                    )
                points.append({"id": id_fn(row), "vector": vector, "payload": payload_fn(row)})
            written += await self._qdrant.upsert_points(collection, points)
            batches += 1
            logger.info(
                "向量写入进度 | collection={} 本批={} 累计={}/{}",
                collection,
                len(points),
                written,
                len(rows),
            )
        return written, batches

    async def _write_values(self, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
        written = batches = 0
        for batch in chunked([value_document(row) for row in rows], self._batch_size):
            succeeded, failed = await self._es.bulk_index(
                batch, chunk_size=self._batch_size, refresh=False
            )
            written += succeeded
            batches += 1
            logger.info(
                "取值写入进度 | index={} 本批={} 成功={} 失败={} 累计={}/{}",
                self.values_index,
                len(batch),
                succeeded,
                failed,
                written,
                len(rows),
            )
        if batches:
            await self._es.refresh()
        return written, batches

    def _log_report(self, report: KBBuildReport) -> None:
        payload = report.as_dict()
        if report.verified:
            logger.info("知识库构建完成 | {}", payload)
            return
        logger.error(
            "知识库条数校验不通过（写入 vs 索引）| {} | "
            "常见原因：ES 映射冲突被拒写、Qdrant 写入未 wait、集合被其他进程清理",
            payload,
        )
