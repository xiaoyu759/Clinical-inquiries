"""MySQL 仓储：全项目唯一允许出现 SQL 文本的地方。

两层安全边界：

1. **只读闸门** ``assert_readonly_sql()``：本文件是唯一定义处，节点 7
   ``validate_sql`` 直接复用同一函数，避免「仓储一套规则、校验节点另一套」的漂移。
   规则：单语句、首个关键字必须是 ``SELECT`` / ``WITH``、屏蔽注释与字符串字面量后
   扫描写关键字（``INSERT/UPDATE/DELETE/...``）、``INTO``、加锁读（``FOR UPDATE``）。
2. **写路径白名单**：``bulk_upsert`` 只允许写 ``meta_config.source`` 登记的三张
   元数据表（metric/field/value），表名与列名走标识符正则校验，杜绝拼接注入。

所有参数一律走 SQLAlchemy ``text()`` 的绑定参数，不在 Python 里拼字符串。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import Column, MetaData, Table, Text, select, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.state import QueryResult
from app.conf import MetaConfig, get_app_config, get_meta_config
from app.core import logger
from app.models import MetaField, MetaMetric, MetaValue
from app.repositories.base import (
    BaseRepository,
    InvalidIdentifierError,
    QueryExecutionError,
    QueryTimeoutError,
    ReadOnlyViolation,
    chunked,
)

__all__ = ["MySQLRepository", "assert_readonly_sql", "is_readonly_sql"]


# --- 只读闸门 ----------------------------------------------------------------

# 注释：/* */ 、-- 行注释、# 行注释
_COMMENT_RE = re.compile(r"/\*.*?\*/|--[^\n]*|#[^\n]*", re.S)
# 字符串字面量（'' 与 "" 两种，支持反斜杠转义）
_STRING_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"", re.S)
# 反引号标识符
_BACKTICK_RE = re.compile(r"`[^`]*`")
_FIRST_TOKEN_RE = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)")

_READONLY_LEADERS = frozenset({"select", "with"})

# 屏蔽字面量后再匹配，避免 `WHERE action = 'delete'` 这类误判
_FORBIDDEN_RE = re.compile(
    r"\b(?:insert|update|delete|replace|merge|create|alter|drop|truncate|rename"
    r"|grant|revoke|call|do|handler|load|into|outfile|dumpfile|lock|unlock"
    r"|set|begin|commit|rollback|savepoint|prepare|execute|deallocate"
    r"|flush|kill|shutdown|sleep|benchmark)\b",
    re.I,
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

# 动态构造的 Table 只用于生成绑定参数，缓存避免每次 upsert 重建
_TABLE_CACHE: dict[tuple[str, tuple[str, ...]], Table] = {}


def _mask_literals(sql: str) -> str:
    """把注释、字符串、反引号标识符内容替换为空，只保留结构用于安全扫描。"""
    masked = _COMMENT_RE.sub(" ", sql)
    masked = _STRING_RE.sub("''", masked)
    return _BACKTICK_RE.sub("``", masked)


def assert_readonly_sql(sql: str) -> str:
    """校验并归一化只读 SQL，返回去掉尾部空语句分隔符的可执行文本。

    通过返回的文本才可以送进数据库；不可修改任意 SQL 的其余部分，
    这样注释里的优化器 hint（``/*+ MAX_EXECUTION_TIME */``）能被保留。
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ReadOnlyViolation("SQL 为空")

    body = sql.strip()
    while body.endswith(";"):
        body = body[:-1].rstrip()
    if not body:
        raise ReadOnlyViolation("SQL 为空")

    masked = _mask_literals(body)
    if ";" in masked:
        raise ReadOnlyViolation("禁止多语句（检测到语句分隔符 ;）")

    first = _FIRST_TOKEN_RE.match(masked)
    if first is None or first.group(1).lower() not in _READONLY_LEADERS:
        got = first.group(1) if first else "<空>"
        raise ReadOnlyViolation(f"只允许 SELECT / WITH 开头的只读语句，收到 {got.upper()}")

    forbidden = _FORBIDDEN_RE.search(masked)
    if forbidden is not None:
        raise ReadOnlyViolation(f"只读语句中禁止出现关键字 {forbidden.group(0).upper()}")

    return body


def is_readonly_sql(sql: str) -> bool:
    """不抛异常的版本，供 validate_sql 做规则判断。"""
    try:
        assert_readonly_sql(sql)
    except ReadOnlyViolation:
        return False
    return True


def _assert_identifier(name: str) -> str:
    candidate = name.strip().strip("`")
    if not _IDENTIFIER_RE.match(candidate):
        raise InvalidIdentifierError(f"非法标识符: {name!r}")
    return candidate


