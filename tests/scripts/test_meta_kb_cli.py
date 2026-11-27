"""CLI 脚本的离线测试：参数解析、报表输出、示例数据形状。

脚本本体要连真实基础设施才能跑通，但「打印格式崩了」「示例数据结构不合法」
这类问题完全可以在本地拦住——之前 ``_print_report`` 就写错过一次。
"""

from __future__ import annotations

from app.scripts.build_meta_kb import _print_preview, _print_report, parse_args
from app.scripts.init_meta_db import DEMO_FIELDS, DEMO_METRICS, DEMO_VALUES
from app.services.meta_kb import KBBuildReport, KBDocuments
from tests.services.conftest import (
    FakeEmbedder,
    FakeESWriter,
    FakeMetaSource,
    FakeQdrantWriter,
    field_row,
    make_builder,
    metric_row,
    value_row,
)


def test_parse_args_defaults() -> None:
    args = parse_args([])
    assert args.batch_size == 100
    assert args.no_recreate is False
    assert args.dry_run is False


def test_parse_args_flags() -> None:
    args = parse_args(["--no-recreate", "--dry-run", "--batch-size", "20"])
    assert (args.no_recreate, args.dry_run, args.batch_size) == (True, True, 20)


def test_print_report_renders_counts(capsys) -> None:
    report = KBBuildReport(
        fields=2,
        metrics=1,
        values=3,
        field_batches=1,
        metric_batches=1,
        value_batches=1,
        recreated=True,
        index_fields=2,
        index_metrics=1,
        index_values=3,
    )

    _print_report(report)

    out = capsys.readouterr().out
    assert "Qdrant meta_fields" in out
    assert "ES meta_values" in out
    assert "通过" in out


def test_print_report_flags_mismatch(capsys) -> None:
    _print_report(KBBuildReport(fields=5, index_fields=0))
    assert "不一致" in capsys.readouterr().out


def test_print_preview_shows_embeddings_and_payload(capsys) -> None:
    builder = make_builder(FakeMetaSource(), FakeQdrantWriter(), FakeESWriter(), FakeEmbedder())
    docs = _docs()

    _print_preview(builder, docs, sample=1)

    out = capsys.readouterr().out
    assert "DRY-RUN" in out
    assert "dwd_outpatient_visit.col_1" in out  # embedding 文本
    assert '"column": "col_1"' in out  # payload 契约
    assert '"value": "科室1"' in out  # ES 文档


def _docs() -> KBDocuments:
    return KBDocuments(
        fields=[field_row(1)],
        metrics=[metric_row()],
        values=[value_row(1)],
    )


# --- 示例元数据的结构合法性 --------------------------------------------------


def test_demo_fields_have_uniform_keys() -> None:
    keys = {frozenset(row) for row in DEMO_FIELDS}
    assert len(keys) == 1, "bulk_upsert 要求同一批次的列集合完全一致"
    assert {"table_name", "column_name", "data_type", "description", "aliases"} <= keys.pop()


def test_demo_metrics_and_values_have_uniform_keys() -> None:
    assert len({frozenset(row) for row in DEMO_METRICS}) == 1
    assert len({frozenset(row) for row in DEMO_VALUES}) == 1


def test_demo_field_keys_are_unique() -> None:
    pairs = [(row["table_name"], row["column_name"]) for row in DEMO_FIELDS]
    assert len(pairs) == len(set(pairs)), "重复的 (表, 列) 会让 upsert 相互覆盖"


def test_demo_metrics_all_have_caliber() -> None:
    # 示例数据必须满足 metric_rules.require_caliber，否则构建时会全被跳过
    assert all(row["caliber"].strip() for row in DEMO_METRICS)


def test_demo_values_are_unique_per_field() -> None:
    pairs = [(row["field_name"], row["field_value"]) for row in DEMO_VALUES]
    assert len(pairs) == len(set(pairs))
