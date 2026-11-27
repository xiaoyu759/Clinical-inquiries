"""审计表 ORM：``query_log``（一次问数一行）。

**不继承** :class:`app.models.base.Base`，理由有两个：

1. 元数据层有「DDL 与 ORM 必须逐列一致」的严格测试（``META_MODELS``），
   审计表不属于知识库契约，混进去会让那条测试的语义变模糊；
2. ``create_meta_tables()`` 会用 ``Base.metadata`` 建表，若混用会在
   ``init_meta_db`` 里顺带建出审计表——名字叫「元数据初始化」却建了审计表，很误导。

因此这里用独立的 ``AuditBase``，建表走 ``docker/mysql/init/03_query_log.sql``
或 ``app/scripts/init_query_log.py``，两条路径读的是同一份 SQL。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Integer, MetaData, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.models.base import NAMING_CONVENTION

__all__ = ["AUDIT_MODELS", "AuditBase", "QueryLog"]


class AuditBase(DeclarativeBase):
    """审计表的元数据容器，与知识库的 ``Base`` 完全隔离。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class QueryLog(AuditBase):
    """一次问数的审计记录。

    列顺序与 ``03_query_log.sql`` 严格一致（测试会比对），改动时两边同步。
    """

    __tablename__ = "query_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    question: Mapped[str] = mapped_column(String(1000), nullable=False)
    final_sql: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sql_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: success / no_result / error / timeout / cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    #: 列名用 ``result_columns`` 而不是 ``columns``：后者在部分客户端的 SQL 解析里
    #: 容易与 information_schema 的表名混淆，多两个字母换来零歧义。
    result_columns: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rows_preview: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    warnings: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


AUDIT_MODELS: tuple[type, ...] = (QueryLog,)
