"""LangGraph 节点实现（节点 1-9：抽取 / 三路召回 / 上下文 / 生成 / 校验 / 修正 / 执行）。

每个节点都导出 ``make_xxx_node(deps...)`` 工厂：依赖（LLM / Embedding /
Repository / MetaConfig）在图构建时注入，节点函数体内不创建任何客户端。

注意：**不要**在 :mod:`app.agent.__init__` 里导入本包。``app.repositories``
依赖 ``app.agent.state``，若 ``app.agent`` 反向导入 nodes 会形成循环。
"""

from __future__ import annotations

from app.agent.nodes.build_context import (
    build_context_text,
    build_schema_context,
    make_build_context_node,
)
from app.agent.nodes.execute_sql import make_execute_sql_node
from app.agent.nodes.extract_keywords import make_extract_keywords_node, parse_keywords
from app.agent.nodes.fix_sql import make_fix_sql_node
from app.agent.nodes.generate_sql import extract_sql, make_generate_sql_node
from app.agent.nodes.recall_fields import (
    detect_time_hint,
    make_recall_fields_node,
    merge_fields,
)
from app.agent.nodes.recall_metrics import make_recall_metrics_node
from app.agent.nodes.recall_values import make_recall_values_node
from app.agent.nodes.validate_sql import (
    make_validate_sql_node,
    parse_context_columns,
    validate_sql_text,
)

__all__ = [
    "build_context_text",
    "build_schema_context",
    "detect_time_hint",
    "extract_sql",
    "make_build_context_node",
    "make_execute_sql_node",
    "make_extract_keywords_node",
    "make_fix_sql_node",
    "make_generate_sql_node",
    "make_recall_fields_node",
    "make_recall_metrics_node",
    "make_recall_values_node",
    "make_validate_sql_node",
    "merge_fields",
    "parse_context_columns",
    "parse_keywords",
    "validate_sql_text",
]
