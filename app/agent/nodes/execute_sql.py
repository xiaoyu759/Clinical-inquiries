"""节点 9 ``execute_sql``：把已通过校验的 SQL 真正跑一次，结果写进 ``state["result"]``。

三道闸门（顺序固定，任一不过就不碰数据库）：

1. **非空** —— 空 SQL 说明生成/修正链路已经失败，执行没有意义；
2. **必须已校验通过** —— ``state["sql_valid"] is True``。图上虽然只有
   ``validate_sql`` 通过才会走到这里，但节点自身再判一次，避免有人绕过图直接
   调用节点（脚本、单测、后续的子图复用）时把未校验 SQL 送进数据库；
3. **只读闸门** —— 仓储层 ``execute_query`` 内部仍会跑 ``assert_readonly_sql``，
   本节点额外把 ``ReadOnlyViolation`` 翻译成对用户可读的错误，而不是把仓储异常
   直接冒到 SSE。

截断保护由仓储承担：``execute_query(max_rows=...)`` 会多取一行来判断「是否还有
更多」，返回的 :class:`QueryResult` 里带 ``truncated`` 标记；本节点只负责把
``app_config.agent.max_result_rows`` 传下去（构造期读一次，不在每次执行时读 YAML）。

为什么失败时也返回一个空 ``QueryResult``：``state["result"]`` 是 SSE ``result``
消息的唯一来源，保持结构存在（而不是 ``None``）能让 API 层少一层判空，前端也能
把「0 行」与「没跑」区分开——后者由 ``state["error"]`` 表达。
"""

from __future__ import annotations

from typing import Any

from app.agent.nodes._shared import fuzzy_like_patterns
from app.agent.state import AgentState, QueryResult
from app.conf import get_app_config
from app.core import logger
from app.repositories.base import RepositoryError
from app.repositories.mysql_repo import MySQLRepository

__all__ = ["make_execute_sql_node"]

_ERROR_PREVIEW = 300


def _failed(reason: str) -> dict[str, Any]:
    """失败增量：清空结果 + 写明原因。"""
    return {"result": QueryResult(), "error": reason}


def make_execute_sql_node(
    mysql: MySQLRepository,
    *,
    max_rows: int | None = None,
    require_valid: bool = True,
):
    """构造节点 9。

    ``max_rows`` 缺省取 ``agent.max_result_rows``（默认 1000）；``require_valid``
    默认 True，只有测试或人工排查才应该关掉它。
    """
    limit = max_rows if max_rows is not None else get_app_config().agent.max_result_rows

    async def execute_sql(state: AgentState) -> dict[str, Any]:
        sql = (state.get("sql") or "").strip()
        if not sql:
            logger.warning("SQL 执行跳过 | 原因为空 SQL")
            return _failed("SQL 为空，无法执行")

        if require_valid and not state.get("sql_valid"):
            reason = (state.get("error") or "").strip() or "未知原因"
            logger.warning("SQL 执行被拒绝 | 未通过校验 | reason={}", reason)
            return _failed(f"SQL 未通过校验，拒绝执行：{reason}")

        try:
            result = await mysql.execute_query(sql, max_rows=limit)
        except RepositoryError as exc:
            # 只读越权 / 语法错误 / 超时都在这里：仓储异常统一归一到可读错误
            detail = str(exc).strip().replace("\n", " ")[:_ERROR_PREVIEW]
            logger.warning("SQL 执行失败 | type={} error={}", type(exc).__name__, detail)
            return _failed(f"SQL 执行失败：{detail}")
        except Exception as exc:  # 驱动层异常兜底，不让它冒到 SSE
            detail = str(exc).strip().replace("\n", " ")[:_ERROR_PREVIEW]
            logger.error("SQL 执行异常 | type={} error={}", type(exc).__name__, detail)
            return _failed(f"SQL 执行异常：{detail}")

        logger.info(
            "SQL 执行完成 | rows={} columns={} truncated={}",
            result.row_count,
            result.columns,
            result.truncated,
        )
        if result.truncated:
            logger.warning("查询结果已截断 | limit={} 仅返回前 {} 行", limit, result.row_count)

        delta: dict[str, Any] = {"result": result, "error": ""}
        # 模糊匹配必须在结果里说明：用户看到 4 行，会以为"就是这 4 个科室"，
        # 实际是"名字里带这个字的都算"。这里是最后一个能确认该事实的节点。
        patterns = fuzzy_like_patterns(sql)
        if patterns:
            logger.info("查询使用了模糊匹配 | patterns={}", patterns)
            delta["warnings"] = [
                f"结果按「{pattern}」近似匹配得出，可能包含名称相近但不相关的记录。"
                for pattern in patterns
            ]
        return delta

    return execute_sql
