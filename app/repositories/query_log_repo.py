"""审计表仓储：只负责把一条记录写进去。

刻意**不**复用 :class:`MySQLRepository`：

- 那个类的职责是「业务库读取 + 元数据写入」，审计是运行日志，混进去会让
  「一次查询用一次事务」的边界变模糊；
- 主查询失败时连接可能已处于异常状态，审计必须能用**干净**的会话写入，
  否则会出现「查询失败了、审计也写不进去」的双重丢失。

异常由调用方（``QueryService``）吞掉：审计是增强项，不能反过来影响问数。
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.audit import QueryLog

__all__ = ["SENSITIVE_COLUMN_TOKENS", "QueryLogRepo"]


#: 结果预览里必须整列丢弃的字段（不是掩码：``张*伟`` 仍然能对到人）
SENSITIVE_COLUMN_TOKENS = (
    "patient_id",
    "patient_name",
    "id_card",
    "phone",
    "姓名",
    "身份证",
    "手机号",
)


class QueryLogRepo:
    """``query_log`` 的写入入口。"""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        timeout: float = 3.0,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._timeout = timeout

    async def insert(self, record: dict[str, Any]) -> None:
        """写一条审计记录；失败直接抛，由调用方决定是否降级。"""
        async with asyncio.timeout(self._timeout):
            async with self._sessionmaker() as session:
                await session.execute(insert(QueryLog).values(**record))
                await session.commit()
