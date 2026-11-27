"""节点 4 ``recall_values``：取值关键词 -> ES 全文检索，对齐真实取值。

不做 embedding：取值是「字符串精确/近精确匹配」问题，交给 ES 的
analyzer + match_phrase 比向量更可靠，也省一次 TEI 往返。

多个取值关键词并发检索，合并后按 (field, value) 去重、按 score 降序，
避免同一个取值被不同关键词重复召回。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.agent.nodes._shared import get_keywords
from app.agent.nodes.recall_fields import detect_time_hint
from app.agent.state import AgentState, RecalledValue
from app.conf import get_app_config, get_meta_config
from app.core import logger
from app.repositories.elasticsearch_repo import ElasticsearchRepository

__all__ = ["make_recall_values_node", "merge_values"]


def merge_values(batches: list[list[RecalledValue]]) -> list[RecalledValue]:
    """合并多批召回结果：同 (field, value) 保留高分，整体按 score 降序。"""
    best: dict[tuple[str, str], RecalledValue] = {}
    for batch in batches:
        for item in batch:
            key = (item.field, item.value)
            current = best.get(key)
            if current is None or item.score > current.score:
                best[key] = item
    return sorted(best.values(), key=lambda item: item.score, reverse=True)


def make_recall_values_node(
    elasticsearch: ElasticsearchRepository,
    *,
    top_k: int | None = None,
    relative_terms: tuple[str, ...] | None = None,
):
    """构造节点 4。``top_k`` 缺省取 ``retrieval.value_top_k``（每个关键词各自的上限）。"""
    limit = top_k if top_k is not None else get_app_config().retrieval.value_top_k
    # 时间表达（上个月 / 2026年10月）抽进 values 是允许的（见 keyword_extract prompt），
    # 它们由 SQL 的时间条件处理，ES 里本来就没有对应枚举值，不该报「取值缺失」。
    terms = (
        relative_terms
        if relative_terms is not None
        else tuple(get_meta_config().time.relative_terms)
    )

    async def recall_values(state: AgentState) -> dict[str, Any]:
        keywords = get_keywords(state)
        values = [v.strip() for v in keywords.values if v and v.strip()]
        if not values:
            logger.info("取值召回跳过：无取值关键词")
            return {"recalled_values": [], "missing_values": []}

        # field_name=None：用户只说了取值，没说落在哪个字段，交给 ES 全局匹配
        batches = await asyncio.gather(
            *(elasticsearch.search_values(None, value, limit) for value in values)
        )
        merged = merge_values(list(batches))
        logger.info("取值召回完成 | keywords={} hits={}", values, len(merged))

        # 逐关键词看 ES 是否给回结果——这是「用户这句话有没有被理解」最准的信号。
        # 不要事后拿关键词去和召回 value 做包含匹配：「心内科」并不是「心血管内科」的
        # 子串（差一个「管」字），靠别名命中时会被误判成缺失，变成满屏假告警。
        # 时间表达排除在外：「上个月」在 ES 里全无命中是正常的，不该惊动用户。
        missing: list[str] = []
        timed: list[str] = []
        for value, batch in zip(values, batches, strict=True):
            if batch:
                continue
            if detect_time_hint(value, terms):
                timed.append(value)
                continue
            missing.append(value)
        if timed:
            logger.info("取值未命中但属于时间表达，不告警 | timed={}", timed)

        delta: dict[str, Any] = {"recalled_values": merged, "missing_values": missing}
        if missing:
            # 不阻断流程：模型还能靠字段类型推断，但必须让用户知道这是猜的。
            logger.warning("取值未命中知识库，将交给模型模糊推断 | missing={}", missing)
            delta["warnings"] = [
                f"知识库中未找到「{value}」，已尝试按名称近似匹配，结果可能不准确。"
                for value in missing
            ]
        return delta

    return recall_values
