"""知识库构建服务的单元测试（全离线）。

重点验证四件事：

1. 文档构造的**契约**（payload 键名、文本里该有什么/不该有什么）；
2. **跳过规则**（无口径指标、空取值不写索引）；
3. **分批**（每 100 条一次 embedding + upsert，不是一次性全量）；
4. **幂等**（确定性点 ID，重复构建不会写出重复条目）。
"""

from __future__ import annotations

import pytest

from app.conf import MetaConfig
from app.conf.meta_config import MetricRules
from app.services.meta_kb import (
    KBBuildError,
    field_payload,
    field_text,
    metric_payload,
    metric_text,
    value_document,
)
from tests.services.conftest import (
    DIMENSION,
    FakeEmbedder,
    FakeESWriter,
    FakeMetaSource,
    FakeQdrantWriter,
    field_row,
    make_builder,
    metric_row,
    value_row,
)

# --- 文档构造契约 -------------------------------------------------------------


def test_field_text_excludes_data_type() -> None:
    text = field_text(field_row(1))
    assert text.startswith("dwd_outpatient_visit.col_1")
    assert "字段1" in text
    assert "别名甲" in text
    assert "varchar" not in text  # 类型串无语义，混进去只会稀释描述权重


def test_metric_text_excludes_expression() -> None:
    text = metric_text(metric_row())
    assert text.startswith("门诊量")
    assert "按就诊人次统计" in text
    assert "COUNT" not in text  # SQL 表达式只进 payload，不进 embedding 文本


def test_field_payload_matches_contract() -> None:
    payload = field_payload(field_row(7))
    assert payload == {
        "table": "dwd_outpatient_visit",
        "column": "col_7",
        "data_type": "varchar(64)",
        "description": "字段7",
        "aliases": ["别名甲", "别名乙"],
        "is_dimension": True,
        "source_id": 7,
    }


def test_metric_payload_matches_contract() -> None:
    payload = metric_payload(metric_row())
    assert set(payload) == {
        "name",
        "expression",
        "caliber",
        "unit",
        "table",
        "aliases",
        "source_id",
    }
    assert payload["expression"] == "COUNT(DISTINCT visit_id)"


def test_value_document_matches_contract() -> None:
    doc = value_document(value_row(1))
    assert doc == {
        "field": "dept_name",
        "value": "科室1",
        "alias": "心内科 心内",
        "table": "dwd_outpatient_visit",
    }


# --- 跳过规则 ----------------------------------------------------------------


