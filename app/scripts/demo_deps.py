"""脚本共用的依赖装配：真连（``ClientManager``）或全假件（``--mock``）。

为什么单独一个模块：``run_nodes_demo``（逐节点）和 ``run_graph_demo``（走图）
需要完全相同的依赖集合，复制一份假件迟早会漂移——比如某个节点新增一个上游字段，
两份 mock 只改一处，另一处就会在离线自检里给出错误结论。

``--mock`` 的假件刻意做得「像真的」：召回结果只给字段表里真实存在、且与
mock SQL 引用的列完全一致的三个字段（``visit_id`` / ``visit_date`` / ``dept_name``），
这样 ``validate_sql`` 的列契约校验会真的跑一遍；如果不一致，离线自检会当场失败，
而不是等到真环境才发现上下文缺列。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from app.agent.graph import GraphDeps
from app.agent.state import (
    QueryResult,
    RecalledField,
    RecalledMetric,
    RecalledValue,
)
from app.clients import ClientManager, build_chat_model
from app.conf import AppConfig
from app.repositories import build_repositories

__all__ = ["MockChatModel", "build_mock_deps", "build_real_deps"]

#: ``--mock`` 下节点 6 返回的 SQL：字段与 :func:`_mock_fields` 完全对齐
MOCK_SQL = """```sql
SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
WHERE visit_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01')
  AND visit_date < DATE_FORMAT(CURDATE(), '%Y-%m-01')
GROUP BY dept_name
ORDER BY 门诊量 DESC
```"""

MOCK_KEYWORDS = {
    "metric_keywords": ["门诊量"],
    "dimension_keywords": ["科室", "月份"],
    "value_keywords": ["心内科"],
}


class MockChatModel:
    """固定返回预设文本，用来验证 Prompt 渲染与解析链路。

    ``content`` 为空时返回关键词 JSON（节点 1 的角色），否则原样返回
    （节点 6/8 用它模拟 ```sql 代码块）。
    """

    def __init__(self, content: str = "") -> None:
        self._content = content
        self.calls: list[Any] = []

    async def ainvoke(self, messages: list[Any]) -> Any:
        from langchain_core.messages import AIMessage

        self.calls.append(messages)
        if self._content:
            return AIMessage(content=self._content)
        return AIMessage(content=json.dumps(MOCK_KEYWORDS, ensure_ascii=False))


def _mock_fields() -> list[RecalledField]:
    specs = (
        ("visit_id", "bigint", "就诊流水号", 0.83),
        ("dept_name", "varchar(64)", "就诊科室名称", 0.79),
        ("visit_date", "date", "就诊日期", 0.55),
    )
    return [
        RecalledField(
            table="dwd_outpatient_visit",
            column=column,
            data_type=data_type,
            description=description,
            score=score,
        )
        for column, data_type, description, score in specs
    ]


def build_mock_deps(cfg: AppConfig) -> GraphDeps:
    """全假件：不连任何外部服务，仅验证 Prompt/解析/接线/校验/执行的分支。"""
    qdrant = SimpleNamespace(
        search_fields=AsyncMock(return_value=_mock_fields()),
        search_metrics=AsyncMock(
            return_value=[
                RecalledMetric(
                    name="门诊量",
                    expression="COUNT(DISTINCT visit_id)",
                    caliber="按就诊人次统计，含退号",
                    unit="人次",
                    table="dwd_outpatient_visit",
                    score=0.88,
                )
            ]
        ),
    )
    elasticsearch = SimpleNamespace(
        search_values=AsyncMock(
            return_value=[
                RecalledValue(field="dept_name", value="心血管内科", alias="心内科", score=6.2)
            ]
        )
    )
    mysql = SimpleNamespace(
        explain=AsyncMock(return_value=[{"table": "dwd_outpatient_visit", "type": "range"}]),
        execute_query=AsyncMock(
            return_value=QueryResult(
                columns=["科室", "门诊量"],
                rows=[{"科室": "心血管内科", "门诊量": 3}],
                row_count=1,
            )
        ),
    )
    return GraphDeps(
        fast_model=MockChatModel(),
        chat_model=MockChatModel(MOCK_SQL),
        embedder=SimpleNamespace(
            embed_one=AsyncMock(return_value=[0.01] * cfg.embedding.dimension)
        ),
        qdrant=qdrant,  # type: ignore[arg-type]
        elasticsearch=elasticsearch,  # type: ignore[arg-type]
        mysql=mysql,  # type: ignore[arg-type]
    )


def build_real_deps(cfg: AppConfig, manager: ClientManager) -> GraphDeps:
    """真连：向量库/ES/MySQL 用托管客户端，两个 LLM 角色分别取配置。"""
    repos = build_repositories(manager.mysql, manager.qdrant, manager.elasticsearch)
    return GraphDeps(
        fast_model=build_chat_model(cfg.llm.fast, purpose="fast"),
        chat_model=build_chat_model(cfg.llm.chat, purpose="chat"),
        embedder=manager.embedding,
        qdrant=repos.qdrant,
        elasticsearch=repos.elasticsearch,
        mysql=repos.mysql,
    )
