"""业务服务层：元数据知识库构建、问数查询编排。

服务层只做「业务编排」，不直接写 SQL / ES DSL / Qdrant 查询——那些属于
:mod:`app.repositories`；也不建连接——连接由 :mod:`app.clients` 在 lifespan 管理。
"""

from __future__ import annotations

from app.services.meta_kb import (
    KBBuildError,
    KBBuildReport,
    KBDocuments,
    MetaKBBuilder,
    field_payload,
    field_text,
    metric_payload,
    metric_text,
    value_document,
)
from app.services.query_service import (
    SSE_MEDIA_TYPE,
    QueryService,
    build_graph_deps,
)

__all__ = [
    "SSE_MEDIA_TYPE",
    "KBBuildError",
    "KBBuildReport",
    "KBDocuments",
    "MetaKBBuilder",
    "QueryService",
    "build_graph_deps",
    "field_payload",
    "field_text",
    "metric_payload",
    "metric_text",
    "value_document",
]
