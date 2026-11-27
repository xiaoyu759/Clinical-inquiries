"""元数据三张表：``meta_metric`` / ``meta_field`` / ``meta_value``。

这是「权威元数据」的唯一落库形态，三张表各自对应一条召回通道：

- ``meta_field``  -> Qdrant ``meta_fields``，payload 含
  ``table`` / ``column`` / ``data_type`` / ``description``
- ``meta_metric`` -> Qdrant ``meta_metrics``，payload 含
  ``name`` / ``expression`` / ``caliber`` / ``unit`` / ``table``
- ``meta_value``  -> ES ``meta_values``，文档含 ``field`` / ``value`` / ``alias``

用途分别是「字段语义描述」「指标口径」「字段真实取值」。

三点约定：

1. **表名不是自由的**。``conf/meta_config.yaml`` 的 ``source`` 段决定脚本读写哪三张表，
   ORM 的 ``__tablename__`` 必须与之一致——由 :func:`app.models.schema.assert_schema_matches_config`
   在脚本启动时校验，避免「配置写 meta_field_v2、ORM 写 meta_field」这种静默错位。
2. **``status`` 是软删除**。值为 0 的行不进入知识库，但仍保留在库里供追溯；
   物理删除会让「为什么这个指标检索不到」变成考古问题。
3. **``aliases`` 存分隔串**，不另建别名表。别名只用于拼 embedding 文本和 ES 的
   ``alias`` 字段，不需要独立查询，单列足够；用逗号/顿号/斜杠/空格分隔都接受。
"""

from __future__ import annotations

import re

from sqlalchemy import BigInteger, Boolean, Index, SmallInteger, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = [
    "META_MODELS",
    "MetaField",
    "MetaMetric",
    "MetaValue",
    "split_aliases",
]

# 别名分隔符：中英文逗号、顿号、分号、斜杠、竖线、空白
_ALIAS_SEPARATORS = ",，、;；/|\\s+"


def split_aliases(raw: str | None) -> list[str]:
    """把 ``aliases`` 分隔串拆成去重后的列表（保持原顺序）。

    供知识库构建脚本拼 embedding 文本、写 ES ``alias`` 字段使用。
    空串、纯分隔符、``None`` 都返回空列表。
    """
    if not raw:
        return []
    seen: dict[str, None] = {}
    for token in re.split(f"[{_ALIAS_SEPARATORS}]+", raw):
        name = token.strip()
        if name:
            seen.setdefault(name, None)
    return list(seen)


class MetaField(Base, TimestampMixin):
    """数仓字段的语义描述，一行 = 一个「表.列」。"""

    __tablename__ = "meta_field"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    table_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="所属表")
    column_name: Mapped[str] = mapped_column(String(128), nullable=False, comment="列名")
    data_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default="", comment="数据类型"
    )
    description: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="中文描述"
    )
    aliases: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="别名，分隔串"
    )
    is_dimension: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
        comment="是否可作为分组维度",
    )
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default="1", comment="1 启用 / 0 停用"
    )

    __table_args__ = (
        UniqueConstraint("table_name", "column_name", name="uq_meta_field_table_column"),
        Index("ix_meta_field_table_name", "table_name"),
    )


class MetaMetric(Base, TimestampMixin):
    """指标定义，一行 = 一个业务指标口径。"""

    __tablename__ = "meta_metric"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    metric_name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="指标名，如 门诊量"
    )
    expression: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="计算表达式"
    )
    caliber: Mapped[str] = mapped_column(
        String(1024), nullable=False, default="", server_default="", comment="口径说明"
    )
    required_filters: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
        server_default="",
        comment="口径要求的筛选谓词，分号分隔，如 is_refunded=0",
    )
    forbidden_filters: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
        server_default="",
        comment="口径禁止的筛选谓词，分号分隔，如 is_refunded=0",
    )
    unit: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default="", comment="单位"
    )
    table_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="主表"
    )
    aliases: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="别名，分隔串"
    )
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default="1", comment="1 启用 / 0 停用"
    )

    __table_args__ = (
        UniqueConstraint("metric_name", name="uq_meta_metric_metric_name"),
        Index("ix_meta_metric_table_name", "table_name"),
    )


class MetaValue(Base, TimestampMixin):
    """字段的真实取值与别名，一行 = 一个「字段.取值」。"""

    __tablename__ = "meta_value"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    field_name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="字段名，如 dept_name"
    )
    field_value: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="真实取值，如 心血管内科"
    )
    aliases: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default="", comment="别名，分隔串"
    )
    table_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default="", comment="所属表"
    )
    status: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default="1", comment="1 启用 / 0 停用"
    )

    __table_args__ = (
        UniqueConstraint("field_name", "field_value", name="uq_meta_value_field_value"),
        Index("ix_meta_value_field_name", "field_name"),
    )


#: 知识库构建脚本要读的模型集合（顺序即构建顺序）
META_MODELS = (MetaField, MetaMetric, MetaValue)
