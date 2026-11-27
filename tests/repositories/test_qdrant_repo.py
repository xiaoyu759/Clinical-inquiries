"""Qdrant 仓储测试：collection 选择、payload 映射、limit 收敛、异常转译。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.repositories import QdrantRepository, RetrievalError
from tests.repositories.conftest import FakeQdrant


def point(payload: dict[str, Any] | None, score: float = 0.8) -> SimpleNamespace:
    return SimpleNamespace(payload=payload, score=score)


async def test_search_fields_maps_payload_and_params(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    fake.points = [
        point(
            {
                "table": "dwd_outpatient_visit",
                "column": "dept_name",
                "data_type": "varchar",
                "description": "科室名称",
            },
            0.91,
        )
    ]

    fields = await repo.search_fields([0.1, 0.2, 0.3], limit=5)

    assert [f.column for f in fields] == ["dept_name"]
    assert fields[0].table == "dwd_outpatient_visit"
    assert fields[0].data_type == "varchar"
    assert fields[0].description == "科室名称"
    assert fields[0].score == pytest.approx(0.91)

    call = fake.calls[0]
    assert call["collection_name"] == repo.fields_collection
    assert call["query"] == [0.1, 0.2, 0.3]
    assert call["limit"] == 5
    assert call["with_payload"] is True
    assert call["with_vectors"] is False
    assert call["score_threshold"] == 0.4  # 构造时注入的阈值


async def test_search_fields_accepts_legacy_payload_keys(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    fake.points = [point({"table_name": "t", "column_name": "c", "comment": "注释"})]

    fields = await repo.search_fields([0.1], limit=1)

    assert fields[0].table == "t"
    assert fields[0].column == "c"
    assert fields[0].description == "注释"


async def test_search_fields_skips_hits_without_column(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    fake.points = [point({"table": "t"}), point({"column": "c"})]

    fields = await repo.search_fields([0.1], limit=2)

    assert [f.column for f in fields] == ["c"]


async def test_search_metrics_maps_caliber(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    fake.points = [
        point(
            {
                "name": "门诊量",
                "expression": "COUNT(DISTINCT visit_id)",
                "caliber": "按就诊人次统计，含退号",
                "unit": "人次",
                "table": "dwd_outpatient_visit",
            },
            0.77,
        )
    ]

    metrics = await repo.search_metrics([0.5], limit=3)

    assert metrics[0].name == "门诊量"
    assert metrics[0].expression == "COUNT(DISTINCT visit_id)"
    assert metrics[0].caliber == "按就诊人次统计，含退号"
    assert metrics[0].unit == "人次"
    assert fake.calls[0]["collection_name"] == repo.metrics_collection


async def test_search_metrics_skips_hits_without_name(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    fake.points = [point({"expression": "COUNT(*)"})]

    assert await repo.search_metrics([0.1], limit=1) == []


@pytest.mark.parametrize(("limit", "expected"), [(0, 1), (-5, 1), (1000, 100)])
async def test_limit_is_clamped(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant], limit: int, expected: int
) -> None:
    repo, fake = qdrant_repo
    await repo.search_fields([0.1], limit=limit)
    assert fake.calls[0]["limit"] == expected


async def test_per_call_score_threshold_overrides_default(
    qdrant_repo: tuple[QdrantRepository, FakeQdrant],
) -> None:
    repo, fake = qdrant_repo
    await repo.search_fields([0.1], limit=1, score_threshold=0.0)
    assert fake.calls[0]["score_threshold"] == 0.0


async def test_empty_vector_raises(qdrant_repo: tuple[QdrantRepository, FakeQdrant]) -> None:
    repo, fake = qdrant_repo
    with pytest.raises(RetrievalError):
        await repo.search_fields([], limit=3)
    assert fake.calls == []


async def test_backend_failure_becomes_retrieval_error(meta: Any) -> None:
    class Broken:
        async def query_points(self, **kwargs: Any) -> None:
            raise RuntimeError("collection not found")

    repo = QdrantRepository(Broken(), meta=meta)  # type: ignore[arg-type]

    with pytest.raises(RetrievalError) as exc:
        await repo.search_fields([0.1, 0.2], limit=3)
    assert "collection not found" in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)
