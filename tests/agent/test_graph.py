"""图装配（``app/agent/graph.py``）：接线、条件边、并行召回、闭环终止。

这里的测试都跑**编译后的真实图**（不是手工按顺序调节点），因此能抓住
「边漏接」「条件边分支写错」「回环不退出」这类只有调度器才会暴露的问题。
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from app.agent.graph import (
    GRAPH_NODE_NAMES,
    NEXT_END,
    NEXT_EXECUTE,
    NEXT_FIX,
    RECURSION_LIMIT,
    GraphDeps,
    build_graph,
    route_after_validate,
)
from app.agent.state import (
    QueryResult,
    RecalledField,
    RecalledMetric,
    RecalledValue,
    initial_state,
)
from app.conf import get_app_config
from app.repositories.base import QueryExecutionError
from tests.agent.conftest import FakeChatModel, FakeEmbedder, FakeES, FakeQdrant

KEYWORDS_JSON = json.dumps(
    {
        "metric_keywords": ["门诊量"],
        "dimension_keywords": ["科室", "月份"],
        "value_keywords": ["心内科"],
    },
    ensure_ascii=False,
)

GOOD_SQL = """```sql
SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
WHERE visit_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01')
GROUP BY dept_name
```"""

BAD_COLUMN_SQL = """```sql
SELECT doctor_name AS 医生, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
GROUP BY doctor_name
```"""

FIELDS = [
    RecalledField(table="dwd_outpatient_visit", column="visit_id", data_type="bigint", score=0.83),
    RecalledField(
        table="dwd_outpatient_visit",
        column="dept_name",
        data_type="varchar(64)",
        description="就诊科室名称",
        score=0.79,
    ),
    RecalledField(table="dwd_outpatient_visit", column="visit_date", data_type="date", score=0.55),
]


class SeqChatModel:
    """按顺序返回预设内容，用来模拟「首轮失败 + 修正成功」。"""

    def __init__(self, contents: list[str]) -> None:
        self.contents = list(contents)
        self.calls = 0

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.calls += 1
        content = self.contents[min(self.calls - 1, len(self.contents) - 1)]
        return AIMessage(content=content)


class FakeMySQL:
    """``explain`` 复刻 MySQL 对未知列的行为（1054），否则测不出校验闭环。"""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.explained: list[str] = []

    async def explain(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        self.explained.append(sql)
        if "doctor_name" in sql:
            raise QueryExecutionError("(1054, \"Unknown column 'doctor_name' in 'field list'\")")
        return [{"table": "dwd_outpatient_visit", "type": "range"}]

    async def execute_query(
        self, sql: str, params: Any = None, *, max_rows: int | None = None
    ) -> QueryResult:
        self.executed.append(sql)
        rows = [{"科室": "心血管内科", "门诊量": 3}]
        return QueryResult(columns=["科室", "门诊量"], rows=rows, row_count=len(rows))


def make_deps(chat: Any, *, mysql: FakeMySQL | None = None) -> GraphDeps:
    return GraphDeps(
        fast_model=FakeChatModel(KEYWORDS_JSON),
        chat_model=chat,
        embedder=FakeEmbedder([0.1] * get_app_config().embedding.dimension),
        qdrant=FakeQdrant(
            fields=FIELDS,
            metrics=[
                RecalledMetric(
                    name="门诊量",
                    expression="COUNT(DISTINCT visit_id)",
                    caliber="按就诊人次统计",
                    table="dwd_outpatient_visit",
                    score=0.9,
                )
            ],
        ),
        elasticsearch=FakeES(
            {"心内科": [RecalledValue(field="dept_name", value="心血管内科", score=5.0)]}
        ),
        mysql=mysql or FakeMySQL(),  # type: ignore[arg-type]
    )


async def invoke(deps: GraphDeps, *, max_retries: int = 2) -> dict:
    graph = build_graph(deps)
    return await graph.ainvoke(
        initial_state("req-graph", "统计心内科上个月的门诊量", max_retries),
        {"recursion_limit": RECURSION_LIMIT},
    )


# --- 条件边（纯函数） ---------------------------------------------------------


def state(**overrides: Any) -> dict:
    st = dict(initial_state("req-route", "问题", 2))
    st.update(sql="SELECT 1", sql_valid=False, error="炸了")
    st.update(overrides)
    return st


def test_route_valid_goes_execute() -> None:
    assert route_after_validate(state(sql_valid=True, error="")) == NEXT_EXECUTE


def test_route_invalid_within_budget_goes_fix() -> None:
    assert route_after_validate(state()) == NEXT_FIX


@pytest.mark.parametrize("retry_count", [2, 3])
def test_route_budget_exhausted_ends(retry_count: int) -> None:
    st = state()
    st["sql_loop"] = {"retry_count": retry_count, "max_retries": 2}
    assert route_after_validate(st) == NEXT_END


def test_route_without_error_ends() -> None:
    """没有失败原因，修正无从下手，不能白跑一轮 LLM。"""
    assert route_after_validate(state(error="")) == NEXT_END


def test_route_without_sql_ends() -> None:
    """生成阶段就失败：没有可修的对象，直接结束。"""
    assert route_after_validate(state(sql="")) == NEXT_END


def test_route_falls_back_to_config_when_state_lacks_budget() -> None:
    st = state()
    st.pop("sql_loop")
    assert route_after_validate(st) == NEXT_FIX


# --- 接线 ---------------------------------------------------------------------


def test_graph_compiles_with_all_nodes_and_edges() -> None:
    graph = build_graph(make_deps(FakeChatModel(GOOD_SQL)))
    view = graph.get_graph()

    assert set(view.nodes) == set(GRAPH_NODE_NAMES) | {"__start__", "__end__"}

    edges = {(edge.source, edge.target) for edge in view.edges}
    assert {
        ("__start__", "extract_keywords"),
        # 节点 2/3/4 由 extract_keywords 扇出，汇合到 build_context
        ("extract_keywords", "recall_fields"),
        ("extract_keywords", "recall_metrics"),
        ("extract_keywords", "recall_values"),
        ("recall_fields", "build_context"),
        ("recall_metrics", "build_context"),
        ("recall_values", "build_context"),
        ("build_context", "generate_sql"),
        ("generate_sql", "validate_sql"),
        ("fix_sql", "validate_sql"),
        ("execute_sql", "__end__"),
    } <= edges

    conditional = {(edge.source, edge.target) for edge in view.edges if edge.conditional}
    assert conditional == {
        ("validate_sql", "execute_sql"),
        ("validate_sql", "fix_sql"),
        ("validate_sql", "__end__"),
    }


# --- 端到端（走图，不走手工顺序） ---------------------------------------------


async def test_graph_runs_end_to_end_and_executes() -> None:
    mysql = FakeMySQL()
    out = await invoke(make_deps(FakeChatModel(GOOD_SQL), mysql=mysql))

    assert out["sql_valid"] is True
    assert out["error"] == ""
    assert out["sql"].startswith("SELECT dept_name")
    assert out["result"].rows == [{"科室": "心血管内科", "门诊量": 3}]
    assert out["sql_loop"] == {"retry_count": 0, "max_retries": 2}
    assert len(mysql.explained) == 1
    assert len(mysql.executed) == 1


async def test_graph_fails_fast_when_generation_has_no_sql_block() -> None:
    """格式失败不可修正（没有 SQL 可修），应立即结束而不是空转两轮。"""
    mysql = FakeMySQL()
    out = await invoke(make_deps(FakeChatModel("我想了想，还是不知道。"), mysql=mysql))

    assert out["sql_valid"] is False
    assert "未找到 ```sql 代码块" in out["error"]
    assert out["sql_loop"]["retry_count"] == 0
    assert mysql.executed == []


async def test_graph_repairs_unknown_column_then_executes() -> None:
    mysql = FakeMySQL()
    chat = SeqChatModel([BAD_COLUMN_SQL, GOOD_SQL])

    out = await invoke(make_deps(chat, mysql=mysql))

    assert chat.calls == 2  # 一次生成 + 一次修正
    assert out["sql_valid"] is True
    assert out["sql_loop"]["retry_count"] == 1
    assert out["sql"].startswith("SELECT dept_name")
    assert out["result"].row_count == 1
    assert len(mysql.executed) == 1


async def test_graph_stops_after_max_retries_without_executing() -> None:
    mysql = FakeMySQL()
    chat = FakeChatModel(BAD_COLUMN_SQL)  # 每次都修不好

    out = await invoke(make_deps(chat, mysql=mysql), max_retries=2)

    assert out["sql_valid"] is False
    assert out["sql_loop"]["retry_count"] == 2
    assert "Unknown column" in out["error"]
    assert mysql.executed == []


async def test_graph_parallel_recalls_all_run_once() -> None:
    """三路召回都必须在 build_context 之前各跑一次（扇出/汇合没有漏接）。"""
    deps = make_deps(FakeChatModel(GOOD_SQL))
    await invoke(deps)

    assert len(deps.qdrant.field_calls) >= 1  # type: ignore[attr-defined]
    assert len(deps.qdrant.metric_calls) == 1  # type: ignore[attr-defined]
    assert len(deps.elasticsearch.calls) >= 1  # type: ignore[attr-defined]
