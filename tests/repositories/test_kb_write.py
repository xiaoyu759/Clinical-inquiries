"""仓储层写入能力测试：Qdrant 建集合/写点、ES 建索引/批量写文档。

这些方法只被知识库构建脚本调用，但它们是「元数据 -> 索引」的最后一步，
写错的表现是召回恒为 0 条（不是报错），所以调用参数要逐项锁死。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.conf import MetaConfig
from app.repositories import ElasticsearchRepository, QdrantRepository
from app.repositories.base import RetrievalError
from app.repositories.elasticsearch_repo import values_doc_id


class FakeQdrantAdmin:
    """模拟 AsyncQdrantClient 的写入侧接口。"""

    def __init__(self, *, exists: bool = False, dimension: int = 4) -> None:
        self.exists = exists
        self.dimension = dimension
        self.calls: list[tuple[Any, ...]] = []

    async def collection_exists(self, collection_name: str) -> bool:
        return self.exists

    async def delete_collection(self, collection_name: str) -> None:
        self.calls.append(("delete", collection_name))
        self.exists = False

    async def create_collection(self, collection_name: str, vectors_config: Any) -> None:
        self.calls.append(("create", collection_name, vectors_config.size, vectors_config.distance))
        self.exists = True

    async def create_payload_index(
        self, collection_name: str, field_name: str, field_schema: Any
    ) -> None:
        self.calls.append(("payload_index", collection_name, field_name, field_schema))

    async def upsert(self, collection_name: str, points: Any, wait: bool = True) -> None:
        self.calls.append(("upsert", collection_name, list(points), wait))

    async def count(self, collection_name: str, exact: bool = True) -> SimpleNamespace:
        return SimpleNamespace(count=7)

    async def get_collection(self, collection_name: str) -> SimpleNamespace:
        vectors = SimpleNamespace(size=self.dimension)
        return SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=vectors)))


class FakeIndices:
    def __init__(self, *, exists: bool = False) -> None:
        # 注意别把属性命名成 exists：会遮蔽同名方法，调用时变成 'bool' not callable
        self._exists = exists
        self.calls: list[tuple[Any, ...]] = []

    async def exists(self, index: str) -> bool:
        return self._exists

    async def delete(self, index: str, ignore_unavailable: bool = True) -> None:
        self.calls.append(("delete", index, ignore_unavailable))
        self._exists = False

    async def create(self, index: str, mappings: Any = None, settings: Any = None) -> None:
        self.calls.append(("create", index, mappings, settings))
        self._exists = True

    async def refresh(self, index: str) -> None:
        self.calls.append(("refresh", index))


class FakeESAdmin:
    def __init__(self, *, exists: bool = False, fail_items: int = 0) -> None:
        self.indices = FakeIndices(exists=exists)
        self.fail_items = fail_items
        self.bulk_calls: list[list[dict[str, Any]]] = []

    async def bulk(self, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.bulk_calls.append(operations)
        doc_count = len(operations) // 2
        items = [
            {"index": {"error": {"type": "mapper_parsing_exception"}}}
            if index < self.fail_items
            else {"index": {"status": 201}}
            for index in range(doc_count)
        ]
        return {"errors": self.fail_items > 0, "items": items}

    async def count(self, index: str) -> dict[str, int]:
        return {"count": 3}


# --- Qdrant ------------------------------------------------------------------


async def test_upsert_points_converts_and_passes_wait() -> None:
    fake = FakeQdrantAdmin()
    repo = QdrantRepository(fake, meta=MetaConfig(), score_threshold=0.4)

    written = await repo.upsert_points(
        "meta_fields",
        [{"id": "a" * 8, "vector": [0.1, 0.2, 0.3, 0.4], "payload": {"column": "dept_name"}}],
        wait=False,
    )

    assert written == 1
    kind, collection, points, wait = fake.calls[0]
    assert (kind, collection, wait) == ("upsert", "meta_fields", False)
    assert points[0].id == "a" * 8
    assert points[0].vector == [0.1, 0.2, 0.3, 0.4]
    assert points[0].payload["column"] == "dept_name"


async def test_upsert_points_empty_is_noop() -> None:
    fake = FakeQdrantAdmin()
    repo = QdrantRepository(fake, meta=MetaConfig())

    assert await repo.upsert_points("meta_fields", []) == 0
    assert fake.calls == []


async def test_upsert_points_requires_vector() -> None:
    repo = QdrantRepository(FakeQdrantAdmin(), meta=MetaConfig())
    with pytest.raises(RetrievalError, match="vector"):
        await repo.upsert_points("meta_fields", [{"id": "x", "payload": {}}])


async def test_ensure_collection_creates_with_dimension_and_index() -> None:
    fake = FakeQdrantAdmin(exists=False)
    repo = QdrantRepository(fake, meta=MetaConfig())

    created = await repo.ensure_collection("meta_fields", 4)

    assert created is True
    assert fake.calls[0] == ("create", "meta_fields", 4, "Cosine")
    assert ("payload_index", "meta_fields", "table", "keyword") in fake.calls


async def test_ensure_collection_recreate_deletes_first() -> None:
    fake = FakeQdrantAdmin(exists=True)
    repo = QdrantRepository(fake, meta=MetaConfig())

    assert await repo.ensure_collection("meta_metrics", 8, recreate=True) is True
    kinds = [call[0] for call in fake.calls]
    assert kinds.index("delete") < kinds.index("create")


async def test_ensure_collection_reuses_existing() -> None:
    fake = FakeQdrantAdmin(exists=True, dimension=4)
    repo = QdrantRepository(fake, meta=MetaConfig())

    assert await repo.ensure_collection("meta_fields", 4, recreate=False) is False
    assert fake.calls == []  # 没删也没建


async def test_ensure_collection_detects_dimension_drift() -> None:
    fake = FakeQdrantAdmin(exists=True, dimension=1024)
    repo = QdrantRepository(fake, meta=MetaConfig())

    with pytest.raises(RetrievalError, match="维度"):
        await repo.ensure_collection("meta_fields", 4, recreate=False)


async def test_count_points_returns_exact_count() -> None:
    repo = QdrantRepository(FakeQdrantAdmin(), meta=MetaConfig())
    assert await repo.count_points("meta_fields") == 7


# --- Elasticsearch -----------------------------------------------------------


async def test_ensure_index_creates_with_contract_mapping() -> None:
    fake = FakeESAdmin(exists=False)
    repo = ElasticsearchRepository(fake, meta=MetaConfig())

    assert await repo.ensure_index() is True
    kind, index, mappings, settings = fake.indices.calls[0]
    assert (kind, index) == ("create", "meta_values")
    assert set(mappings["properties"]) == {"field", "value", "alias", "table"}
    assert mappings["properties"]["field"]["type"] == "keyword"
    assert settings["number_of_replicas"] == 0


async def test_bulk_index_builds_ndjson_operations_with_stable_ids() -> None:
    fake = FakeESAdmin()
    repo = ElasticsearchRepository(fake, meta=MetaConfig())

    succeeded, failed = await repo.bulk_index(
        [
            {"field": "dept_name", "value": "心血管内科", "alias": "心内科", "table": "t"},
            {"field": "dept_name", "value": "呼吸内科", "alias": "呼吸科", "table": "t"},
        ],
        refresh=False,
    )

    assert (succeeded, failed) == (2, 0)
    operations = fake.bulk_calls[0]
    assert len(operations) == 4  # 2 个 action + 2 个 document
    action, document = operations[0], operations[1]
    assert action["index"]["_index"] == "meta_values"
    assert action["index"]["_id"] == values_doc_id("dept_name", "心血管内科")
    assert document["value"] == "心血管内科"
    # refresh=False 时不应刷新索引
    assert all(call[0] != "refresh" for call in fake.indices.calls)


async def test_bulk_index_counts_partial_failures() -> None:
    fake = FakeESAdmin(fail_items=1)
    repo = ElasticsearchRepository(fake, meta=MetaConfig())

    succeeded, failed = await repo.bulk_index(
        [{"field": "f", "value": f"v{i}", "alias": "", "table": "t"} for i in range(3)]
    )

    assert (succeeded, failed) == (2, 1)


async def test_bulk_index_empty_is_noop() -> None:
    fake = FakeESAdmin()
    repo = ElasticsearchRepository(fake, meta=MetaConfig())

    assert await repo.bulk_index([]) == (0, 0)
    assert fake.bulk_calls == []


async def test_values_doc_id_is_stable_and_distinct() -> None:
    first = values_doc_id("dept_name", "心血管内科")
    assert first == values_doc_id("dept_name", "心血管内科")
    assert first != values_doc_id("dept_name", "呼吸内科")
    assert first != values_doc_id("visit_type", "心血管内科")


async def test_ensure_index_recreate_deletes_first() -> None:
    fake = FakeESAdmin(exists=True)
    repo = ElasticsearchRepository(fake, meta=MetaConfig())

    assert await repo.ensure_index(recreate=True) is True
    kinds = [call[0] for call in fake.indices.calls]
    assert kinds.index("delete") < kinds.index("create")
