"""节点 5 ``build_context`` 的离线测试（纯内存，无任何基础设施依赖）。

覆盖点：
- 四类小节的拼接格式（逐字比对，防止后续改动悄悄改掉给模型的格式）
- 白名单过滤（含库名前缀、反引号、黑名单前缀）
- 去重与排序（同 (表,列) 保留高分、表按配置顺序）
- 口径门槛（无口径指标默认剔除，可配置放开）
- 取值的字段归属（未声明字段丢弃、重复值去重、单字段上限）
- 节点契约（接受 dict/模型入参、只返回 ``{"context": ...}`` 增量）
"""

from __future__ import annotations

import pytest

from app.agent.nodes.build_context import (
    HEADER,
    MAX_VALUES_PER_FIELD,
    build_context_text,
    build_schema_context,
    make_build_context_node,
)
from app.agent.state import RecalledField, RecalledMetric, RecalledValue
from app.conf import MetaConfig

OPD = "dwd_outpatient_visit"


def meta_config(*, require_caliber: bool = True) -> MetaConfig:
    return MetaConfig.model_validate(
        {
            "whitelist": {
                "tables": [
                    {"name": OPD, "comment": "门诊就诊明细"},
                    {"name": "dwd_drug_revenue", "comment": "药品收入明细"},
                ],
                "exclude_prefixes": ["tmp_", "ods_raw_"],
            },
            "metric_rules": {"require_caliber": require_caliber},
        }
    )


def field(table: str, column: str, *, dtype: str = "", desc: str = "", score: float = 0.5):
    return RecalledField(table=table, column=column, data_type=dtype, description=desc, score=score)


def metric(
    name: str,
    *,
    expression: str = "",
    caliber: str = "",
    unit: str = "",
    table: str = "",
    score: float = 0.7,
):
    return RecalledMetric(
        name=name, expression=expression, caliber=caliber, unit=unit, table=table, score=score
    )


# --- 格式 --------------------------------------------------------------------


def test_context_format_is_stable() -> None:
    fields = [
        field(OPD, "dept_name", dtype="varchar(64)", desc="就诊科室名称", score=0.93),
        field(OPD, "visit_id", dtype="bigint", desc="就诊流水号", score=0.80),
        field("tmp_scratch", "dept_name", score=0.99),  # 黑名单前缀，必须丢弃
    ]
    metrics = [
        metric(
            "门诊量",
            expression="COUNT(DISTINCT visit_id)",
            caliber="按就诊人次统计，含退号",
            unit="人次",
            table=OPD,
        ),
        metric("收入", expression="SUM(amount)"),  # 无口径，必须丢弃
    ]
    values = [
        RecalledValue(field="dept_name", value="心血管内科", alias="心内科", score=0.9),
        RecalledValue(field="dept_name", value="心内科", score=0.5),
    ]

    text = build_context_text(fields, metrics, values, meta=meta_config())

    assert text == (
        f"{HEADER}\n"
        "\n"
        "【表信息】\n"
        f"- 表名: {OPD} (门诊就诊明细)\n"
        "\n"
        "【字段信息】\n"
        f"- 字段: {OPD}.dept_name (varchar(64)) -> 就诊科室名称\n"
        f"- 字段: {OPD}.visit_id (bigint) -> 就诊流水号\n"
        "\n"
        "【指标口径】\n"
        "- 指标: 门诊量 = COUNT(DISTINCT visit_id) "
        "(按就诊人次统计，含退号 | 单位: 人次 | 表: dwd_outpatient_visit)\n"
        "\n"
        "【枚举取值】\n"
        f"- 字段: {OPD}.dept_name 取值包含 '心血管内科', '心内科'"
    )


def test_empty_recall_yields_empty_context() -> None:
    result = build_schema_context([], [], [], meta=meta_config())
    assert result.text == ""
    assert result.empty
    assert result.tables == ()


def test_sections_omitted_when_no_data() -> None:
    text = build_context_text(
        [field(OPD, "dept_name", desc="就诊科室名称")], [], [], meta=meta_config()
    )
    assert "【表信息】" in text
    assert "【字段信息】" in text
    assert "【指标口径】" not in text
    assert "【枚举取值】" not in text
    assert text.endswith("就诊科室名称")


# --- 白名单 ------------------------------------------------------------------


@pytest.mark.parametrize(
    "table",
    [
        "tmp_dept_tmp",
        "ods_raw_visit",
        "hospital_dw.unlisted_table",
        "",
    ],
)
def test_non_whitelisted_fields_are_dropped(table: str) -> None:
    result = build_schema_context(
        [field(table, "col_a", desc="越权字段"), field(OPD, "dept_name", desc="科室")],
        [],
        [],
        meta=meta_config(),
    )
    assert result.field_count == 1
    assert result.dropped_fields == 1
    assert result.tables == (OPD,)
    assert "越权字段" not in result.text


