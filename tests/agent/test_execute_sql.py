"""节点 9 ``execute_sql``：校验闸门、行数截断、仓储异常归一。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.nodes import make_execute_sql_node
from app.agent.nodes._shared import fuzzy_like_patterns
from app.agent.state import QueryResult, initial_state
from app.conf import get_app_config
from app.repositories.base import QueryExecutionError, ReadOnlyViolation, RepositoryError

GOOD_SQL = (
    "SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量 "
    "FROM dwd_outpatient_visit GROUP BY dept_name"
)

ROWS = [
    {"科室": "心血管内科", "门诊量": 3},
    {"科室": "呼吸内科", "门诊量": 1},
]


class FakeMySQL:
    """只实现节点用到的 ``execute_query``，记录传入的 ``max_rows``。"""

    def __init__(
        self,
        result: QueryResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.result = (
            result
            if result is not None
            else QueryResult(columns=["科室", "门诊量"], rows=ROWS, row_count=len(ROWS))
        )
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def execute_query(
        self,
        sql: str,
        params: Any = None,
        *,
        max_rows: int | None = None,
    ) -> QueryResult:
        self.calls.append({"sql": sql, "max_rows": max_rows})
        if self.error is not None:
            raise self.error
        return self.result


def state(**overrides: Any) -> dict:
    st = dict(initial_state("req-exec", "统计心内科上个月的门诊量", 2))
    st.update(sql=GOOD_SQL, sql_valid=True, error="")
    st.update(overrides)
    return st


# --- 正常路径 -----------------------------------------------------------------


async def test_execute_returns_rows_and_clears_error() -> None:
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state(error="上一次的残留错误"))

    result: QueryResult = delta["result"]
    assert isinstance(result, QueryResult)
    assert result.columns == ["科室", "门诊量"]
    assert result.rows[0]["门诊量"] == 3
    assert result.row_count == 2
    assert result.truncated is False
    assert delta["error"] == ""
    assert mysql.calls[0]["sql"] == GOOD_SQL


async def test_default_max_rows_comes_from_config() -> None:
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql)  # type: ignore[arg-type]

    await node(state())

    assert mysql.calls[0]["max_rows"] == get_app_config().agent.max_result_rows


async def test_max_rows_override_is_passed_down() -> None:
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql, max_rows=50)  # type: ignore[arg-type]

    await node(state())

    assert mysql.calls[0]["max_rows"] == 50


async def test_truncated_flag_is_propagated() -> None:
    """仓储判定截断后，节点必须把标记透传给上层（SSE/前端要提示「结果不全」）。"""
    mysql = FakeMySQL(
        result=QueryResult(
            columns=["科室"], rows=[{"科室": "心血管内科"}], row_count=1, truncated=True
        )
    )
    node = make_execute_sql_node(mysql, max_rows=1)  # type: ignore[arg-type]

    delta = await node(state())

    assert delta["result"].truncated is True
    assert delta["error"] == ""


# --- 闸门与失败路径 -----------------------------------------------------------


async def test_empty_sql_skips_database() -> None:
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state(sql="   ", sql_valid=False))

    assert "SQL 为空" in delta["error"]
    assert delta["result"] == QueryResult()
    assert mysql.calls == []


async def test_unvalidated_sql_is_refused() -> None:
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state(sql_valid=False, error="访问了白名单外的表：tmp_ai_guess"))

    assert "拒绝执行" in delta["error"]
    assert "tmp_ai_guess" in delta["error"]  # 上游原因要原样带给调用方
    assert mysql.calls == []


async def test_unvalidated_can_be_allowed_explicitly() -> None:
    """人工排查场景：``require_valid=False`` 才允许跳过校验闸门。"""
    mysql = FakeMySQL()
    node = make_execute_sql_node(mysql, require_valid=False)  # type: ignore[arg-type]

    delta = await node(state(sql_valid=False))

    assert delta["error"] == ""
    assert len(mysql.calls) == 1


@pytest.mark.parametrize(
    ("error", "prefix"),
    [
        (ReadOnlyViolation("禁止多语句（检测到语句分隔符 ;）"), "SQL 执行失败"),
        (QueryExecutionError("(1146, \"Table 'x' doesn't exist\")"), "SQL 执行失败"),
        (RepositoryError("连接已关闭"), "SQL 执行失败"),
        (RuntimeError("driver boom"), "SQL 执行异常"),
    ],
)
async def test_repository_errors_become_readable_message(error: Exception, prefix: str) -> None:
    node = make_execute_sql_node(FakeMySQL(error=error))  # type: ignore[arg-type]

    delta = await node(state())

    assert delta["error"].startswith(prefix)
    assert str(error) in delta["error"]
    assert delta["result"] == QueryResult()


async def test_error_message_is_truncated() -> None:
    long_error = "x" * 1000
    node = make_execute_sql_node(FakeMySQL(error=QueryExecutionError(long_error)))  # type: ignore[arg-type]

    delta = await node(state())

    assert len(delta["error"]) < 400
    assert delta["error"].endswith("xxx")


# --- 模糊匹配告警 -------------------------------------------------------------


async def test_fuzzy_like_produces_warning() -> None:
    """LIKE '%科%' 的结果不是"就是这几个科室"，必须让用户知道是模糊匹配。"""
    node = make_execute_sql_node(FakeMySQL())  # type: ignore[arg-type]
    fuzzy_sql = (
        "SELECT dept_name, COUNT(*) AS n FROM dwd_outpatient_visit "
        "WHERE dept_name LIKE '%科%' GROUP BY dept_name"
    )

    delta = await node(state(sql=fuzzy_sql))

    assert delta["warnings"] == ["结果按「科」近似匹配得出，可能包含名称相近但不相关的记录。"]
    assert delta["result"].row_count == 2  # 结果本身照常返回


async def test_exact_match_produces_no_warning() -> None:
    """精确等值查询不该有任何提示，否则每条结果都挂一条警告，等于没提示。"""
    node = make_execute_sql_node(FakeMySQL())  # type: ignore[arg-type]
    exact_sql = GOOD_SQL.replace("GROUP BY", "WHERE dept_name = '心血管内科' GROUP BY")

    delta = await node(state(sql=exact_sql))

    assert "warnings" not in delta


def test_fuzzy_like_patterns_only_takes_two_sided_wildcards() -> None:
    """只有两侧都通配才算"包含匹配"；前缀匹配 ``'科%'`` 不在此列。"""
    assert fuzzy_like_patterns("WHERE a LIKE '%科%'") == ["科"]
    assert fuzzy_like_patterns('WHERE a like "%门诊%"') == ["门诊"]
    assert fuzzy_like_patterns("WHERE a LIKE '科%'") == []
    assert fuzzy_like_patterns("WHERE a = '心血管内科'") == []
    assert fuzzy_like_patterns("") == []
