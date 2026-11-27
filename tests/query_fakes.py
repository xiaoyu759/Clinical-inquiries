"""问数服务 / 接口测试共用的假件：一次真图 + 全假依赖，不连任何外部服务。

假件与 ``tests/agent/conftest.py`` 保持一致（复用同一批 Fake*），这里只补
「图跑得通」所需的 SQL 与 MySQL 假件，避免两个测试文件各写一份而漂移。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from langchain_core.messages import AIMessage

from app.agent.graph import GraphDeps
from app.agent.state import QueryResult, RecalledField, RecalledMetric, RecalledValue
from app.conf import get_app_config
from tests.agent.conftest import FakeChatModel, FakeEmbedder, FakeES, FakeQdrant

__all__ = [
    "FIELDS",
    "GOOD_SQL",
    "KEYWORDS_JSON",
    "ExplodingQdrant",
    "FakeMySQL",
    "PassThroughChatModel",
    "SlowQdrant",
    "make_deps",
]

KEYWORDS_JSON = json.dumps(
    {
        "metric_keywords": ["门诊量"],
        "dimension_keywords": ["科室", "月份"],
        "value_keywords": ["心内科"],
    },
    ensure_ascii=False,
)

#: 与 :data:`FIELDS` 的列完全对齐，保证 validate_sql 的列契约真的跑一遍
GOOD_SQL = """```sql
SELECT dept_name AS 科室, COUNT(DISTINCT visit_id) AS 门诊量
FROM dwd_outpatient_visit
WHERE visit_date >= DATE_FORMAT(DATE_SUB(CURDATE(), INTERVAL 1 MONTH), '%Y-%m-01')
GROUP BY dept_name
```"""

FIELDS = [
    RecalledField(table="dwd_outpatient_visit", column="visit_id", data_type="bigint", score=0.83),
    RecalledField(
        table="dwd_outpatient_visit",
        column="dept_name",
        data_type="varchar(64)",
        description="就诊科室名称",
        score=0.79,
    ),
    RecalledField(table="dwd_outpatient_visit", column="visit_date", data_type="date", score=0.55),
]


class PassThroughChatModel:
    """永远返回同一段文本（``content``），用于不需要修正的场景。"""

    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    async def ainvoke(self, messages: Any) -> AIMessage:
        self.calls += 1
        return AIMessage(content=self.content)


class SlowQdrant:
    """字段/指标召回都睡一会儿，用来验证心跳与超时（不产生任何命中）。"""

    def __init__(self, delay: float) -> None:
        self.delay = delay

    async def search_fields(self, *args: Any, **kwargs: Any) -> list[RecalledField]:
        await asyncio.sleep(self.delay)
        return []

    async def search_metrics(self, *args: Any, **kwargs: Any) -> list[RecalledMetric]:
        await asyncio.sleep(self.delay)
        return []


class ExplodingQdrant:
    """字段召回直接抛错，模拟向量库连接被重置。"""

    def __init__(self, message: str = "qdrant 连接被重置") -> None:
        self.message = message

    async def search_fields(self, *args: Any, **kwargs: Any) -> list[RecalledField]:
        raise RuntimeError(self.message)

    async def search_metrics(self, *args: Any, **kwargs: Any) -> list[RecalledMetric]:
        return []


class FakeMySQL:
    """解释计划恒通过、执行恒返回一行；``execute_error`` 非空时模拟执行失败。"""

    def __init__(self, *, execute_error: Exception | None = None) -> None:
        self.execute_error = execute_error
        self.explained: list[str] = []
        self.executed: list[str] = []

    async def explain(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        self.explained.append(sql)
        return [{"table": "dwd_outpatient_visit", "type": "range"}]

    async def execute_query(
        self, sql: str, params: Any = None, *, max_rows: int | None = None
    ) -> QueryResult:
        self.executed.append(sql)
        if self.execute_error is not None:
            raise self.execute_error
        rows = [{"科室": "心血管内科", "门诊量": 3}]
        return QueryResult(columns=["科室", "门诊量"], rows=rows, row_count=len(rows))


def make_deps(
    *,
    chat_model: Any | None = None,
    qdrant: Any | None = None,
    mysql: Any | None = None,
    elasticsearch: Any | None = None,
) -> GraphDeps:
    """一套跑得通全链路的假依赖。传入的对象会覆盖默认假件。"""
    return GraphDeps(
        fast_model=FakeChatModel(KEYWORDS_JSON),
        chat_model=chat_model or PassThroughChatModel(GOOD_SQL),
        embedder=FakeEmbedder([0.1] * get_app_config().embedding.dimension),
        qdrant=qdrant
        or FakeQdrant(
            fields=FIELDS,
            metrics=[
                RecalledMetric(
                    name="门诊量",
                    expression="COUNT(DISTINCT visit_id)",
                    caliber="按就诊人次统计",
                    table="dwd_outpatient_visit",
                    score=0.9,
                )
            ],
        ),
        elasticsearch=elasticsearch
        or FakeES({"心内科": [RecalledValue(field="dept_name", value="心血管内科", score=5.0)]}),
        mysql=mysql or FakeMySQL(),  # type: ignore[arg-type]
    )