async def test_collect_skips_metric_without_caliber(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    source = FakeMetaSource(
        fields=[field_row(1)],
        metrics=[metric_row(), metric_row("药占比", caliber="")],
        values=[value_row(1)],
    )
    builder = make_builder(source, qdrant_writer, es_writer, embedder)
    docs = await builder.collect()

    assert [row["metric_name"] for row in docs.metrics] == ["门诊量"]
    assert docs.skipped_metrics == 1


async def test_collect_keeps_caliberless_metric_when_rule_disabled(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    meta = MetaConfig(metric_rules=MetricRules(require_caliber=False))
    source = FakeMetaSource(metrics=[metric_row("药占比", caliber="")])
    builder = make_builder(source, qdrant_writer, es_writer, embedder, meta=meta)
    docs = await builder.collect()

    assert len(docs.metrics) == 1
    assert docs.skipped_metrics == 0


async def test_collect_skips_rows_without_identity(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    source = FakeMetaSource(
        fields=[field_row(1), field_row(2, table_name="", column_name="")],
        metrics=[metric_row()],
        values=[value_row(1), value_row(2, field_value="")],
    )
    builder = make_builder(source, qdrant_writer, es_writer, embedder)
    docs = await builder.collect()

    assert len(docs.fields) == 1
    assert docs.skipped_fields == 1
    assert len(docs.values) == 1
    assert docs.skipped_values == 1


# --- 分批写入 ----------------------------------------------------------------


async def test_fields_written_in_batches_of_batch_size(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    rows = [field_row(i) for i in range(250)]
    builder = make_builder(
        FakeMetaSource(fields=rows), qdrant_writer, es_writer, embedder, batch_size=100
    )

    report = await builder.build()

    field_upserts = [batch for name, batch in qdrant_writer.upserts if name == "meta_fields"]
    assert [len(batch) for batch in field_upserts] == [100, 100, 50]
    assert [len(call) for call in embedder.calls] == [100, 100, 50]
    assert report.fields == 250
    assert report.field_batches == 3
    assert report.verified is True


async def test_values_written_in_batches_and_refreshed_once(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    rows = [value_row(i) for i in range(120)]
    builder = make_builder(
        FakeMetaSource(values=rows), qdrant_writer, es_writer, embedder, batch_size=100
    )

    report = await builder.build()

    assert [len(batch) for batch, _, _ in es_writer.bulk_calls] == [100, 20]
    # 每批 refresh=False，最后统一刷新一次，否则每条都要等 ES 刷新周期
    assert [refresh for _, _, refresh in es_writer.bulk_calls] == [False, False]
    assert es_writer.refreshed == 1
    assert report.values == 120
    assert report.value_batches == 2


async def test_point_ids_are_deterministic_and_unique(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    rows = [field_row(i) for i in range(5)]
    builder = make_builder(FakeMetaSource(fields=rows), qdrant_writer, es_writer, embedder)

    await builder.build()
    first_ids = [point["id"] for _, batch in qdrant_writer.upserts for point in batch]

    qdrant_again = FakeQdrantWriter()
    builder_again = make_builder(
        FakeMetaSource(fields=rows), qdrant_again, FakeESWriter(), FakeEmbedder()
    )
    await builder_again.build()
    second_ids = [point["id"] for _, batch in qdrant_again.upserts for point in batch]

    assert len(set(first_ids)) == len(first_ids) == 5
    assert first_ids == second_ids  # uuid5 自然键：重复构建覆盖同一个点


async def test_build_creates_collections_with_configured_dimension(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    builder = make_builder(
        FakeMetaSource(fields=[field_row(1)]), qdrant_writer, es_writer, embedder, recreate=True
    )

    await builder.build()

    assert [(name, dim, re) for name, dim, re in qdrant_writer.ensure_calls] == [
        ("meta_fields", DIMENSION, True),
        ("meta_metrics", DIMENSION, True),
    ]
    assert es_writer.ensure_calls == [True]


async def test_no_recreate_is_passed_through(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    builder = make_builder(
        FakeMetaSource(fields=[field_row(1)]), qdrant_writer, es_writer, embedder, recreate=False
    )

    await builder.build()

    assert all(recreate is False for _, _, recreate in qdrant_writer.ensure_calls)
    assert es_writer.ensure_calls == [False]


async def test_report_detects_index_count_mismatch(
    es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    qdrant = FakeQdrantWriter(count_override=1)  # 索引里只有 1 条，但写了 3 条
    builder = make_builder(
        FakeMetaSource(fields=[field_row(i) for i in range(3)]), qdrant, es_writer, embedder
    )

    report = await builder.build()

    assert report.fields == 3
    assert report.index_fields == 1
    assert report.verified is False


# --- 失败路径 ----------------------------------------------------------------


async def test_dimension_mismatch_raises(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter
) -> None:
    embedder = FakeEmbedder(dimension=3)  # 与 dimension=4 不一致
    builder = make_builder(
        FakeMetaSource(fields=[field_row(1)]), qdrant_writer, es_writer, embedder
    )

    with pytest.raises(KBBuildError, match="维度"):
        await builder.build()


async def test_embedding_count_mismatch_raises(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter
) -> None:
    embedder = FakeEmbedder(short=True)
    builder = make_builder(
        FakeMetaSource(fields=[field_row(1), field_row(2)]), qdrant_writer, es_writer, embedder
    )

    with pytest.raises(KBBuildError, match="embedding 返回"):
        await builder.build()


async def test_invalid_dimension_rejected_at_construction(
    qdrant_writer: FakeQdrantWriter, es_writer: FakeESWriter, embedder: FakeEmbedder
) -> None:
    with pytest.raises(ValueError, match="dimension"):
        make_builder(FakeMetaSource(), qdrant_writer, es_writer, embedder, dimension=0)
