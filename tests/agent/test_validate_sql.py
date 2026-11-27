"""节点 7 ``validate_sql``：白名单表 / 列契约 / 只读闸门 / EXPLAIN。"""

from __future__ import annotations

from typing import Any

from app.agent.nodes import make_validate_sql_node
from app.agent.nodes.validate_sql import (
    MISSING_SENTINEL,
    parse_context_columns,
    validate_sql_text,
)
from app.agent.state import RecalledMetric, initial_state
from app.conf import get_meta_config
from app.conf.meta_config import MetricRules

CONTEXT = """【表信息】
- 表名: dwd_outpatient_visit (门诊就诊明细)

【字段信息】
- 字段: dwd_outpatient_visit.visit_id (bigint) -> 就诊流水号
- 字段: dwd_outpatient_visit.dept_name (varchar(64)) -> 就诊科室名称
- 字段: dwd_outpatient_visit.visit_date (date) -> 就诊日期

【指标口径】
- 指标: 门诊量 = COUNT(DISTINCT visit_id) (按就诊人次统计 | 单位: 人次 | 表: dwd_outpatient_visit)
"""

GOOD_SQL = (
    "SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量 "
    "FROM dwd_outpatient_visit "
    "WHERE visit_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01') "
    "GROUP BY dept_name"
)


class FakeMySQL:
    def __init__(self, plan: list[dict[str, Any]] | None = None, error: Exception | None = None):
        self.plan = (
            plan if plan is not None else [{"table": "dwd_outpatient_visit", "type": "range"}]
        )
        self.error = error
        self.explain_calls: list[str] = []

    async def explain(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        self.explain_calls.append(sql)
        if self.error is not None:
            raise self.error
        return self.plan


def state(sql: str, context: str = CONTEXT) -> dict:
    st = dict(initial_state("req-validate", "统计心内科上个月的门诊量", 2))
    st.update(sql=sql, context=context)
    return st


# --- 纯函数 -------------------------------------------------------------------


def test_parse_context_columns() -> None:
    assert parse_context_columns(CONTEXT) == {
        "dwd_outpatient_visit": {"visit_id", "dept_name", "visit_date"}
    }


def test_good_sql_passes() -> None:
    assert validate_sql_text(GOOD_SQL, CONTEXT) == ""


def test_empty_sql_rejected() -> None:
    assert "为空" in validate_sql_text("   ", CONTEXT)


def test_sentinel_sql_flagged_with_clear_reason() -> None:
    reason = validate_sql_text(f"SELECT '{MISSING_SENTINEL}' AS 说明", CONTEXT)
    assert "元数据不足" in reason


def test_non_select_rejected() -> None:
    reason = validate_sql_text("DELETE FROM dwd_outpatient_visit", CONTEXT)
    assert "只读校验未通过" in reason


def test_multiple_statements_rejected() -> None:
    reason = validate_sql_text(GOOD_SQL + "; SELECT 1", CONTEXT)
    assert "只读校验未通过" in reason


def test_table_outside_whitelist_rejected() -> None:
    sql = "SELECT 1 FROM tmp_ai_guess"
    reason = validate_sql_text(sql, CONTEXT)
    assert "白名单外的表" in reason and "tmp_ai_guess" in reason


def test_db_prefixed_whitelisted_table_allowed() -> None:
    sql = "SELECT COUNT(*) FROM hospital_dw.dwd_outpatient_visit"
    assert validate_sql_text(sql, CONTEXT) == ""


def test_bare_unknown_column_left_to_explain() -> None:
    """裸列名无法可靠归属到哪张表，静态规则不猜，交给 EXPLAIN 判。"""
    assert validate_sql_text("SELECT doctor_name FROM dwd_outpatient_visit", CONTEXT) == ""


def test_unknown_qualified_column_rejected() -> None:
    sql = "SELECT v.doctor_name FROM dwd_outpatient_visit AS v"
    reason = validate_sql_text(sql, CONTEXT)
    assert "不存在的列" in reason and "doctor_name" in reason


def test_alias_qualified_known_column_allowed() -> None:
    sql = "SELECT v.dept_name FROM dwd_outpatient_visit v GROUP BY v.dept_name"
    assert validate_sql_text(sql, CONTEXT) == ""


def test_string_literal_not_treated_as_identifier() -> None:
    # 取值里带点号也不能被当成 table.column
    sql = "SELECT dept_name FROM dwd_outpatient_visit WHERE dept_name = '心内科.门诊'"
    assert validate_sql_text(sql, CONTEXT) == ""


def test_join_alternative_table_allowed() -> None:
    sql = (
        "SELECT a.dept_name FROM dwd_outpatient_visit a "
        "JOIN dws_dept_monthly_ops b ON a.dept_name = b.dept_name"
    )
    # b 的列不在上下文里 -> 不做列校验，交给 EXPLAIN；表本身在白名单内
    assert validate_sql_text(sql, CONTEXT) == ""


def test_missing_from_clause_rejected() -> None:
    assert "FROM" in validate_sql_text("SELECT 1", CONTEXT)


# --- 节点行为 -----------------------------------------------------------------


async def test_node_passes_when_explain_ok() -> None:
    mysql = FakeMySQL()
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state(GOOD_SQL))  # type: ignore[arg-type]

    assert delta == {"sql_valid": True, "error": ""}
    assert mysql.explain_calls == [GOOD_SQL]


