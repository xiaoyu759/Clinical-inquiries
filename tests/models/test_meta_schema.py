"""ORM 与权威 DDL 的一致性测试。

DDL（``docker/mysql/init/01_meta_schema.sql``）和 ORM（``app/models/meta.py``）
是同一张表的两种表述。任何一边改了列名/顺序而另一边没跟上，知识库脚本就会
在「读一张不存在的列」上抛错——这类错误信息非常难读，所以在测试里直接比对。
"""

from __future__ import annotations

import re

import pytest

from app.conf import MetaConfig
from app.conf.meta_config import SourceTables
from app.models import (
    META_DDL_PATH,
    META_MODELS,
    MetaField,
    MetaMetric,
    MetaValue,
    SchemaConfigMismatch,
    assert_schema_matches_config,
    meta_table_names,
    split_aliases,
)

_CREATE_TABLE_RE = re.compile(
    r"CREATE TABLE IF NOT EXISTS `(?P<name>\w+)` \((?P<body>.*?)\n\) ENGINE", re.S
)
# 只匹配「行首 + 反引号列名」，PRIMARY KEY / UNIQUE KEY / KEY 行不会被误认为列
_COLUMN_RE = re.compile(r"^\s+`(?P<name>\w+)`\s+[A-Za-z]", re.M)


def _ddl_tables() -> dict[str, list[str]]:
    text = META_DDL_PATH.read_text(encoding="utf-8")
    tables: dict[str, list[str]] = {}
    for match in _CREATE_TABLE_RE.finditer(text):
        columns = [m.group("name") for m in _COLUMN_RE.finditer(match.group("body"))]
        tables[match.group("name")] = columns
    return tables


def test_ddl_file_exists() -> None:
    assert META_DDL_PATH.is_file(), f"缺少权威 DDL：{META_DDL_PATH}"


def test_ddl_covers_all_models() -> None:
    ddl = _ddl_tables()
    assert set(ddl) == {model.__tablename__ for model in META_MODELS}


@pytest.mark.parametrize("model", META_MODELS, ids=lambda m: m.__tablename__)
def test_ddl_columns_match_orm(model: type) -> None:
    ddl_columns = _ddl_tables()[model.__tablename__]
    orm_columns = [column.name for column in model.__table__.columns]
    assert ddl_columns == orm_columns, (
        f"{model.__tablename__} 的 DDL 列与 ORM 不一致：\n"
        f"  DDL: {ddl_columns}\n  ORM: {orm_columns}"
    )


def test_ddl_uses_utf8mb4_and_innodb() -> None:
    text = META_DDL_PATH.read_text(encoding="utf-8")
    assert text.count("ENGINE = InnoDB") == len(META_MODELS)
    assert text.count("utf8mb4") >= len(META_MODELS)


@pytest.mark.parametrize("model", META_MODELS, ids=lambda m: m.__tablename__)
def test_every_model_has_timestamps(model: type) -> None:
    names = {column.name for column in model.__table__.columns}
    assert {"created_at", "updated_at"} <= names


def test_meta_table_names_matches_default_config() -> None:
    names = meta_table_names()
    assert names == {"metric": "meta_metric", "field": "meta_field", "value": "meta_value"}


def test_assert_schema_matches_config_passes_by_default() -> None:
    assert_schema_matches_config(MetaConfig())


def test_assert_schema_matches_config_detects_drift() -> None:
    drifted = MetaConfig(source=SourceTables(field_table="meta_field_v2"))
    with pytest.raises(SchemaConfigMismatch) as exc:
        assert_schema_matches_config(drifted)
    assert "meta_field_v2" in str(exc.value)
    assert "meta_field" in str(exc.value)


def test_unique_keys_are_named() -> None:
    # 命名约束让 create_all 与 DDL 产出同名约束，后续写迁移脚本才能对齐
    for model, expected in (
        (MetaField, "uq_meta_field_table_column"),
        (MetaMetric, "uq_meta_metric_metric_name"),
        (MetaValue, "uq_meta_value_field_value"),
    ):
        names = {c.name for c in model.__table__.constraints if c.name}
        assert expected in names


def test_split_aliases_accepts_mixed_separators() -> None:
    assert split_aliases("心内科,心内、心血管科/心内") == ["心内科", "心内", "心血管科"]
    assert split_aliases("   ") == []
    assert split_aliases(None) == []
