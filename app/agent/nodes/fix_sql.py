"""节点 8 ``fix_sql``：把校验失败原因 + 原 SQL + 上下文交给模型改写一版。

职责边界：本节点**只做改写**，不判断能否再试。回环上限由 ``state["sql_loop"]`` 决定：

- ``retry_count`` 在本节点自增（每改写一次 +1），``max_retries`` 来自
  ``app_config.agent.sql_loop.max_retries``；
- 已达上限时不再调模型，直接把 ``error`` 改成终止原因——图上的条件边据此结束回环，
  这样「次数用尽」与「LLM 调用失败」在日志和 SSE 里是两种可区分的情况。

成功时清空 ``error`` 并复位 ``sql_valid``，让下一轮 ``validate_sql`` 拿到干净状态。
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from app.agent.nodes._shared import message_text, truncation_note
from app.agent.nodes.generate_sql import extract_sql
from app.agent.state import AgentState
from app.core import logger
from app.prompt import PromptVariableError, render

__all__ = ["PROMPT_NAME", "make_fix_sql_node"]

PROMPT_NAME = "sql_fix"

_RAW_PREVIEW = 200


def _loop(state: AgentState) -> tuple[int, int]:
    loop = state.get("sql_loop") or {}
    return int(loop.get("retry_count") or 0), int(loop.get("max_retries") or 0)


def make_fix_sql_node(model: BaseChatModel, *, prompt_name: str = PROMPT_NAME):
    """构造节点 8。``model`` 与节点 6 用同一个 ``llm.chat`` 即可。"""

    async def fix_sql(state: AgentState) -> dict[str, Any]:
        retry_count, max_retries = _loop(state)
        if max_retries and retry_count >= max_retries:
            reason = f"SQL 校验连续失败已达上限 {max_retries} 次，终止修正"
            logger.warning("SQL 修正终止 | retry_count={} max={}", retry_count, max_retries)
            return {"sql": "", "sql_valid": False, "error": reason}

        sql = (state.get("sql") or "").strip()
        error = (state.get("error") or "").strip()
        context = (state.get("context") or "").strip()
        if not sql or not error:
            # 没有 SQL 就没有可修的对象（生成阶段就失败了）。这里也自增次数，
            # 否则条件边会一直判「还能再试」，图上形成空转死循环。
            logger.warning("SQL 修正跳过 | has_sql={} has_error={}", bool(sql), bool(error))
            return {
                "sql": "",
                "sql_valid": False,
                "error": "缺少待修正的 SQL 或失败原因，无法进入修正",
                "sql_loop": {"retry_count": retry_count + 1},
            }

        try:
            prompt = render(prompt_name, sql=sql, error=error, context=context)
        except PromptVariableError as exc:
            logger.error("Prompt 渲染失败 | prompt={} error={}", prompt_name, exc)
            raise

        try:
            message = await model.ainvoke([HumanMessage(content=prompt)])
        except Exception as exc:
            logger.error("SQL 修正调用 LLM 失败 | error={}", exc)
            return {
                "sql": "",
                "sql_valid": False,
                "error": f"SQL 修正调用 LLM 失败: {exc}",
                "sql_loop": {"retry_count": retry_count + 1},
            }

        raw = message_text(message)
        fixed = extract_sql(raw)
        if fixed is None:
            note = truncation_note(message)
            if note:
                logger.error("SQL 修正结果不完整 | {} | raw={}", note, raw[:_RAW_PREVIEW])
                return {
                    "sql": "",
                    "sql_valid": False,
                    "error": f"修正结果不完整：{note}",
                    "sql_loop": {"retry_count": retry_count + 1},
                }
            logger.warning("SQL 修正结果提取失败 | raw={}", raw[:_RAW_PREVIEW])
            return {
                "sql": "",
                "sql_valid": False,
                "error": (
                    "修正结果不符合格式：未找到 ```sql 代码块。"
                    f"原始输出前 {_RAW_PREVIEW} 字：{raw.strip()[:_RAW_PREVIEW]}"
                ),
                "sql_loop": {"retry_count": retry_count + 1},
            }

        logger.info(
            "SQL 修正完成 | retry={}/{} chars={}",
            retry_count + 1,
            max_retries,
            len(fixed),
        )
        logger.debug("修正后的 SQL | sql={}", fixed)
        return {
            "sql": fixed,
            "sql_valid": False,
            "error": "",
            "sql_loop": {"retry_count": retry_count + 1},
        }

    return fix_sql
