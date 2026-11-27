"""问数流程的 LangGraph 装配（节点 1-9 的连接关系与条件边）。

图形态::

    START
      └─ extract_keywords
           ├─ recall_fields ─┐
           ├─ recall_metrics ─┼─ build_context ─ generate_sql ─ validate_sql
           └─ recall_values ─┘                                  │
                                    ┌──────────────────────────┤ sql_valid=True
                                    │                          ▼
                                 fix_sql ◄── 失败且 retry<max    execute_sql ─ END
                                    │                          （失败/超限）── END
                                    └──► validate_sql（再校验）

三条设计约束：

1. **依赖只注入、不创建**：本模块不 import 任何客户端构造函数，``GraphDeps``
   由调用方（FastAPI lifespan 或脚本）装配好传进来，符合 ``app/agent`` 不得
   自建 DB/ES/Qdrant 客户端的分层规则。
2. **回环只有一处**：``validate_sql`` 后面是唯一的条件边，回环上限来自
   ``state["sql_loop"]``（``retry_count`` / ``max_retries``），不引入新的顶层字段。
   出口有两类失败：次数用尽、以及「没有失败原因或没有可修 SQL」——后者直接结束，
   避免空转。
3. **节点 2/3/4 并行**：从 ``extract_keywords`` 扇出三条边，``build_context``
   作为汇合点（LangGraph 在三个上游都完成后才执行它，无需 reducer）。

``max_retries`` 只有一个来源：``state["sql_loop"]["max_retries"]``（由
``initial_state()`` 从 ``agent.sql_loop.max_retries`` 写入）。图不另存一份限额，
避免「配置改了、状态没改」时两处判断打架。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agent.nodes import (
    make_build_context_node,
    make_execute_sql_node,
    make_extract_keywords_node,
    make_fix_sql_node,
    make_generate_sql_node,
    make_recall_fields_node,
    make_recall_metrics_node,
    make_recall_values_node,
    make_validate_sql_node,
)
from app.agent.state import AgentState
from app.clients.embedding import EmbeddingClient
from app.conf import MetaConfig, get_app_config
from app.repositories.elasticsearch_repo import ElasticsearchRepository
from app.repositories.mysql_repo import MySQLRepository
from app.repositories.qdrant_repo import QdrantRepository

__all__ = [
    "GRAPH_NODE_NAMES",
    "NEXT_END",
    "NEXT_EXECUTE",
    "NEXT_FIX",
    "RECURSION_LIMIT",
    "GraphDeps",
    "build_graph",
    "route_after_validate",
]

#: 图上全部节点名（测试用它检查「有没有漏接的节点」）
GRAPH_NODE_NAMES: tuple[str, ...] = (
    "extract_keywords",
    "recall_fields",
    "recall_metrics",
    "recall_values",
    "build_context",
    "generate_sql",
    "validate_sql",
    "fix_sql",
    "execute_sql",
)

#: 条件边三个出口的取值（同时作为 ``add_conditional_edges`` 的映射键）
NEXT_EXECUTE = "execute_sql"
NEXT_FIX = "fix_sql"
NEXT_END = "end"

#: ``ainvoke`` 的递归上限：11 个线性步 + 最多 max_retries 轮 (fix, validate) 的余量
RECURSION_LIMIT = 30


@dataclass(frozen=True, slots=True)
class GraphDeps:
    """建图所需的全部外部依赖。

    ``fast_model`` 只给关键词抽取（要求快、便宜），``chat_model`` 给 SQL 生成与修正
    （要求稳）。仓储实例本身不持有连接，所以每次请求建一套图也不会有额外开销。
    """

    fast_model: BaseChatModel
    chat_model: BaseChatModel
    embedder: EmbeddingClient
    qdrant: QdrantRepository
    elasticsearch: ElasticsearchRepository
    mysql: MySQLRepository


def route_after_validate(state: AgentState) -> Literal["execute_sql", "fix_sql", "end"]:
    """节点 7 之后的条件边：通过就去执行，失败且还有额度就修正，否则结束。

    纯函数，便于单测；分支顺序即优先级：

    1. ``sql_valid`` 为真 -> ``execute_sql``（不看 ``error``，通过即代表可执行）；
    2. 没有失败原因 -> 结束（模型没给理由，修正无从下手）；
    3. 没有可修的 SQL（生成阶段就失败）-> 结束（``fix_sql`` 也无法凭空造 SQL）；
    4. ``retry_count < max_retries`` -> ``fix_sql``；
    5. 其余 -> 结束，``state["error"]`` 保留最后一次失败原因。

    ``max_retries`` 缺省时（例如直接 ``ainvoke`` 一个手工拼的 dict）回落到
    ``agent.sql_loop.max_retries``，避免状态不全导致「一次都不重试」的静默降级。
    """
    if state.get("sql_valid"):
        return NEXT_EXECUTE

    if not (state.get("error") or "").strip():
        return NEXT_END

    if not (state.get("sql") or "").strip():
        return NEXT_END

    loop = state.get("sql_loop") or {}
    retry_count = int(loop.get("retry_count") or 0)
    raw_max = loop.get("max_retries")
    max_retries = (
        int(raw_max) if raw_max is not None else get_app_config().agent.sql_loop.max_retries
    )
    if retry_count >= max_retries:
        return NEXT_END

    return NEXT_FIX


def build_graph(
    deps: GraphDeps,
    *,
    meta: MetaConfig | None = None,
    max_result_rows: int | None = None,
    checkpointer: Any | None = None,
) -> CompiledStateGraph:
    """装配并编译问数图。

    回环上限不在构造期固化：由调用方通过 ``initial_state(..., max_retries=...)``
    写进状态，条件边每次据此判断。``max_result_rows`` 透传给节点 9（缺省读配置）。
    """
    graph: StateGraph = StateGraph(AgentState)

    graph.add_node("extract_keywords", make_extract_keywords_node(deps.fast_model))
    graph.add_node("recall_fields", make_recall_fields_node(deps.qdrant, deps.embedder))
    graph.add_node("recall_metrics", make_recall_metrics_node(deps.qdrant, deps.embedder))
    graph.add_node("recall_values", make_recall_values_node(deps.elasticsearch))
    graph.add_node("build_context", make_build_context_node(meta=meta))
    graph.add_node("generate_sql", make_generate_sql_node(deps.chat_model))
    graph.add_node("validate_sql", make_validate_sql_node(deps.mysql, meta=meta))
    graph.add_node("fix_sql", make_fix_sql_node(deps.chat_model))
    graph.add_node("execute_sql", make_execute_sql_node(deps.mysql, max_rows=max_result_rows))

    graph.add_edge(START, "extract_keywords")

    # 节点 2/3/4 并行：同一超步扇出，build_context 作为汇合点
    for name in ("recall_fields", "recall_metrics", "recall_values"):
        graph.add_edge("extract_keywords", name)
        graph.add_edge(name, "build_context")

    graph.add_edge("build_context", "generate_sql")
    graph.add_edge("generate_sql", "validate_sql")
    graph.add_conditional_edges(
        "validate_sql",
        route_after_validate,
        {
            NEXT_EXECUTE: NEXT_EXECUTE,
            NEXT_FIX: NEXT_FIX,
            NEXT_END: END,
        },
    )
    graph.add_edge("fix_sql", "validate_sql")
    graph.add_edge("execute_sql", END)

    return graph.compile(checkpointer=checkpointer)
