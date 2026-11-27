"""三路召回节点测试：入参传递、跳过条件、增量返回、结果合并。"""

from __future__ import annotations

from typing import Any

from app.agent.nodes import (
    make_recall_fields_node,
    make_recall_metrics_node,
    make_recall_values_node,
)
from app.agent.nodes.recall_values import merge_values
from app.agent.state import (
    Keywords,
    RecalledField,
    RecalledMetric,
    RecalledValue,
    initial_state,
)
from tests.agent.conftest import FakeEmbedder, FakeES, FakeQdrant

VECTOR = [0.1, 0.2, 0.3]


def state_with(**keywords: list[str]) -> dict:
    state = dict(initial_state("req-test", "统计心内科上个月的门诊量", 2))
    state["keywords"] = Keywords(**keywords)
    return state


# --- 节点 2：字段召回 ---------------------------------------------------------


async def test_recall_fields_embeds_dimensions_then_metrics() -> None:
    qdrant = FakeQdrant(fields=[RecalledField(table="t", column="dept_name", score=0.9)])
    embedder = FakeEmbedder(VECTOR)
    node = make_recall_fields_node(qdrant, embedder, top_k=4, score_threshold=0.35)  # type: ignore[arg-type]

    delta = await node(state_with(dimensions=["科室", "月份"], metrics=["门诊量"]))  # type: ignore[arg-type]

    assert embedder.calls[0] == "科室 月份 门诊量"  # 维度在前，指标在后
    # 问题里含「上个月」：额外补一路时间轴召回（见 test_recall_time_axis.py）
    assert embedder.calls[1].startswith("上个月 ")
    assert qdrant.field_calls[0] == {
        "vector": VECTOR,
        "limit": 4,
        "score_threshold": 0.35,
    }
    assert set(delta) == {"recalled_fields"}
    assert delta["recalled_fields"][0].column == "dept_name"


async def test_recall_fields_skips_when_no_keywords() -> None:
    qdrant = FakeQdrant()
    embedder = FakeEmbedder(VECTOR)
    node = make_recall_fields_node(qdrant, embedder)  # type: ignore[arg-type]

    delta = await node(state_with(values=["心内科"]))  # type: ignore[arg-type]

    assert delta == {"recalled_fields": []}
    assert embedder.calls == [] and qdrant.field_calls == []


async def test_recall_fields_uses_config_default_top_k() -> None:
    from app.conf import get_app_config

    qdrant = FakeQdrant()
    node = make_recall_fields_node(qdrant, FakeEmbedder(VECTOR))  # type: ignore[arg-type]

    await node(state_with(dimensions=["科室"]))  # type: ignore[arg-type]

    assert qdrant.field_calls[0]["limit"] == get_app_config().retrieval.field_top_k


# --- 节点 3：指标召回 ---------------------------------------------------------


async def test_recall_metrics_uses_metrics_only() -> None:
    qdrant = FakeQdrant(metrics=[RecalledMetric(name="门诊量", caliber="人次", score=0.8)])
    embedder = FakeEmbedder(VECTOR)
    node = make_recall_metrics_node(qdrant, embedder, top_k=6)  # type: ignore[arg-type]

    delta = await node(  # type: ignore[arg-type]
        state_with(metrics=["门诊量", "平均住院日"], dimensions=["科室"], values=["心内科"])
    )

    assert embedder.calls == ["门诊量 平均住院日"]  # 不掺维度/取值
    assert qdrant.metric_calls[0]["limit"] == 6
    assert set(delta) == {"recalled_metrics"}
    assert delta["recalled_metrics"][0].name == "门诊量"


async def test_recall_metrics_skips_when_no_metric_keyword() -> None:
    qdrant = FakeQdrant()
    embedder = FakeEmbedder(VECTOR)
    node = make_recall_metrics_node(qdrant, embedder)  # type: ignore[arg-type]

    delta = await node(state_with(dimensions=["科室"]))  # type: ignore[arg-type]

    assert delta == {"recalled_metrics": []}
    assert embedder.calls == [] and qdrant.metric_calls == []


# --- 节点 4：取值召回 ---------------------------------------------------------


