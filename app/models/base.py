"""ORM 基类：统一声明式基座与约束命名规范。

命名规范不是洁癖：MySQL 里匿名约束在 ``ALTER TABLE`` 时由数据库自动编号，
`create_all` 建出来的库和 `docker/mysql/init` 里的 DDL 就会出现「同一张表、
不同约束名」，后续写迁移脚本时无法比对。这里显式命名，保证两条建表路径产出一致。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

__all__ = ["NAMING_CONVENTION", "Base", "TimestampMixin"]

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """全项目共用的声明式基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """创建/更新时间由数据库维护，应用层不写这两个字段。

    用 ``server_default`` / ``server_onupdate`` 而不是 Python 侧 ``default``：
    元数据是由脚本和人工 SQL 共同维护的，时间戳必须反映**数据库真实时间**，
    否则多台机器时区/时钟不一致时会写出互相矛盾的数据。
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), server_onupdate=func.now()
    )