def test_qualified_and_backticked_table_names_are_normalized() -> None:
    result = build_schema_context(
        [field(f"hospital_dw.`{OPD}`", "dept_name", desc="科室")], [], [], meta=meta_config()
    )
    assert result.field_count == 1
    assert f"- 字段: {OPD}.dept_name" in result.text


def test_metric_on_non_whitelisted_table_is_dropped() -> None:
    result = build_schema_context(
        [],
        [metric("药品收入", expression="SUM(amount)", caliber="按实收金额", table="tmp_drug")],
        [],
        meta=meta_config(),
    )
    assert result.metric_count == 0
    assert result.dropped_metrics == 1
    assert result.text == ""


def test_metric_without_table_is_kept() -> None:
    """跨表指标（无单表归属）不该被白名单规则误杀。"""
    result = build_schema_context(
        [field(OPD, "dept_name", desc="科室")],
        [metric("药占比", expression="SUM(a)/SUM(b)", caliber="药品收入/总收入")],
        [],
        meta=meta_config(),
    )
    assert result.metric_count == 1
    assert "表:" not in result.text


# --- 去重与排序 ---------------------------------------------------------------


def test_duplicate_field_keeps_highest_score() -> None:
    result = build_schema_context(
        [
            field(OPD, "dept_name", desc="旧描述", score=0.4),
            field(OPD, "dept_name", desc="新描述", score=0.95),
        ],
        [],
        [],
        meta=meta_config(),
    )
    assert result.field_count == 1
    assert "新描述" in result.text
    assert "旧描述" not in result.text


def test_duplicate_metric_keeps_highest_score() -> None:
    result = build_schema_context(
        [],
        [
            metric("门诊量", expression="COUNT(1)", caliber="低分口径", score=0.5),
            metric(
                "门诊量",
                expression="COUNT(DISTINCT visit_id)",
                caliber="高分口径",
                score=0.9,
            ),
        ],
        [],
        meta=meta_config(),
    )
    assert result.metric_count == 1
    assert "COUNT(DISTINCT visit_id)" in result.text


def test_tables_follow_config_order_not_score() -> None:
    """【表信息】顺序应由白名单决定，避免同一批元数据每次生成顺序抖动。"""
    result = build_schema_context(
        [
            field("dwd_drug_revenue", "amount", score=0.99),
            field(OPD, "dept_name", score=0.10),
        ],
        [],
        [],
        meta=meta_config(),
    )
    assert result.tables == (OPD, "dwd_drug_revenue")
    assert result.text.index(OPD) < result.text.index("dwd_drug_revenue")


def test_fields_sorted_by_score_desc() -> None:
    result = build_schema_context(
        [
            field(OPD, "visit_id", desc="低分", score=0.2),
            field(OPD, "dept_name", desc="高分", score=0.9),
        ],
        [],
        [],
        meta=meta_config(),
    )
    assert result.text.index("高分") < result.text.index("低分")


# --- 口径门槛 -----------------------------------------------------------------


def test_metric_without_caliber_dropped_by_default() -> None:
    result = build_schema_context(
        [], [metric("门诊量", expression="COUNT(1)")], [], meta=meta_config()
    )
    assert result.metric_count == 0
    assert result.dropped_metrics == 1


def test_metric_without_caliber_kept_when_rule_disabled() -> None:
    result = build_schema_context(
        [], [metric("门诊量", expression="COUNT(1)")], [], meta=meta_config(require_caliber=False)
    )
    assert result.metric_count == 1
    assert "- 指标: 门诊量 = COUNT(1)" in result.text


# --- 取值归属 -----------------------------------------------------------------


def test_values_attached_to_declared_field() -> None:
    result = build_schema_context(
        [field(OPD, "dept_name", desc="科室")],
        [],
        [
            RecalledValue(field="dept_name", value="心血管内科", score=0.9),
            RecalledValue(field=f"hospital_dw.{OPD}.dept_name", value="呼吸内科", score=0.8),
            RecalledValue(field="doctor_name", value="张三", score=0.9),  # 未声明字段
        ],
        meta=meta_config(),
    )
    assert result.value_count == 2
    assert result.dropped_values == 1
    assert f"- 字段: {OPD}.dept_name 取值包含 '心血管内科', '呼吸内科'" in result.text
    assert "张三" not in result.text


def test_duplicate_values_are_deduped() -> None:
    result = build_schema_context(
        [field(OPD, "dept_name", desc="科室")],
        [],
        [
            RecalledValue(field="dept_name", value="心血管内科", score=0.9),
            RecalledValue(field="dept_name", value="心血管内科", score=0.7),
        ],
        meta=meta_config(),
    )
    assert result.value_count == 1
    assert result.text.count("心血管内科") == 1


def test_values_capped_per_field() -> None:
    values = [
        RecalledValue(field="dept_name", value=f"科室{i}", score=1.0 - i / 100)
        for i in range(MAX_VALUES_PER_FIELD + 3)
    ]
    result = build_schema_context(
        [field(OPD, "dept_name", desc="科室")], [], values, meta=meta_config()
    )
    assert result.value_count == MAX_VALUES_PER_FIELD
    assert result.dropped_values == 3


