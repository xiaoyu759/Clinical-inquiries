"""LangGraph 问数流程的状态定义（唯一契约中心）。

所有节点签名统一为 ``async def node_name(state: AgentState) -> dict``，只返回状态
增量；节点、图边、SSE 消息、服务层返回结构都以本文件为准。

两条硬约定：
1. **回溯计数不进顶层**：``validate_sql`` ⇄ ``fix_sql`` 的重试次数放在
   :class:`SqlLoopState`（``state["sql_loop"]``），只影响这一条子回路，不污染
   全局会话状态。顶层状态只描述「问数结果」，不描述「循环进度」。
2. **request_id 贯穿全流程**：由 API 层生成 / 从请求头透传，写入 ContextVar
   （日志追踪）并冗余写入状态与 SSE 消息体，客户端据此串联一次问数的所有事件。
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

# --- 节点与状态枚举 -----------------------------------------------------------

NodeName = Literal[
    "extract_keywords",
    "recall_fields",
    "recall_metrics",
    "recall_values",
    "build_context",
    "generate_sql",
    "validate_sql",
    "fix_sql",
    "execute_sql",
]

NodeStatus = Literal["started", "succeeded", "failed", "retrying"]


# --- 节点间传递的业务对象 -----------------------------------------------------


class Keywords(BaseModel):
    """extract_keywords 产出：三类关键词，供三路召回分头使用。"""

    metrics: list[str] = Field(default_factory=list)  # 指标，如「门诊量」「平均住院日」
    dimensions: list[str] = Field(default_factory=list)  # 维度，如「科室」「月份」
    values: list[str] = Field(default_factory=list)  # 取值，如「心内科」


class RecalledField(BaseModel):
    """Qdrant 召回的字段候选。"""

    table: str
    column: str
    data_type: str = ""
    description: str = ""
    score: float = 0.0


class RecalledMetric(BaseModel):
    """Qdrant 召回的指标候选。caliber 是口径说明，SQL 生成必须遵守。"""

    name: str
    expression: str = ""
    caliber: str = ""
    unit: str = ""
    table: str = ""
    score: float = 0.0


class RecalledValue(BaseModel):
    """ES 召回的字段取值候选（用于 WHERE 条件对齐）。"""

    field: str
    value: str
    alias: str = ""
    score: float = 0.0


class QueryResult(BaseModel):
    """execute_sql 产出，直接映射为 SSE 的 result 消息体。"""

    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False  # 命中 agent.max_result_rows 上限时置 True


class ProgressEvent(BaseModel):
    """SSE ``progress`` 消息体。

    ``request_id`` 必填：与 ContextVar 日志追踪共用同一个值，前端可据此把
    进度事件、错误事件、结果事件归到同一次问数上。
    """

    request_id: str
    node: NodeName
    status: NodeStatus
    message: str = ""


# --- 子结构：SQL 校验/修正回环 -------------------------------------------------


class SqlLoopState(TypedDict, total=False):
    """``validate_sql`` ⇄ ``fix_sql`` 的回路状态。

    - ``retry_count``：已修正次数，进入 ``fix_sql`` 前自增；
    - ``max_retries``：上限，初始化时由 ``app_config.agent.sql_loop.max_retries``
      注入（默认 2）。超过则终止并由统一错误节点返回 ``state["error"]``。

    该结构不承载 SQL 内容与错误文本，二者分别在 ``state["sql"]`` / ``state["error"]``。
    """

    retry_count: int
    max_retries: int


def merge_sql_loop(left: SqlLoopState | None, right: SqlLoopState | None) -> SqlLoopState:
    """``sql_loop`` 的 reducer：允许节点只返回部分字段（如只有 retry_count）。

    节点写法：``return {"sql_loop": {"retry_count": state["sql_loop"]["retry_count"] + 1}}``
    不要返回整个 AgentState。
    """
    merged: SqlLoopState = {**(left or {}), **(right or {})}
    return merged


def init_sql_loop(max_retries: int = 2) -> SqlLoopState:
    """构造回环初始值，供 :func:`initial_state` 与测试使用。"""
    return {"retry_count": 0, "max_retries": max_retries}


# --- 主状态 -------------------------------------------------------------------


class AgentState(TypedDict, total=False):
    """问数流程的全局状态。``total=False``：节点按需产出增量字段。

    字段与 CLAUDE.md / AGENTS.md 流程表一一对应，新增字段须同步登记文档。
    """

    # 追踪
    request_id: str  # 贯穿日志、SSE、状态；与 ContextVar 中同源

    # 节点 1
    query: str
    keywords: Keywords

    # 节点 2 / 3 / 4（并行召回）
    recalled_fields: list[RecalledField]
    recalled_metrics: list[RecalledMetric]
    recalled_values: list[RecalledValue]
    # 用户提到了、但 ES 按该关键词一条都没召回回来的取值（如「科」）。
    # 由 recall_values 产出，build_context 据此在上下文里写【取值告警】。
    missing_values: list[str]

    # 节点 5
    context: str  # 受控 schema 上下文，只含白名单表与口径说明

    # 节点 6 / 8
    sql: str

    # 节点 7
    sql_valid: bool
    error: str  # 最近一次失败原因，供 fix_sql 读取；成功后由节点清空

    # 节点 9
    result: QueryResult

    # 非致命提示：流程照常往下走，但结果需要前端/用户留意。
    # 例：取值关键词在知识库里找不到，模型只能模糊推断（此时不能装作"精确命中"）。
    # 用 add reducer：多路召回并行写、或将来别的节点也追加提示时不会互相覆盖。
    warnings: Annotated[list[str], operator.add]

    # 子回路（见 SqlLoopState 说明）
    sql_loop: Annotated[SqlLoopState, merge_sql_loop]


def initial_state(request_id: str, query: str, max_retries: int = 2) -> AgentState:
    """一次问数的初始状态。``request_id`` 由 API 层生成后传入。"""
    return {
        "request_id": request_id,
        "query": query,
        "warnings": [],  # reducer 的起点：首个节点追加时才有 left 值
        "sql_loop": init_sql_loop(max_retries),
    }
