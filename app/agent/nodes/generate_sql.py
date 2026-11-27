"""节点 6 ``generate_sql``：受控 schema 上下文 + 问题 -> 单条 SELECT。

失败口径（与 :mod:`app.agent.nodes.extract_keywords` 保持一致）：

- **LLM 调用失败**（网络/鉴权/超时）→ 写 ``state["error"]``，由上层统一错误节点决定终止；
- **格式失败**（模型没按 ```sql 代码块输出）→ 同样写 ``state["error"]``，但 ``sql`` 置空，
  不能拿一段「看起来像 SQL 的话」去执行——宁可报错也不猜；
- **成功** → 写 ``state["sql"]`` 并清空 ``error``，让 validate_sql 拿到干净输入。

``context`` 为空时直接拒绝：没有元数据的 SQL 只能靠模型编表名，比不生成更危险。
"""

from __future__ import annotations

import re
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from app.agent.nodes._shared import message_text, truncation_note
from app.agent.state import AgentState
from app.core import logger
from app.prompt import PromptVariableError, render

__all__ = ["PROMPT_NAME", "extract_sql", "make_generate_sql_node"]

PROMPT_NAME = "sql_generate"

#: 代码围栏：```sql / ```SQL / ```mysql / 无语言标记都算
_FENCE_RE = re.compile(
    r"```[ \t]*(?P<lang>[A-Za-z0-9_+-]*)[ \t]*\r?\n?(?P<body>.*?)```",
    re.DOTALL,
)
#: 明确的 SQL 语言标记（优先于无标记围栏）
_SQL_LANGS = frozenset({"sql", "mysql", "mariadb"})
#: 无语言标记的围栏，仅当内容以 SELECT / WITH 开头才认（避免误取 json 块）
_SQL_START_RE = re.compile(r"^\s*(?:--[^\n]*\r?\n\s*)*(?:SELECT|WITH)\b", re.IGNORECASE)
#: 兜底：模型写了 ```sql 却忘记闭合围栏
_OPEN_FENCE_RE = re.compile(
    r"```[ \t]*(?:sql|mysql|mariadb)\b[ \t]*\r?\n?(?P<body>.*)", re.IGNORECASE | re.DOTALL
)

_RAW_PREVIEW = 200


def _normalize(body: str) -> str | None:
    """去掉首尾空白与结尾分号；不允许在这里偷偷删掉「多语句」里的分号。"""
    sql = body.replace("\r\n", "\n").strip()
    sql = sql.rstrip().rstrip(";").strip()
    return sql or None


def extract_sql(raw: str) -> str | None:
    """从模型输出里提取 SQL；提取不到返回 ``None``。

    鲁棒性来源（按优先级）：
    1. 优先取带 ``sql``/``mysql`` 标记的代码块；
    2. 其次是「无语言标记但内容以 SELECT/WITH 开头」的代码块（模型常省略标记）；
    3. 最后兜底「有开围栏没闭围栏」的情况。
    代码块外的解释文字一律忽略——这正是要求模型只输出代码块的原因。
    """
    text = raw or ""
    explicit: list[str] = []
    unlabeled: list[str] = []

    for match in _FENCE_RE.finditer(text):
        lang = match.group("lang").strip().lower()
        body = match.group("body")
        if lang in _SQL_LANGS:
            explicit.append(body)
        elif not lang and _SQL_START_RE.match(body):
            unlabeled.append(body)

    for body in [*explicit, *unlabeled]:
        sql = _normalize(body)
        if sql:
            return sql

    tail = _OPEN_FENCE_RE.search(text)
    if tail is not None:
        body = tail.group("body").replace("```", "")
        if _SQL_START_RE.match(body):
            return _normalize(body)
    return None


def make_generate_sql_node(
    model: BaseChatModel,
    *,
    prompt_name: str = PROMPT_NAME,
):
    """构造节点 6。``model`` 建议用 ``build_chat_model(cfg.llm.chat, purpose="chat")``。"""

    async def generate_sql(state: AgentState) -> dict[str, Any]:
        query = (state.get("query") or "").strip()
        context = (state.get("context") or "").strip()

        if not query:
            logger.warning("SQL 生成跳过：query 为空")
            return {"sql": "", "error": "问题为空，无法生成 SQL"}
        if not context:
            # 上下文为空几乎总是上游失败（关键词抽取被截断 / 召回全被过滤）导致的。
            # 把上游原因带上，否则最终只看到「上下文为空」，排查得从日志倒推。
            upstream = (state.get("error") or "").strip()
            reason = "schema 上下文为空：没有可用表/字段，拒绝在无元数据条件下生成 SQL"
            if upstream:
                reason = f"{reason}；上游错误：{upstream}"
            logger.warning("SQL 生成跳过：schema 上下文为空")
            return {"sql": "", "error": reason}

        try:
            prompt = render(prompt_name, query=query, context=context)
        except PromptVariableError as exc:  # 模板损坏属于部署问题，直接暴露
            logger.error("Prompt 渲染失败 | prompt={} error={}", prompt_name, exc)
            raise

        try:
            message = await model.ainvoke([HumanMessage(content=prompt)])
        except Exception as exc:
            logger.error("SQL 生成调用 LLM 失败 | error={}", exc)
            return {"sql": "", "error": f"SQL 生成调用 LLM 失败: {exc}"}

        raw = message_text(message)
        sql = extract_sql(raw)
        if sql is None:
            note = truncation_note(message)
            if note:
                logger.error("SQL 提取失败 | {} | raw={}", note, raw[:_RAW_PREVIEW])
                return {"sql": "", "error": f"模型输出不完整：{note}"}
            logger.warning("SQL 提取失败（未找到 ```sql 代码块）| raw={}", raw[:_RAW_PREVIEW])
            return {
                "sql": "",
                "error": (
                    "模型输出不符合格式：未找到 ```sql 代码块。"
                    f"原始输出前 {_RAW_PREVIEW} 字：{raw.strip()[:_RAW_PREVIEW]}"
                ),
            }

        logger.info("SQL 生成完成 | chars={} lines={}", len(sql), sql.count("\n") + 1)
        logger.debug("生成的 SQL | sql={}", sql)
        return {"sql": sql, "error": ""}

    return generate_sql