async def test_node_fails_when_explain_raises() -> None:
    mysql = FakeMySQL(error=RuntimeError("Unknown column 'x' in 'field list'"))
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state(GOOD_SQL))  # type: ignore[arg-type]

    assert delta["sql_valid"] is False
    assert delta["error"].startswith("EXPLAIN 失败")
    assert "Unknown column" in delta["error"]


async def test_node_skips_explain_when_rules_fail() -> None:
    mysql = FakeMySQL()
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(state("SELECT 1 FROM tmp_ai_guess"))  # type: ignore[arg-type]

    assert delta["sql_valid"] is False
    assert mysql.explain_calls == []  # 规则不过就不该碰数据库


# --- 口径校验（只告警，不阻断）------------------------------------------------


class CaliberMySQL(FakeMySQL):
    """在 ``FakeMySQL`` 上补一个元数据读取方法：口径必须回查 MySQL（实时）。"""

    def __init__(self, rows: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.rows = rows
        self.meta_calls = 0

    async def fetch_meta_metrics(self) -> list[dict[str, Any]]:
        self.meta_calls += 1
        if isinstance(self.rows, Exception):
            raise self.rows
        return list(self.rows)


CALIBER_ROWS = [
    {
        "metric_name": "门诊量",
        "expression": "COUNT(DISTINCT visit_id)",
        "caliber": "按就诊人次统计，包含已退号记录；同一天同一患者多次就诊计多次",
        "required_filters": "",
        "forbidden_filters": "is_refunded=0",
    }
]


def caliber_state(sql: str, warnings: list[str] | None = None) -> dict:
    st = state(sql)
    st["recalled_metrics"] = [
        RecalledMetric(
            name="门诊量",
            expression="COUNT(DISTINCT visit_id)",
            caliber="按就诊人次统计，包含已退号记录；同一天同一患者多次就诊计多次",
            unit="人次",
            table="dwd_outpatient_visit",
        )
    ]
    if warnings:
        st["warnings"] = list(warnings)
    return st


async def test_caliber_conflict_warns_but_still_valid() -> None:
    """COUNT(*) 冒充门诊量：必须提示，但不能把查询打回重写。"""
    mysql = CaliberMySQL(CALIBER_ROWS)
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]
    sql = "SELECT dept_name AS 科室, COUNT(*) AS 门诊量 FROM dwd_outpatient_visit GROUP BY 1"

    delta = await node(caliber_state(sql))  # type: ignore[arg-type]

    assert delta["sql_valid"] is True
    assert delta["error"] == ""
    assert len(delta["warnings"]) == 1
    assert "门诊量" in delta["warnings"][0]
    assert "登记口径" in delta["warnings"][0]
    assert mysql.meta_calls == 1


async def test_caliber_ok_produces_no_warning() -> None:
    mysql = CaliberMySQL(CALIBER_ROWS)
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(caliber_state(GOOD_SQL))  # type: ignore[arg-type]

    assert delta == {"sql_valid": True, "error": ""}


async def test_caliber_switch_off_skips_lookup() -> None:
    """线上出问题时的回退开关：关掉后连 MySQL 都不查。"""
    mysql = CaliberMySQL(CALIBER_ROWS)
    # 只换开关，其余（白名单等）沿用真实配置，否则会被「白名单外」拦在前面
    meta = get_meta_config().model_copy(
        update={"metric_rules": MetricRules(check_caliber=False)}
    )
    node = make_validate_sql_node(mysql, meta=meta)  # type: ignore[arg-type]

    delta = await node(caliber_state(GOOD_SQL))  # type: ignore[arg-type]

    assert delta == {"sql_valid": True, "error": ""}
    assert mysql.meta_calls == 0


async def test_caliber_lookup_failure_is_silent() -> None:
    """元数据读不到时，口径校验整体跳过——不能因为它让查询失败。"""
    mysql = CaliberMySQL(RuntimeError("metadata table is gone"))
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]

    delta = await node(caliber_state(GOOD_SQL))  # type: ignore[arg-type]

    assert delta == {"sql_valid": True, "error": ""}


async def test_caliber_warning_is_deduped_across_retries() -> None:
    """fix_sql 回环会重复调用本节点，同一句提示不能出现多遍。"""
    mysql = CaliberMySQL(CALIBER_ROWS)
    node = make_validate_sql_node(mysql)  # type: ignore[arg-type]
    sql = "SELECT COUNT(*) AS 门诊量 FROM dwd_outpatient_visit"
    first = await node(caliber_state(sql))  # type: ignore[arg-type]
    assert len(first["warnings"]) == 1

    existing = list(first["warnings"])
    second = await node(caliber_state(sql, warnings=existing))  # type: ignore[arg-type]
    assert "warnings" not in second  # 已经在 state 里，不重复追加
