"""节点测试的共用假件：模型、Embedding、两个 Repository。

假件只模拟节点真正用到的那一个方法，签名与真实类保持一致。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage

from app.agent.state import RecalledField, RecalledMetric, RecalledValue


class FakeChatModel:
    """按预设内容回复；``error`` 非空时模拟调用失败。

    ``metadata`` 会写进 ``response_metadata``，用于模拟 ``finish_reason=length``
    这类「调用成功但输出被截断」的情况。
    """

    def __init__(
        self,
        content: str = "",
        error: Exception | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.content = content
        self.error = error
        self.metadata = metadata or {}
        self.calls: list[list[Any]] = []

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.calls.append(list(messages))
        if self.error is not None:
            raise self.error
        return AIMessage(content=self.content, response_metadata=dict(self.metadata))


class FakeEmbedder:
    def __init__(self, vector: list[float] | None = None) -> None:
        self.vector = vector or [0.1, 0.2, 0.3]
        self.calls: list[str] = []

    async def embed_one(self, text: str) -> list[float]:
        self.calls.append(text)
        return list(self.vector)


class FakeQdrant:
    def __init__(
        self,
        fields: list[RecalledField] | None = None,
        metrics: list[RecalledMetric] | None = None,
    ) -> None:
        self.fields = fields or []
        self.metrics = metrics or []
        self.field_calls: list[dict[str, Any]] = []
        self.metric_calls: list[dict[str, Any]] = []

    async def search_fields(self, vector: list[float], limit: int, **kwargs: Any):
        self.field_calls.append({"vector": vector, "limit": limit, **kwargs})
        return self.fields

    async def search_metrics(self, vector: list[float], limit: int, **kwargs: Any):
        self.metric_calls.append({"vector": vector, "limit": limit, **kwargs})
        return self.metrics


class FakeES:
    def __init__(self, hits: dict[str, list[RecalledValue]] | None = None) -> None:
        self.hits = hits or {}
        self.calls: list[tuple[str | None, str, int]] = []

    async def search_values(
        self, field_name: str | None, keyword: str, limit: int
    ) -> list[RecalledValue]:
        self.calls.append((field_name, keyword, limit))
        return list(self.hits.get(keyword, []))