def test_same_column_on_multiple_tables_uses_best_field() -> None:
    """同名列出现在两张表时，取值挂到相关性更高的那张表上，不重复输出。"""
    result = build_schema_context(
        [
            field(OPD, "dept_name", desc="门诊科室", score=0.9),
            field("dwd_drug_revenue", "dept_name", desc="药品科室", score=0.4),
        ],
        [],
        [RecalledValue(field="dept_name", value="心血管内科", score=0.8)],
        meta=meta_config(),
    )
    assert f"- 字段: {OPD}.dept_name 取值包含" in result.text
    assert "dwd_drug_revenue.dept_name 取值包含" not in result.text


# --- 节点契约 -----------------------------------------------------------------


async def test_node_returns_context_delta_from_dict_state() -> None:
    node = make_build_context_node(meta=meta_config())
    state = {
        "request_id": "req-1",
        "query": "统计心内科上个月的门诊量",
        "recalled_fields": [
            {
                "table": OPD,
                "column": "dept_name",
                "data_type": "varchar(64)",
                "description": "科室",
                "score": 0.9,
            }
        ],
        "recalled_metrics": [
            {
                "name": "门诊量",
                "expression": "COUNT(DISTINCT visit_id)",
                "caliber": "按人次",
                "table": OPD,
                "score": 0.8,
            }
        ],
        "recalled_values": [{"field": "dept_name", "value": "心血管内科", "score": 0.7}],
    }

    delta = await node(state)  # type: ignore[arg-type]

    assert set(delta) == {"context"}
    assert f"- 表名: {OPD} (门诊就诊明细)" in delta["context"]
    assert "门诊量 = COUNT(DISTINCT visit_id)" in delta["context"]


async def test_node_handles_missing_and_malformed_state() -> None:
    node = make_build_context_node(meta=meta_config())

    assert await node({}) == {"context": ""}  # type: ignore[arg-type]
    assert await node(
        {"recalled_fields": [{"table": OPD}], "recalled_metrics": "oops"}  # type: ignore[arg-type,list-item]
    ) == {"context": ""}


async def test_node_does_not_leak_non_whitelisted_rows() -> None:
    node = make_build_context_node(meta=meta_config())
    delta = await node(
        {
            "recalled_fields": [
                {"table": "ods_raw_visit", "column": "dept_name", "description": "原始层科室"},
                {"table": OPD, "column": "dept_name", "description": "就诊科室名称"},
            ]
        }  # type: ignore[arg-type]
    )
    assert "原始层科室" not in delta["context"]
    assert "就诊科室名称" in delta["context"]


# --- 取值告警（缺失取值不能静默） ---------------------------------------------


def test_missing_value_becomes_a_warning_block_in_context() -> None:
    """取值没召回到：上下文要明说「禁止编造」，让模型保守推断而不是自由发挥。"""
    result = build_schema_context(
        [field(OPD, "dept_name", desc="就诊科室名称")],
        [],
        [],
        meta=meta_config(),
        missing=["科"],
    )

    assert result.missing_count == 1
    assert "【取值告警】" in result.text
    assert "'科' 未在知识库中找到" in result.text
    assert "LIKE" in result.text  # 唯一允许的匹配方式
    assert not result.empty  # 有字段就还是可用上下文，流程照常往下走


def test_warning_block_alone_keeps_context_empty() -> None:
    """只有告警、没有任何表/字段：上下文必须仍判空，否则模型会凭常识编 SQL。"""
    result = build_schema_context([], [], [], meta=meta_config(), missing=["科"])

    assert result.text == ""
    assert result.empty
    assert result.missing_count == 1


async def test_node_reports_missing_value_in_error_when_nothing_recalled() -> None:
    """什么都没召回到时，error 要点名「你说的取值不存在」，而不是只说上下文为空。"""
    node = make_build_context_node(meta=meta_config())

    delta = await node({"missing_values": ["科"]})  # type: ignore[arg-type]

    assert delta["context"] == ""
    assert "「科」" in delta["error"]
    assert "未找到" in delta["error"]


def test_missing_values_come_from_state_not_from_string_matching() -> None:
    """缺失取值只认 recall_values 的判定结果。

    「心内科」不是「心血管内科」的子串（差一个「管」字），任何靠事后字符串
    匹配反推的实现都会把别名命中误判成缺失。
    """
    recalled = [RecalledValue(field="dept_name", value="心血管内科", alias="心内科", score=1.0)]
    result = build_schema_context(
        [field(OPD, "dept_name", desc="就诊科室名称")],
        [],
        recalled,
        meta=meta_config(),
        missing=[],  # recall_values 判定为「没缺失」
    )

    assert "【取值告警】" not in result.text
    assert result.missing_count == 0
