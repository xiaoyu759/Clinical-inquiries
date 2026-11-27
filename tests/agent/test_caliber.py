"""口径校验的单元测试。

用例集刻意用**真实的 SQL 变体**（日志里实际出现过的写法），而不是
``COUNT(DISTINCT id)`` 这种教科书示例——口径校验的价值全在「写法差异」上，
用理想化输入测等于没测。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agent.nodes._caliber import (
    Aggregate,
    MetricRule,
    build_metric_rules,
    caliber_messages,
    check_sql_caliber,
    extract_aggregates,
)

#: 口径与 ``init_meta_db.DEMO_METRICS`` 完全一致，避免测试与种子数据脱节
OUTPATIENT = MetricRule(
    name="门诊量",
    expression="COUNT(DISTINCT visit_id)",
    caliber="按就诊人次统计，包含已退号记录；同一天同一患者多次就诊计多次",
    forbidden_filters="is_refunded=0",
)

REVENUE = MetricRule(
    name="门诊收入",
    expression="SUM(total_fee)",
    caliber="就诊总费用合计，含挂号费与诊疗费，不含已退号记录",
    required_filters="is_refunded=0",
)

LOS = MetricRule(
    name="平均住院日",
    expression="AVG(los_days)",
    caliber="出院患者住院天数均值，排除当日入院当日出院记录",
    required_filters="los_days>0",
)

PREFIX = "hospital_dw.dwd_outpatient_visit"


def _state(sql: str, metrics: list[MetricRule]) -> dict[str, str]:
    return {check.metric: check.state for check in check_sql_caliber(sql, metrics)}


# --- 归一化：同一件事的不同写法必须判成 ok ----------------------------------


def test_full_sql_with_db_prefix_is_ok() -> None:
    """日志里的真实形态：库名 + 表名 + 反引号齐全。"""
    sql = (
        f"select `{PREFIX}`.`dept_name` AS `科室`, "
        f"count(distinct `{PREFIX}`.`visit_id`) AS `门诊量` "
        f"from `{PREFIX}` group by 1"
    )
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "ok"}


def test_table_alias_is_ok() -> None:
    sql = (
        "SELECT v.dept_name AS 科室, COUNT(DISTINCT v.visit_id) AS 门诊量 "
        "FROM dwd_outpatient_visit v GROUP BY 1"
    )
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "ok"}


def test_case_insensitive_is_ok() -> None:
    sql = "select CoUnT(DiStInCt ViSiT_Id) as 门诊量 from dwd_outpatient_visit"
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "ok"}


def test_expression_without_alias_is_ok() -> None:
    sql = "SELECT COUNT(DISTINCT visit_id) FROM dwd_outpatient_visit"
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "ok"}


# --- 明确的错误：必须判 conflict -------------------------------------------


def test_count_star_conflicts() -> None:
    """最常见错误：漏掉 DISTINCT，门诊量被算成行数。"""
    sql = "SELECT dept_name AS 科室, COUNT(*) AS 门诊量 FROM dwd_outpatient_visit GROUP BY 1"
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "conflict"}


def test_sum_on_wrong_column_conflicts() -> None:
    """别名对齐能钉死归属：这个聚合就是「门诊量」，不该用 SUM。"""
    sql = "SELECT SUM(total_fee) AS 门诊量 FROM dwd_outpatient_visit"
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "conflict"}


def test_missing_distinct_conflicts_via_same_column() -> None:
    """没写别名，但 visit_id 被非去重计数——仍然能判定。"""
    sql = "SELECT dept_name, COUNT(visit_id) FROM dwd_outpatient_visit GROUP BY 1"
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "conflict"}


def test_forbidden_filter_conflicts() -> None:
    """口径写明「包含已退号」，SQL 却把退号排除了。"""
    sql = (
        "SELECT COUNT(DISTINCT visit_id) AS 门诊量 FROM dwd_outpatient_visit "
        "WHERE is_refunded = 0"
    )
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "conflict"}


# --- 无法判定：必须 unverified，不能冒充 conflict ---------------------------


def test_case_when_is_unverified() -> None:
    """CASE 分支与登记表达式是否等价，字面判不了。"""
    sql = (
        "SELECT COUNT(DISTINCT CASE WHEN visit_type = '普通门诊' "
        "THEN visit_id END) AS 门诊量 FROM dwd_outpatient_visit"
    )
    assert _state(sql, [OUTPATIENT]) == {"门诊量": "unverified"}


def test_missing_required_filter_is_unverified() -> None:
    """门诊收入口径不含退号，SQL 没加过滤——可能偏大，但不断言它错。"""
    sql = "SELECT SUM(total_fee) AS 门诊收入 FROM dwd_outpatient_visit"
    assert _state(sql, [REVENUE]) == {"门诊收入": "unverified"}


def test_required_filter_present_is_ok() -> None:
    sql = "SELECT SUM(total_fee) AS 门诊收入 FROM dwd_outpatient_visit WHERE is_refunded = 0"
    assert _state(sql, [REVENUE]) == {"门诊收入": "ok"}


def test_not_predicate_does_not_count_as_present() -> None:
    """``NOT is_refunded = 0`` 字面包含 ``is_refunded=0``，但语义相反。"""
    sql = "SELECT SUM(total_fee) AS 门诊收入 FROM dwd_outpatient_visit WHERE NOT is_refunded = 0"
    assert _state(sql, [REVENUE]) == {"门诊收入": "unverified"}


# --- 降噪：没用到就不说话 ---------------------------------------------------


def test_metric_not_used_is_silent() -> None:
    """只查门诊量时，门诊收入不该出现在告警里。"""
    sql = "SELECT COUNT(DISTINCT visit_id) AS 门诊量 FROM dwd_outpatient_visit"
    assert _state(sql, [OUTPATIENT, REVENUE]) == {"门诊量": "ok"}


def test_no_aggregate_produces_no_warning() -> None:
    sql = "SELECT dept_name FROM dwd_outpatient_visit"
    assert check_sql_caliber(sql, [OUTPATIENT, REVENUE, LOS]) == []


def test_empty_sql_produces_no_warning() -> None:
    assert check_sql_caliber("   ", [OUTPATIENT]) == []


# --- 多指标并行 -------------------------------------------------------------


def test_multiple_metrics_judged_independently() -> None:
    sql = (
        "SELECT COUNT(DISTINCT visit_id) AS 门诊量, COUNT(*) AS 门诊收入 "
        "FROM dwd_outpatient_visit WHERE is_refunded = 0"
    )
    state = _state(sql, [OUTPATIENT, REVENUE])
    # 门诊量：口径含退号，SQL 过滤了退号 → conflict
    # 门诊收入：别名对齐到 COUNT(*)，与 SUM(total_fee) 不符 → conflict
    assert state == {"门诊量": "conflict", "门诊收入": "conflict"}


def test_messages_are_business_readable() -> None:
    sql = "SELECT COUNT(*) AS 门诊量 FROM dwd_outpatient_visit"
    messages = caliber_messages(check_sql_caliber(sql, [OUTPATIENT]))
    assert len(messages) == 1
    assert "门诊量" in messages[0]
    assert "登记口径" in messages[0]
    assert "COUNT" not in messages[0]  # 不把 SQL 细节甩给业务人员
    assert "visit_id" not in messages[0]


def test_ok_checks_produce_no_message() -> None:
    sql = "SELECT COUNT(DISTINCT visit_id) AS 门诊量 FROM dwd_outpatient_visit"
    assert caliber_messages(check_sql_caliber(sql, [OUTPATIENT])) == []


# --- 表达式解析 -------------------------------------------------------------


def test_extract_aggregates_handles_nested_calls() -> None:
    """药占比这种复合表达式，括号里还有括号，不能一刀切到第一个右括号。"""
    expression = "SUM(sale_amount) / NULLIF(SUM(sale_amount) + SUM(total_fee), 0)"
    aggregates = extract_aggregates(expression)
    assert (aggregates[0].func, aggregates[0].column) == ("sum", "sale_amount")
    assert len(aggregates) == 3


def test_extract_aggregates_marks_star() -> None:
    assert extract_aggregates("COUNT(*)")[0] == Aggregate(
        func="count", column="*", distinct=False, raw="count(*)"
    )


def test_extract_aggregates_ignores_plain_columns() -> None:
    assert extract_aggregates("SELECT dept_name, visit_date FROM t") == []


# --- 规则合成：口径以 MySQL 为准，指标以召回为准 ----------------------------


def test_build_metric_rules_pulls_filters_from_db_rows() -> None:
    recalled = [SimpleNamespace(name="门诊量", expression="", caliber="")]
    rows = [
        {
            "metric_name": "门诊量",
            "expression": "COUNT(DISTINCT visit_id)",
            "caliber": "按就诊人次统计",
            "required_filters": "",
            "forbidden_filters": "is_refunded=0",
        }
    ]
    rules = build_metric_rules(recalled, rows)
    assert rules == [
        MetricRule(
            name="门诊量",
            expression="COUNT(DISTINCT visit_id)",
            caliber="按就诊人次统计",
            required_filters="",
            forbidden_filters="is_refunded=0",
        )
    ]


def test_build_metric_rules_dedupes_and_skips_unnamed() -> None:
    recalled = [
        SimpleNamespace(name="门诊量"),
        SimpleNamespace(name="门诊量"),
        SimpleNamespace(name=""),
    ]
    rules = build_metric_rules(recalled, [])
    assert [rule.name for rule in rules] == ["门诊量"]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("COUNT(DISTINCT `visit_id`)", "visit_id"),
        ("COUNT(DISTINCT hospital_dw.t.visit_id)", "visit_id"),
        ("COUNT(DISTINCT CASE WHEN a THEN b END)", ""),
        ("SUM(a + b)", ""),
    ],
)
def test_last_identifier_normalization(sql: str, expected: str) -> None:
    aggregates = extract_aggregates(sql)
    assert aggregates[0].column == expected
