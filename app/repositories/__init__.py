"""仓储层：节点与服务访问数据的唯一通道。

分三套：:class:`MySQLRepository`（业务库读写 + 元数据写入）、
:class:`QdrantRepository`（字段/指标向量召回）、
:class:`ElasticsearchRepository`（取值全文召回）。

注入方式：通过 :func:`build_repositories` 用 lifespan 建好的客户端一次性组装，
再挂到 ``app.state.repositories``；节点拿到的是 :class:`Repositories` 容器，
不感知具体客户端，也不会在调用时新建连接。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.clients import ElasticsearchClient, MySQLClient, QdrantClientWrapper
from app.conf import MetaConfig
from app.repositories.base import (
    BaseRepository,
    InvalidIdentifierError,
    QueryExecutionError,
    QueryTimeoutError,
    ReadOnlyViolation,
    RepositoryError,
    RetrievalError,
    chunked,
)
from app.repositories.elasticsearch_repo import ElasticsearchRepository, build_values_query
from app.repositories.mysql_repo import MySQLRepository, assert_readonly_sql, is_readonly_sql
from app.repositories.qdrant_repo import QdrantRepository

__all__ = [
    "BaseRepository",
    "ElasticsearchRepository",
    "InvalidIdentifierError",
    "MySQLRepository",
    "QdrantRepository",
    "QueryExecutionError",
    "QueryTimeoutError",
    "ReadOnlyViolation",
    "Repositories",
    "RepositoryError",
    "RetrievalError",
    "assert_readonly_sql",
    "build_repositories",
    "build_values_query",
    "chunked",
    "is_readonly_sql",
]


@dataclass(frozen=True, slots=True)
class Repositories:
    """三套仓储的容器，作为节点/服务的构造参数传递。"""

    mysql: MySQLRepository
    qdrant: QdrantRepository
    elasticsearch: ElasticsearchRepository


def build_repositories(
    mysql: MySQLClient,
    qdrant: QdrantClientWrapper,
    elasticsearch: ElasticsearchClient,
    *,
    meta: MetaConfig | None = None,
) -> Repositories:
    """用已连接的客户端组装仓储容器。

    只取客户端的连接池/客户端对象，本身不建连；调用时机应在客户端
    ``connect()`` 之后（否则会话工厂仍为 ``None``，会抛 ``ClientNotConnectedError``）。
    """
    return Repositories(
        mysql=MySQLRepository(mysql.sessionmaker, meta=meta),
        qdrant=QdrantRepository(qdrant.client, meta=meta),
        elasticsearch=ElasticsearchRepository(elasticsearch.client, meta=meta),
    )