def _json_safe(value: Any) -> Any:
    """把 DB 驱动返回值转换为可 JSON 序列化的值（SSE 直接透传）。"""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def _row_to_dict(row: Any, columns: Sequence[str]) -> dict[str, Any]:
    mapping = getattr(row, "_mapping", None)
    if mapping is not None:
        return {str(key): _json_safe(value) for key, value in mapping.items()}
    return {name: _json_safe(value) for name, value in zip(columns, row, strict=False)}


def _build_table(table: str, columns: Sequence[str]) -> Table:
    key = (table, tuple(columns))
    cached = _TABLE_CACHE.get(key)
    if cached is not None:
        return cached
    # 类型仅用于生成绑定参数，不会执行 DDL；元数据列都是字符串/文本
    table_obj = Table(table, MetaData(), *[Column(c, Text()) for c in columns])
    _TABLE_CACHE[key] = table_obj
    return table_obj


# --- 仓储 --------------------------------------------------------------------


class MySQLRepository(BaseRepository[async_sessionmaker[AsyncSession]]):
    """只暴露「读结果集 / EXPLAIN / 批量写元数据」三件事。"""

    name = "mysql"

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        meta: MetaConfig | None = None,
        max_rows: int | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        super().__init__(sessionmaker)
        cfg = get_app_config()
        self._meta = meta or get_meta_config()
        self._max_rows = max_rows or cfg.agent.max_result_rows
        self._timeout = timeout_seconds or cfg.agent.query_timeout_seconds
        self._writable_tables = {
            t.strip().strip("`").lower()
            for t in (
                self._meta.source.metric_table,
                self._meta.source.field_table,
                self._meta.source.value_table,
            )
        }

    # --- 读 ---

    async def execute_query(
        self,
        sql: str,
        params: Mapping[str, Any] | None = None,
        *,
        max_rows: int | None = None,
    ) -> QueryResult:
        """执行只读查询，返回带列名/行数/截断标记的 :class:`QueryResult`。

        ``max_rows`` 缺省取 ``app_config.agent.max_result_rows``；多取一行用于
        判断是否截断，避免「正好等于上限」被误判。
        """
        body = assert_readonly_sql(sql)
        limit = max_rows if max_rows is not None else self._max_rows
        columns, rows, truncated = await self._fetch(body, params, limit)
        if truncated:
            logger.warning("查询结果被截断 | limit={} columns={}", limit, columns)
        return QueryResult(columns=columns, rows=rows, row_count=len(rows), truncated=truncated)

    async def explain(
        self, sql: str, params: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """对已通过只读校验的语句执行 ``EXPLAIN``，供节点 7 判定可执行性。

        ``EXPLAIN`` 本身是独立命令，无法用绑定参数表达被解释的语句，因此在
        ``assert_readonly_sql`` 通过后拼接前缀——拼接对象已被证明是单条只读语句。
        """
        body = assert_readonly_sql(sql)
        _, rows, _ = await self._fetch(f"EXPLAIN {body}", params, 0)
        return rows

    # --- 元数据读取（供 app/services/meta_kb 构建知识库） ---

    async def fetch_meta_fields(self) -> list[dict[str, Any]]:
        """读取启用的字段元数据，按表名/列名排序，保证构建顺序稳定。"""
        return await self._fetch_orm(
            select(MetaField)
            .where(MetaField.status == 1)
            .order_by(MetaField.table_name, MetaField.column_name)
        )

    async def fetch_meta_metrics(self) -> list[dict[str, Any]]:
        """读取启用的指标元数据。无口径（``caliber`` 为空）的记录也读出来，
        由构建脚本按 ``metric_rules.require_caliber`` 决定是否跳过——
        过滤规则属于业务判断，不该埋在 SQL 里。"""
        return await self._fetch_orm(
            select(MetaMetric).where(MetaMetric.status == 1).order_by(MetaMetric.metric_name)
        )

    async def fetch_meta_values(self) -> list[dict[str, Any]]:
        """读取启用的字段取值。"""
        return await self._fetch_orm(
            select(MetaValue)
            .where(MetaValue.status == 1)
            .order_by(MetaValue.field_name, MetaValue.field_value)
        )

    async def _fetch_orm(self, statement: Any) -> list[dict[str, Any]]:
        """执行 ORM ``select()`` 并返回纯字典。

        用 ORM 语句而不是手写 ``SELECT ...``：列名只有一处定义（模型），
        改列时不会出现「模型改了、SQL 没改」的静默错位。
        返回 dict 而非 ORM 实例，是为了让调用方拿到的对象与会话生命周期无关。
        """
        try:
            async with asyncio.timeout(self._timeout):
                async with self._client() as session:
                    result = await session.execute(statement)
                    # 注意：select(Entity) 的结果集是「一个实体列」，其 mappings() 的键
                    # 是实体名（如 "MetaField"）而不是列名，值的类型是 ORM 实例。
                    # 因此这里走 scalars() + mapper.column_attrs 逐列取值，
                    # 既保留「列定义只有模型一处」的好处，又能拿到纯 dict。
                    objects = result.scalars().all()
                    return [
                        {
                            attr.key: _json_safe(getattr(obj, attr.key))
                            for attr in sa_inspect(obj).mapper.column_attrs
                        }
                        for obj in objects
                    ]
        except TimeoutError as exc:
            logger.warning("元数据读取超时 | timeout={}s", self._timeout)
            raise QueryTimeoutError(f"元数据读取超时（>{self._timeout}s）") from exc
        except SQLAlchemyError as exc:
            logger.warning("元数据读取失败 | error={}", exc)
            raise QueryExecutionError(str(exc)) from exc

    async def _fetch(
        self,
        body: str,
        params: Mapping[str, Any] | None,
        limit: int,
    ) -> tuple[list[str], list[dict[str, Any]], bool]:
        stmt = text(body)
        bound = dict(params) if params else {}
        try:
            async with asyncio.timeout(self._timeout):
                async with self._client() as session:
                    result = await session.execute(stmt, bound)
                    columns = [str(column) for column in result.keys()]
                    if limit > 0:
                        fetched = list(result.fetchmany(limit + 1))
                        truncated = len(fetched) > limit
                        fetched = fetched[:limit]
                    else:
                        fetched = list(result.fetchall())
                        truncated = False
        except TimeoutError as exc:
            logger.warning("查询超时 | timeout={}s", self._timeout)
            raise QueryTimeoutError(f"查询超时（>{self._timeout}s）") from exc
        except SQLAlchemyError as exc:
            logger.warning("查询失败 | error={}", exc)
            raise QueryExecutionError(str(exc)) from exc

        return columns, [_row_to_dict(row, columns) for row in fetched], truncated

    # --- 写（仅元数据表） ---

    async def bulk_upsert(
        self,
        table: str,
        rows: Sequence[Mapping[str, Any]],
        *,
        update_columns: Sequence[str] | None = None,
        chunk_size: int = 500,
    ) -> int:
        """批量写入元数据；``update_columns`` 非空时生成 ON DUPLICATE KEY UPDATE。

        返回驱动报告的受影响行数（MySQL 对「更新」计 2 行，故不等于写入条数）。
        """
        if not rows:
            return 0

        table_name = self._assert_writable_table(table)
        columns = [_assert_identifier(str(key)) for key in rows[0]]
        if not columns:
            raise InvalidIdentifierError("元数据行没有任何列")

        for row in rows:
            if {str(key) for key in row} != set(columns):
                raise InvalidIdentifierError("批量写入的各行列集合不一致")

        update_cols = [_assert_identifier(str(c)) for c in (update_columns or [])]
        missing = set(update_cols) - set(columns)
        if missing:
            raise InvalidIdentifierError(f"更新列不存在: {sorted(missing)}")

        table_obj = _build_table(table_name, columns)
        total = 0
        async with self._client() as session:
            for batch in chunked([dict(row) for row in rows], chunk_size):
                stmt = mysql_insert(table_obj).values(batch)
                if update_cols:
                    stmt = stmt.on_duplicate_key_update({c: stmt.inserted[c] for c in update_cols})
                result = await session.execute(stmt)
                total += result.rowcount or 0
            await session.commit()

        logger.info("元数据写入完成 | table={} rows={} affected={}", table_name, len(rows), total)
        return total

    async def bulk_upsert_metrics(self, rows: Sequence[Mapping[str, Any]], **kwargs: Any) -> int:
        return await self.bulk_upsert(self._meta.source.metric_table, rows, **kwargs)

    async def bulk_upsert_fields(self, rows: Sequence[Mapping[str, Any]], **kwargs: Any) -> int:
        return await self.bulk_upsert(self._meta.source.field_table, rows, **kwargs)

    async def bulk_upsert_values(self, rows: Sequence[Mapping[str, Any]], **kwargs: Any) -> int:
        return await self.bulk_upsert(self._meta.source.value_table, rows, **kwargs)

    def _assert_writable_table(self, table: str) -> str:
        name = _assert_identifier(table)
        if name.lower() not in self._writable_tables:
            raise InvalidIdentifierError(
                f"只允许写元数据表 {sorted(self._writable_tables)}，拒绝写入 {name}"
            )
        return name
