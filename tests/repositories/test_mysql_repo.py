"""MySQL 仓储测试：只读闸门、结果集转换、截断、超时、元数据批量写入。"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.repositories import (
    InvalidIdentifierError,
    MySQLRepository,
    QueryExecutionError,
    QueryTimeoutError,
    ReadOnlyViolation,
    assert_readonly_sql,
    is_readonly_sql,
)
from tests.repositories.conftest import (
    FakeResult,
    FakeSession,
    FakeSessionMaker,
    compiled,
    row_of,
)

# --- 只读闸门 ----------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select * from dwd_outpatient_visit",
        "SELECT 1;",  # 尾部空语句分隔符容忍
        "  /*+ MAX_EXECUTION_TIME(5000) */ SELECT 1",
        "WITH t AS (SELECT 1) SELECT * FROM t",
        "SELECT * FROM t WHERE action = 'delete'",  # 字面量里的关键字不误判
        "SELECT * FROM t WHERE name = 'a;b'",  # 字面量里的分号不误判
        "SELECT `update` FROM t",  # 反引号标识符
        "SELECT COUNT(*) FROM t -- 注释里写 DROP TABLE 也没事",
        "SELECT a FROM t # 井号注释",
    ],
)
def test_readonly_gate_accepts(sql: str) -> None:
    assert is_readonly_sql(sql) is True
    assert assert_readonly_sql(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM t",
        "UPDATE t SET a = 1",
        "INSERT INTO t VALUES (1)",
        "REPLACE INTO t VALUES (1)",
        "DROP TABLE t",
        "TRUNCATE TABLE t",
        "CREATE TABLE x (id int)",
        "SELECT 1; DELETE FROM t",  # 多语句
        "WITH x AS (SELECT 1) DELETE FROM t",  # CTE 包着写操作
        "SELECT * FROM t FOR UPDATE",  # 加锁读
        "SELECT * FROM t LOCK IN SHARE MODE",
        "SELECT * INTO OUTFILE '/tmp/a' FROM t",
        "EXPLAIN SELECT 1",  # EXPLAIN 走 explain()，不走读通道
        "",
        "   ",
    ],
)
def test_readonly_gate_rejects(sql: str) -> None:
    with pytest.raises(ReadOnlyViolation):
        assert_readonly_sql(sql)
    assert is_readonly_sql(sql) is False


def test_readonly_gate_keeps_hint_and_strips_trailing_semicolon() -> None:
    sql = "  /*+ MAX_EXECUTION_TIME(1000) */ SELECT 1 ;  "
    body = assert_readonly_sql(sql)
    assert body.startswith("/*+ MAX_EXECUTION_TIME(1000) */")
    assert not body.endswith(";")


# --- 读路径 ------------------------------------------------------------------


async def test_execute_query_returns_query_result(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(
        ["dept", "visits"],
        [row_of({"dept": "心内科", "visits": 1287})],
    )

    result = await repo.execute_query("SELECT dept, visits FROM t")

    assert result.columns == ["dept", "visits"]
    assert result.row_count == 1
    assert result.rows[0]["dept"] == "心内科"
    assert result.truncated is False


async def test_execute_query_binds_params_and_uses_text(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    await repo.execute_query("SELECT * FROM t WHERE dept = :dept", {"dept": "心内科"})

    statement, params = session.executed[0]
    assert str(statement) == "SELECT * FROM t WHERE dept = :dept"
    assert params == {"dept": "心内科"}  # 走绑定参数，未拼进 SQL


async def test_execute_query_truncates_at_max_rows(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(
        ["id"], [row_of({"id": i}) for i in range(4)]
    )

    result = await repo.execute_query("SELECT id FROM t", max_rows=3)

    assert result.row_count == 3
    assert result.truncated is True


async def test_execute_query_without_truncation_when_exactly_limit(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(
        ["id"], [row_of({"id": i}) for i in range(3)]
    )

    result = await repo.execute_query("SELECT id FROM t", max_rows=3)

    assert result.row_count == 3
    assert result.truncated is False


async def test_execute_query_converts_datetime_and_bytes(mysql_repo: Any) -> None:
    from datetime import date

    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(
        ["stat_date", "raw"], [row_of({"stat_date": date(2026, 11, 1), "raw": b"\x01\xff"})]
    )

    result = await repo.execute_query("SELECT stat_date, raw FROM t")

    assert result.rows[0]["stat_date"] == "2026-11-01"  # JSON 可序列化
    assert result.rows[0]["raw"] == "01ff"


async def test_execute_query_maps_positional_rows(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(["a", "b"], [(1, "x")])

    result = await repo.execute_query("SELECT a, b FROM t")

    assert result.rows == [{"a": 1, "b": "x"}]


async def test_execute_query_rejects_writes_before_touching_db(mysql_repo: Any) -> None:
    repo, session = mysql_repo

    with pytest.raises(ReadOnlyViolation):
        await repo.execute_query("DELETE FROM dwd_outpatient_visit")

    assert session.executed == []  # 一条语句都没发出去


async def test_execute_query_wraps_sqlalchemy_error(mysql_repo: Any) -> None:
    repo, session = mysql_repo

    def boom(statement: Any, params: dict[str, Any]) -> FakeResult:
        raise SQLAlchemyError("Table 't' doesn't exist")

    session._result_factory = boom

    with pytest.raises(QueryExecutionError) as exc:
        await repo.execute_query("SELECT * FROM t")
    assert "doesn't exist" in str(exc.value)
    assert isinstance(exc.value.__cause__, SQLAlchemyError)


async def test_execute_query_times_out(meta: Any) -> None:
    session = FakeSession(lambda stmt, params: FakeResult(["a"], [row_of({"a": 1})], delay=0.3))
    repo = MySQLRepository(
        FakeSessionMaker(session),  # type: ignore[arg-type]
        meta=meta,
        timeout_seconds=0.05,
    )

    with pytest.raises(QueryTimeoutError):
        await repo.execute_query("SELECT a FROM t")


async def test_explain_prefixes_statement(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    session._result_factory = lambda stmt, params: FakeResult(
        ["id", "select_type", "table"],
        [row_of({"id": 1, "select_type": "SIMPLE", "table": "dwd_outpatient_visit"})],
    )

    plan = await repo.explain("SELECT * FROM dwd_outpatient_visit")

    assert plan[0]["table"] == "dwd_outpatient_visit"
    statement, _ = session.executed[0]
    assert str(statement).startswith("EXPLAIN SELECT")


async def test_explain_rejects_write_statement(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    with pytest.raises(ReadOnlyViolation):
        await repo.explain("DELETE FROM t")
    assert session.executed == []


# --- 写路径（元数据） ----------------------------------------------------------


async def test_bulk_upsert_builds_on_duplicate_key_update(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    rows = [
        {"table_name": "dwd_outpatient_visit", "column_name": "dept_name"},
        {"table_name": "dwd_outpatient_visit", "column_name": "visit_date"},
    ]

    affected = await repo.bulk_upsert(
        "meta_field", rows, update_columns=["table_name"], chunk_size=10
    )

    # 假驱动的 rowcount 恒为 1，因此这里断言的是「批次数」，不是行数
    assert affected == 1
    statement, _ = session.executed[0]
    sql = compiled(statement)
    assert "INSERT INTO meta_field" in sql
    assert "ON DUPLICATE KEY UPDATE table_name = VALUES(table_name)" in sql
    assert session.commits == 1


async def test_bulk_upsert_chunks_rows(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    rows = [{"column_name": f"c{i}"} for i in range(5)]

    affected = await repo.bulk_upsert("meta_field", rows, chunk_size=2)

    assert len(session.executed) == 3  # 2 + 2 + 1
    assert affected == 3


async def test_bulk_upsert_without_update_columns_is_plain_insert(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    await repo.bulk_upsert("meta_value", [{"field": "dept", "value": "心内科"}])

    sql = compiled(session.executed[0][0])
    assert "ON DUPLICATE KEY UPDATE" not in sql


async def test_bulk_upsert_rejects_non_metadata_table(mysql_repo: Any) -> None:
    repo, session = mysql_repo

    with pytest.raises(InvalidIdentifierError) as exc:
        await repo.bulk_upsert("users", [{"id": 1}])
    assert "只允许写元数据表" in str(exc.value)
    assert session.executed == []


@pytest.mark.parametrize(
    "table",
    ["meta_field; DROP TABLE x", "meta field", "1meta", "meta_field--"],
)
async def test_bulk_upsert_rejects_bad_identifiers(mysql_repo: Any, table: str) -> None:
    repo, _ = mysql_repo
    with pytest.raises(InvalidIdentifierError):
        await repo.bulk_upsert(table, [{"a": 1}])


async def test_bulk_upsert_rejects_bad_column(mysql_repo: Any) -> None:
    repo, _ = mysql_repo
    with pytest.raises(InvalidIdentifierError):
        await repo.bulk_upsert("meta_field", [{"col`umn": 1}])


async def test_bulk_upsert_rejects_inconsistent_rows(mysql_repo: Any) -> None:
    repo, _ = mysql_repo
    with pytest.raises(InvalidIdentifierError):
        await repo.bulk_upsert("meta_field", [{"a": 1}, {"b": 2}])


async def test_bulk_upsert_empty_rows_is_noop(mysql_repo: Any) -> None:
    repo, session = mysql_repo
    assert await repo.bulk_upsert("meta_field", []) == 0
    assert session.executed == []


async def test_bulk_upsert_metrics_uses_config_table(mysql_repo: Any, meta: Any) -> None:
    repo, session = mysql_repo
    await repo.bulk_upsert_metrics([{"metric_name": "门诊量"}])

    sql = compiled(session.executed[0][0])
    assert f"INSERT INTO {meta.source.metric_table}" in sql
