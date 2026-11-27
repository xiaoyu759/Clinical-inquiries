"""节点 3 ``recall_metrics``：指标关键词 -> 向量 -> Qdrant 指标语义召回。

与字段召回的区别：只用 ``metrics``，不掺维度词。指标集合里存的是口径说明，
掺入「科室」「月份」这类维度词会把相似度拉平，反而挤掉正确指标。
"""

from __future__ import annotations

from typing import Any

from app.agent.nodes._shared import get_keywords, join_keywords
from app.agent.state import AgentState
from app.clients.embedding import EmbeddingClient
from app.conf import get_app_config
from app.core import logger
from app.repositories.qdrant_repo import QdrantRepository

__all__ = ["make_recall_metrics_node"]


def make_recall_metrics_node(
    qdrant: QdrantRepository,
    embedder: EmbeddingClient,
    *,
    top_k: int | None = None,
    score_threshold: float | None = None,
):
    """构造节点 3。``top_k`` 缺省取 ``retrieval.metric_top_k``。"""
    limit = top_k if top_k is not None else get_app_config().retrieval.metric_top_k

    async def recall_metrics(state: AgentState) -> dict[str, Any]:
        keywords = get_keywords(state)
        text = join_keywords([keywords.metrics])
        if not text:
            logger.info("指标召回跳过：无指标关键词")
            return {"recalled_metrics": []}

        vector = await embedder.embed_one(text)
        metrics = await qdrant.search_metrics(vector, limit=limit, score_threshold=score_threshold)
        logger.info("指标召回完成 | query={} hits={}", text, len(metrics))
        return {"recalled_metrics": metrics}

    return recall_metrics
