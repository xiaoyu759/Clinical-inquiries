"""知识库构建服务的测试假件。

三个仓储 + embedding 都换成「记录调用」的假件：测试验证的是**服务怎么编排**
（每批多少条、payload 长什么样、跳过规则是否生效），而不是底层客户端行为
（那部分由 ``tests/repositories`` 覆盖）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from app.conf import MetaConfig
from app.services.meta_kb import MetaKBBuilder

DIMENSION = 4


class FakeMetaSource:
    """模拟 MySQLRepository 的三个元数据读取方法。"""

    def __init__(
        self,
        fields: Sequence[dict[str, Any]] | None = None,
        metrics: Sequence[dict[str, Any]] | None = None,
        values: Sequence[dict[str, Any]] | None = None,
    ) -> None:
        self._fields = list(fields or [])
        self._metrics = list(metrics or [])
        self._values = list(values or [])
        self.calls: list[str] = []

    async def fetch_meta_fields(self) -> list[dict[str, Any]]:
        self.calls.append("fields")
        return list(self._fields)

    async def fetch_meta_metrics(self) -> list[dict[str, Any]]:
        self.calls.append("metrics")
        return list(self._metrics)

    async def fetch_meta_values(self) -> list[dict[str, Any]]:
        self.calls.append("values")
        return list(self._values)


class FakeQdrantWriter:
    """记录建集合 / 写入 / 计数的调用序列。"""

    def __init__(self, *, recreate: bool = True, count_override: int | None = None) -> None:
        self.recreate_result = recreate
        self.count_override = count_override
        self.ensure_calls: list[tuple[str, int, bool]] = []
        self.upserts: list[tuple[str, list[dict[str, Any]]]] = []
        self._counts: dict[str, int] = {}

    async def ensure_collection(
        self, collection: str, dimension: int, *, recreate: bool = False
    ) -> bool:
        self.ensure_calls.append((collection, dimension, recreate))
        return self.recreate_result

    async def upsert_points(
        self, collection: str, points: Sequence[dict[str, Any]], *, wait: bool = True
    ) -> int:
        batch = [dict(point) for point in points]
        self.upserts.append((collection, batch))
        self._counts[collection] = self._counts.get(collection, 0) + len(batch)
        return len(batch)

    async def count_points(self, collection: str) -> int:
        if self.count_override is not None:
            return self.count_override
        return self._counts.get(collection, 0)


class FakeESWriter:
    """记录建索引 / 批量写入 / 刷新 / 计数。"""

    def __init__(self, *, count_override: int | None = None, fail: int = 0) -> None:
        self.count_override = count_override
        self.fail_per_batch = fail
        self.ensure_calls: list[bool] = []
        self.bulk_calls: list[tuple[list[dict[str, Any]], int, bool]] = []
        self.refreshed = 0
        self._count = 0

    async def ensure_index(self, *, recreate: bool = False) -> bool:
        self.ensure_calls.append(recreate)
        return recreate

    async def bulk_index(
        self,
        docs: Sequence[dict[str, Any]],
        *,
        chunk_size: int = 100,
        refresh: bool = True,
    ) -> tuple[int, int]:
        batch = [dict(doc) for doc in docs]
        self.bulk_calls.append((batch, chunk_size, refresh))
        failed = min(self.fail_per_batch, len(batch))
        self._count += len(batch) - failed
        if refresh:
            self.refreshed += 1
        return len(batch) - failed, failed

    async def refresh(self) -> None:
        self.refreshed += 1

    async def count(self) -> int:
        if self.count_override is not None:
            return self.count_override
        return self._count


class FakeEmbedder:
    """按入参条数返回固定向量，并记录每次 embed 的文本。"""

    def __init__(self, dimension: int = DIMENSION, *, short: bool = False) -> None:
        self.dimension = dimension
        self.short = short
        self.calls: list[list[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        batch = list(texts)
        self.calls.append(batch)
        if self.short and batch:
            return [[0.0] * self.dimension for _ in batch[:-1]]
        return [[0.1] * self.dimension for _ in batch]


def field_row(index: int, **overrides: Any) -> dict[str, Any]:
    row = {
        "id": index,
        "table_name": "dwd_outpatient_visit",
        "column_name": f"col_{index}",
        "data_type": "varchar(64)",
        "description": f"字段{index}",
        "aliases": "别名甲,别名乙",
        "is_dimension": 1,
        "status": 1,
    }
    row.update(overrides)
    return row


def metric_row(name: str = "门诊量", **overrides: Any) -> dict[str, Any]:
    row = {
        "id": 1,
        "metric_name": name,
        "expression": "COUNT(DISTINCT visit_id)",
        "caliber": "按就诊人次统计，含退号",
        "unit": "人次",
        "table_name": "dwd_outpatient_visit",
        "aliases": "门诊人次",
        "status": 1,
    }
    row.update(overrides)
    return row


def value_row(index: int, **overrides: Any) -> dict[str, Any]:
    row = {
        "id": index,
        "field_name": "dept_name",
        "field_value": f"科室{index}",
        "aliases": "心内科,心内",
        "table_name": "dwd_outpatient_visit",
        "status": 1,
    }
    row.update(overrides)
    return row


@pytest.fixture
def qdrant_writer() -> FakeQdrantWriter:
    return FakeQdrantWriter()


@pytest.fixture
def es_writer() -> FakeESWriter:
    return FakeESWriter()


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def meta_source() -> FakeMetaSource:
    return FakeMetaSource()


def make_builder(
    source: FakeMetaSource,
    qdrant: FakeQdrantWriter,
    es: FakeESWriter,
    embedder: FakeEmbedder,
    *,
    batch_size: int = 100,
    recreate: bool = True,
    meta: MetaConfig | None = None,
    dimension: int = DIMENSION,
) -> MetaKBBuilder:
    return MetaKBBuilder(
        source,  # type: ignore[arg-type]
        qdrant,  # type: ignore[arg-type]
        es,  # type: ignore[arg-type]
        embedder,
        meta=meta or MetaConfig(),
        dimension=dimension,
        batch_size=batch_size,
        recreate=recreate,
    )
