"""元数据读取测试：``fetch_meta_*`` 必须是 ORM 语句 + 只读启用行 + 稳定排序。

为什么值得单独测：知识库构建脚本完全依赖这三个方法。如果 SELECT 少了
``status = 1`` 过滤，停用的指标会重新进索引；如果排序不稳定，分批写入的
顺序每次不同，排查「某条数据写没写进去」会变得困难。

另外守一条真实踩过的坑：``select(Entity)`` 的 ``mappings()`` 键是**实体名**
（``"MetaField"``），值是 ORM 实例，不是列名到值的映射。仓储必须走
``scalars() + mapper.column_attrs`` 才能产出列名字典——这里用 ORM 实例做假数据，
确保这条契约不会退化。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.models import MetaField, MetaMetric, MetaValue
from app.repositories import MySQLRepository
from tests.repositories.conftest import FakeResult, FakeSession, FakeSessionMaker, compiled


def _repo(objects: list[Any]) -> tuple[MySQLRepository, FakeSession, FakeSessionMaker]:
    def factory(statement: Any, params: dict[str, Any]) -> FakeResult:
        return FakeResult([], objects)

    session = FakeSession(factory)
    maker = FakeSessionMaker(session)
    repo = MySQLRepository(maker, max_rows=100, timeout_seconds=2)
    return repo, session, maker


async def test_fetch_meta_fields_returns_column_dicts() -> None:
    repo, session, _ = _repo(
        [
            MetaField(
                id=1,
                table_name="dwd_outpatient_visit",
                column_name="dept_name",
                data_type="varchar(64)",
                description="就诊科室",
                aliases="科室",
                is_dimension=True,
                status=1,
            )
        ]
    )

    rows = await repo.fetch_meta_fields()

    assert len(rows) == 1
    row = rows[0]
    # 回归点：键必须是列名，不能是实体名
    assert "MetaField" not in row
    assert row["id"] == 1
    assert row["table_name"] == "dwd_outpatient_visit"
    assert row["column_name"] == "dept_name"
    assert row["description"] == "就诊科室"
    assert row["is_dimension"] is True
    assert set(row) == {
        "id",
        "table_name",
        "column_name",
        "data_type",
        "description",
        "aliases",
        "is_dimension",
        "status",
        "created_at",
        "updated_at",
    }
    sql = compiled(session.executed[0][0])
    assert "FROM meta_field" in sql
    assert "meta_field.status = " in sql
    assert "ORDER BY meta_field.table_name, meta_field.column_name" in sql


@pytest.mark.parametrize(
    ("method", "table", "order_by", "entity", "expected_key"),
    [
        (
            "fetch_meta_metrics",
            "meta_metric",
            "ORDER BY meta_metric.metric_name",
            lambda: MetaMetric(metric_name="门诊量", expression="COUNT(1)", caliber="按人次"),
            "metric_name",
        ),
        (
            "fetch_meta_values",
            "meta_value",
            "ORDER BY meta_value.field_name, meta_value.field_value",
            lambda: MetaValue(
                field_name="dept_name", field_value="心血管内科", table_name="dwd_outpatient_visit"
            ),
            "field_value",
        ),
    ],
)
async def test_other_meta_readers_filter_and_sort(
    method: str, table: str, order_by: str, entity: Any, expected_key: str
) -> None:
    repo, session, _ = _repo([entity()])

    rows = await getattr(repo, method)()

    assert len(rows) == 1
    assert expected_key in rows[0]
    sql = compiled(session.executed[0][0])
    assert f"FROM {table}" in sql
    assert f"{table}.status = " in sql
    assert order_by in sql


async def test_meta_readers_use_separate_sessions() -> None:
    repo, _, maker = _repo([MetaField(table_name="t", column_name="c")])

    await repo.fetch_meta_fields()
    await repo.fetch_meta_metrics()

    # 每次读取一个新会话，读完整批即释放，不会长期占用连接池
    assert maker.calls == 2
