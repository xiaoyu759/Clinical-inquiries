"""SQLAlchemy ORM 模型层。

只做一件事：把「元数据长什么样」定义成表结构。索引里的 payload 契约、
embedding 文本拼接属于知识库构建逻辑，放在 :mod:`app.services.meta_kb`。
"""

from __future__ import annotations

from app.models.base import NAMING_CONVENTION, Base, TimestampMixin
from app.models.meta import META_MODELS, MetaField, MetaMetric, MetaValue, split_aliases
from app.models.schema import (
    META_DDL_PATH,
    SchemaConfigMismatch,
    assert_schema_matches_config,
    create_meta_tables,
    drop_meta_tables,
    meta_table_names,
)

__all__ = [
    "META_DDL_PATH",
    "META_MODELS",
    "NAMING_CONVENTION",
    "Base",
    "MetaField",
    "MetaMetric",
    "MetaValue",
    "SchemaConfigMismatch",
    "TimestampMixin",
    "assert_schema_matches_config",
    "create_meta_tables",
    "drop_meta_tables",
    "meta_table_names",
    "split_aliases",
]
