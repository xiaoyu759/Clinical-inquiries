"""仓储层测试的共用假件。

设计原则：假件尽量贴近真实驱动的**契约**（``keys()`` / ``fetchmany()`` /
``row._mapping`` / ``result.rowcount``），这样测试验证的是仓储的调用方式，
而不是我们自己编的接口。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import mysql

from app.conf import MetaConfig
from app.repositories import (
    ElasticsearchRepository,
    MySQLRepository,
    QdrantRepository,
)


def compiled(statement: Any) -> str:
    """把 SQLAlchemy 语句编译成 MySQL 方言文本，供断言使用。"""
    return str(statement.compile(dialect=mysql.dialect()))


def row_of(mapping: dict[str, Any]) -> SimpleNamespace:
    """构造带 ``_mapping`` 的行对象（等价于 SQLAlchemy Row）。"""
    return SimpleNamespace(_mapping=mapping)


class FakeScalars:
    """``result.scalars()`` 的最小契约：仓储只用到 ``.all()``。"""

    def __init__(self, rows: Sequence[Any]) -> None:
        self._rows = list(rows)

    def all(self) -> list[Any]:
        return list(self._rows)


class FakeResult:
    """模拟 CursorResult 的游标语义（fetchmany 会推进位置）。"""

    def __init__(
        self,
        columns: Sequence[str],
        rows: Iterable[Any],
        rowcount: int = 0,
        delay: float = 0.0,
    ) -> None:
        self._columns = list(columns)
        self._rows = list(rows)
        self._pos = 0
        self.rowcount = rowcount
        self._delay = delay

    def keys(self) -> list[str]:
        return self._columns

    def fetchmany(self, size: int) -> list[Any]:
        chunk = self._rows[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    def fetchall(self) -> list[Any]:
        chunk = self._rows[self._pos :]
        self._pos = len(self._rows)
        return chunk

    def mappings(self) -> list[dict[str, Any]]:
        """模拟 ``result.mappings()``：迭代产出映射对象（可 ``dict(row)``）。"""
        return [row._mapping if hasattr(row, "_mapping") else dict(row) for row in self._rows]

    def scalars(self) -> FakeScalars:
        """模拟 ``result.scalars()``：``select(Entity)`` 时返回 ORM 实例序列。"""
        return FakeScalars(self._rows)

    async def tick(self) -> None:
        if self._delay:
            await asyncio.sleep(self._delay)


class FakeSession:
    """记录执行过的语句；可按语句内容返回不同结果。"""

    def __init__(self, result_factory: Any) -> None:
        self.executed: list[tuple[Any, dict[str, Any]]] = []
        self.commits = 0
        self.closed = False
        self._result_factory = result_factory

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> FakeResult:
        self.executed.append((statement, dict(params or {})))
        result = self._result_factory(statement, params or {})
        if isinstance(result, FakeResult):
            await result.tick()
        return result

    async def commit(self) -> None:
        self.commits += 1

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        self.closed = True
        return False


class FakeSessionMaker:
    """可调用对象，模拟 ``async_sessionmaker``：每次调用返回同一个 FakeSession。"""

    def __init__(self, session: FakeSession) -> None:
        self._session = session
        self.calls = 0

    def __call__(self) -> FakeSession:
        self.calls += 1
        return self._session


class FakeQdrant:
    def __init__(self, points: Sequence[Any]) -> None:
        self.points = list(points)
        self.calls: list[dict[str, Any]] = []

    async def query_points(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(points=self.points)


class FakeElasticsearch:
    def __init__(self, hits: Sequence[dict[str, Any]]) -> None:
        self.hits = list(hits)
        self.calls: list[dict[str, Any]] = []

    async def search(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"hits": {"hits": self.hits}}


@pytest.fixture
def meta() -> MetaConfig:
    """用默认值构造，避免测试与 conf/meta_config.yaml 的具体命名耦合。"""
    return MetaConfig()


@pytest.fixture
def session_factory() -> Any:
    """默认结果工厂：无行、rowcount=1。"""

    def factory(statement: Any, params: dict[str, Any]) -> FakeResult:
        return FakeResult([], [], rowcount=1)

    return factory


@pytest.fixture
def mysql_repo(meta: MetaConfig, session_factory: Any) -> tuple[MySQLRepository, FakeSession]:
    session = FakeSession(session_factory)
    repo = MySQLRepository(
        FakeSessionMaker(session),  # type: ignore[arg-type]
        meta=meta,
        max_rows=1000,
        timeout_seconds=2,
    )
    return repo, session


@pytest.fixture
def qdrant_repo(meta: MetaConfig) -> tuple[QdrantRepository, FakeQdrant]:
    fake = FakeQdrant([])
    repo = QdrantRepository(fake, meta=meta, score_threshold=0.4)  # type: ignore[arg-type]
    return repo, fake


@pytest.fixture
def es_repo(meta: MetaConfig) -> tuple[ElasticsearchRepository, FakeElasticsearch]:
    fake = FakeElasticsearch([])
    repo = ElasticsearchRepository(fake, meta=meta)  # type: ignore[arg-type]
    return repo, fake
