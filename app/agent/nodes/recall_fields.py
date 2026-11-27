"""节点 2 ``recall_fields``：维度/指标关键词 -> 向量 -> Qdrant 字段语义召回。

时间维度（上个月/本月/季度…）是**过滤条件**，语义上和「科室」这类分组列不是一回事：
混在同一条召回语句里时，时间列常被挤到第 10 名开外（实测 ``field_top_k=8`` 时
``dwd_outpatient_visit.visit_date`` 正好排第 10 被切掉，模型拿到没有日期列的上下文
只能回「元数据缺失」）。因此命中时间词时额外补一路「时间轴」召回：用固定文本
:data:`TIME_AXIS_TEXT` 检索，把各表的时间列捞回来，再按 (table, column) 合并去重。

补召回只在检测到时间意图时触发，不改变原有召回语义，也不靠调大 ``field_top_k`` 掩盖问题。
"""

from __future__ import annotations

import re
from typing import Any

from app.agent.nodes._shared import get_keywords, join_keywords
from app.agent.state import AgentState, RecalledField
from app.clients.embedding import EmbeddingClient
from app.conf import get_app_config, get_meta_config
from app.core import logger
from app.repositories.qdrant_repo import QdrantRepository

__all__ = ["TIME_AXIS_TEXT", "detect_time_hint", "make_recall_fields_node", "merge_fields"]

#: 时间轴召回的固定检索文本：只描述「时间/月份」，不掺业务词
TIME_AXIS_TEXT = "统计月份 统计日期 日期 时间"

#: 维度/取值里出现这些字，就认为用户要按时间筛选（相对时间词之外的口语说法）
_TIME_WORD_RE = re.compile(r"月|日|年|季度|周|星期|当天|今天|昨天|同期")

#: 补召回默认条数：够覆盖各表的时间列，又不至于把上下文灌满
DEFAULT_TIME_TOP_K = 6


def detect_time_hint(text: str, relative_terms: tuple[str, ...] = ()) -> str:
    """判断文本里是否有时间意图，返回命中的词（无则空串）。

    先匹配 ``meta_config.time.relative_terms`` 里的规范说法（上个月/本季度…），
    再退化为单字正则兜底（「按月份看」「近 30 天」这类没进词表的说法）。
    """
    body = text or ""
    for term in relative_terms:
        if term and term in body:
            return term
    match = _TIME_WORD_RE.search(body)
    return match.group(0) if match else ""


def merge_fields(
    batches: list[list[RecalledField]], *, limit: int | None = None
) -> list[RecalledField]:
    """合并多批字段召回：同 (table, column) 保留高分，按 score 降序，可截断。"""
    best: dict[tuple[str, str], RecalledField] = {}
    for batch in batches:
        for item in batch:
            key = (item.table.strip().lower(), item.column.strip().lower())
            current = best.get(key)
            if current is None or item.score > current.score:
                best[key] = item
    merged = sorted(best.values(), key=lambda item: item.score, reverse=True)
    return merged[:limit] if limit is not None else merged


def make_recall_fields_node(
    qdrant: QdrantRepository,
    embedder: EmbeddingClient,
    *,
    top_k: int | None = None,
    score_threshold: float | None = None,
    time_top_k: int = DEFAULT_TIME_TOP_K,
    relative_terms: tuple[str, ...] | None = None,
):
    """构造节点 2。``top_k`` 缺省取 ``retrieval.field_top_k``（构造期读一次，不每请求读配置）。"""
    limit = top_k if top_k is not None else get_app_config().retrieval.field_top_k
    terms = (
        relative_terms
        if relative_terms is not None
        else tuple(get_meta_config().time.relative_terms)
    )

    async def recall_fields(state: AgentState) -> dict[str, Any]:
        keywords = get_keywords(state)
        # 字段召回用「维度 + 指标」：维度命中的是分组列，指标命中的是度量所依赖的列
        text = join_keywords([keywords.dimensions, keywords.metrics])
        if not text:
            logger.info("字段召回跳过：无维度/指标关键词")
            return {"recalled_fields": []}

        vector = await embedder.embed_one(text)
        fields = await qdrant.search_fields(vector, limit=limit, score_threshold=score_threshold)

        # 时间维度单独补一路：相对时间词常落在 values（如「上个月」）而不是 dimensions
        hint_source = " ".join([text, state.get("query") or "", *keywords.values])
        hint = detect_time_hint(hint_source, terms)
        if hint and time_top_k > 0:
            extra = await qdrant.search_fields(
                await embedder.embed_one(f"{hint} {TIME_AXIS_TEXT}"),
                limit=time_top_k,
                score_threshold=score_threshold,
            )
            fields = merge_fields([fields, extra], limit=limit + time_top_k)
            logger.info(
                "字段召回补时间轴 | hint={} extra={} total={}",
                hint,
                len(extra),
                len(fields),
            )

        logger.info("字段召回完成 | query={} hits={}", text, len(fields))
        return {"recalled_fields": fields}

    return recall_fields