async def test_recall_values_queries_es_per_keyword_and_merges() -> None:
    es = FakeES(
        {
            "心内科": [
                RecalledValue(field="dept_name", value="心血管内科", alias="心内科", score=6.0),
                RecalledValue(field="dept_name", value="心内科", score=3.0),
            ],
            "呼吸内科": [
                RecalledValue(field="dept_name", value="呼吸内科", score=5.0),
                RecalledValue(field="dept_name", value="心血管内科", alias="心内科", score=1.0),
            ],
        }
    )
    node = make_recall_values_node(es, top_k=5)  # type: ignore[arg-type]

    delta = await node(state_with(values=["心内科", "呼吸内科"]))  # type: ignore[arg-type]

    assert es.calls == [(None, "心内科", 5), (None, "呼吸内科", 5)]
    assert set(delta) == {"recalled_values", "missing_values"}
    merged = delta["recalled_values"]
    assert [item.value for item in merged] == ["心血管内科", "呼吸内科", "心内科"]
    assert merged[0].score == 6.0  # 重复项保留高分


async def test_recall_values_skips_when_no_value_keyword() -> None:
    es = FakeES()
    node = make_recall_values_node(es, top_k=5)  # type: ignore[arg-type]

    delta = await node(state_with(metrics=["门诊量"]))  # type: ignore[arg-type]

    assert delta == {"recalled_values": [], "missing_values": []}
    assert es.calls == []


async def test_recall_values_warns_when_value_absent_from_knowledge_base() -> None:
    """取值在知识库里压根不存在：不能静默，必须留一条可透传到前端的结果告警。"""
    node = make_recall_values_node(FakeES(), top_k=5)  # type: ignore[arg-type]

    delta = await node(state_with(values=["心内科"]))  # type: ignore[arg-type]

    assert delta["recalled_values"] == []
    assert delta["warnings"] == ["知识库中未找到「心内科」，已尝试按名称近似匹配，结果可能不准确。"]


async def test_recall_values_does_not_warn_on_time_expressions() -> None:
    """「上个月」在 ES 里查不到是正常的：时间交给 SQL 条件，别拿它骚扰用户。"""
    node = make_recall_values_node(FakeES(), top_k=5, relative_terms=("上个月",))  # type: ignore[arg-type]

    delta = await node(state_with(values=["上个月"]))  # type: ignore[arg-type]

    assert delta["missing_values"] == []
    assert "warnings" not in delta


async def test_recall_values_no_warning_when_alias_matches() -> None:
    """命中别名不算缺失：用户说「心内科」，标准名是「心血管内科」，别名里有。"""
    es = FakeES(
        {"心内科": [RecalledValue(field="dept_name", value="心血管内科", alias="心内 心内科")]}
    )
    node = make_recall_values_node(es, top_k=5)  # type: ignore[arg-type]

    delta = await node(state_with(values=["心内科"]))  # type: ignore[arg-type]

    assert set(delta) == {"recalled_values", "missing_values"}  # 无缺失就不写 warnings 键


def test_merge_values_dedupes_by_field_and_value() -> None:
    a = RecalledValue(field="dept_name", value="心内科", score=1.0)
    b = RecalledValue(field="dept_name", value="心内科", score=2.0)
    c = RecalledValue(field="doctor_name", value="心内科", score=1.5)

    merged = merge_values([[a, b], [c]])

    assert len(merged) == 2  # 同值不同字段视为不同取值
    assert merged[0].score == 2.0


async def test_nodes_do_not_touch_other_state_fields() -> None:
    """三个召回节点只返回自己的键，绝不回写 query/keywords。"""
    qdrant = FakeQdrant(fields=[RecalledField(table="t", column="c")])
    embedder = FakeEmbedder(VECTOR)
    es = FakeES({"心内科": [RecalledValue(field="dept_name", value="心内科", score=1.0)]})
    state = state_with(metrics=["门诊量"], dimensions=["科室"], values=["心内科"])

    deltas: list[dict[str, Any]] = [
        await make_recall_fields_node(qdrant, embedder)(state),  # type: ignore[arg-type]
        await make_recall_metrics_node(qdrant, embedder)(state),  # type: ignore[arg-type]
        await make_recall_values_node(es)(state),  # type: ignore[arg-type]
    ]

    assert [set(delta) for delta in deltas] == [
        {"recalled_fields"},
        {"recalled_metrics"},
        {"recalled_values", "missing_values"},
    ]
