"""时间维度补召回：没有这一路，模型拿不到日期列只能回「元数据缺失」。"""

from __future__ import annotations

from typing import Any

from app.agent.nodes import make_recall_fields_node
from app.agent.nodes.recall_fields import (
    TIME_AXIS_TEXT,
    detect_time_hint,
    merge_fields,
)
from app.agent.state import Keywords, RecalledField, initial_state
from tests.agent.conftest import FakeEmbedder


class QueueQdrant:
    """按调用顺序返回预设批次，用于验证「主召回 + 时间轴召回」两次查询。"""

    def __init__(self, batches: list[list[RecalledField]]) -> None:
        self.batches = batches
        self.calls: list[dict[str, Any]] = []

    async def search_fields(self, vector: list[float], limit: int, **kwargs: Any):
        self.calls.append({"vector": vector, "limit": limit, **kwargs})
        return self.batches.pop(0) if self.batches else []


def state_with(query: str, **keywords: list[str]) -> dict:
    state = dict(initial_state("req-time", query, 2))
    state["keywords"] = Keywords(**keywords)
    return state


# --- 纯函数 -------------------------------------------------------------------


def test_detect_time_hint_prefers_configured_term() -> None:
    terms = ("上个月", "本月", "今年")
    assert detect_time_hint("统计心内科上个月的门诊量", terms) == "上个月"


def test_detect_time_hint_falls_back_to_single_char() -> None:
    assert detect_time_hint("按月份看门诊量", ()) == "月"
    assert detect_time_hint("最近一周的收入", ()) == "周"


def test_detect_time_hint_returns_empty_without_time_words() -> None:
    assert detect_time_hint("统计各科室的门诊量", ("上个月",)) == ""


def test_merge_fields_keeps_high_score_and_dedupes() -> None:
    batches = [
        [
            RecalledField(table="t", column="dept_name", score=0.6),
            RecalledField(table="t", column="visit_date", score=0.5),
        ],
        [
            RecalledField(table="T", column="DEPT_NAME", score=0.9),  # 同列，大小写不同
            RecalledField(table="t", column="stat_month", score=0.7),
        ],
    ]

    merged = merge_fields(batches)

    assert [(item.column, item.score) for item in merged] == [
        ("DEPT_NAME", 0.9),
        ("stat_month", 0.7),
        ("visit_date", 0.5),
    ]


def test_merge_fields_respects_limit() -> None:
    batch = [RecalledField(table="t", column=f"c{i}", score=i / 10) for i in range(5)]
    assert len(merge_fields([batch], limit=3)) == 3


# --- 节点行为 -----------------------------------------------------------------


async def test_time_hint_triggers_extra_recall_and_merge() -> None:
    qdrant = QueueQdrant(
        [
            [RecalledField(table="t", column="dept_name", score=0.6)],
            [
                RecalledField(table="t", column="visit_date", score=0.5),
                RecalledField(table="t", column="dept_name", score=0.55),
            ],
        ]
    )
    embedder = FakeEmbedder([0.1])
    node = make_recall_fields_node(qdrant, embedder, top_k=4, time_top_k=3)  # type: ignore[arg-type]

    delta = await node(  # type: ignore[arg-type]
        state_with("统计心内科上个月的门诊量", dimensions=["科室"], metrics=["门诊量"])
    )

    assert len(qdrant.calls) == 2
    assert qdrant.calls[1]["limit"] == 3
    assert embedder.calls[1].startswith("上个月 ") and TIME_AXIS_TEXT in embedder.calls[1]
    assert [item.column for item in delta["recalled_fields"]] == ["dept_name", "visit_date"]


async def test_no_time_hint_keeps_single_recall() -> None:
    qdrant = QueueQdrant([[RecalledField(table="t", column="dept_name", score=0.6)]])
    node = make_recall_fields_node(qdrant, FakeEmbedder([0.1]), top_k=4)  # type: ignore[arg-type]

    await node(state_with("统计各科室的门诊量", dimensions=["科室"], metrics=["门诊量"]))  # type: ignore[arg-type]

    assert len(qdrant.calls) == 1


async def test_time_top_k_zero_disables_supplement() -> None:
    qdrant = QueueQdrant([[RecalledField(table="t", column="dept_name", score=0.6)]])
    node = make_recall_fields_node(qdrant, FakeEmbedder([0.1]), time_top_k=0)  # type: ignore[arg-type]

    await node(  # type: ignore[arg-type]
        state_with("统计心内科上个月的门诊量", dimensions=["科室"], metrics=["门诊量"])
    )

    assert len(qdrant.calls) == 1
