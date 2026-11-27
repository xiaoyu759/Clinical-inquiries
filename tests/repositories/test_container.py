"""仓储容器与依赖注入测试：确认注入的是既有连接池，不是新建连接。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.conf.meta_config import (
    CollectionsConfig,
    ElasticsearchIndices,
    MetaConfig,
    QdrantCollections,
)
from app.repositories import (
    ElasticsearchRepository,
    MySQLRepository,
    QdrantRepository,
    Repositories,
    build_repositories,
)


def _clients() -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace, Any, Any, Any]:
    sessionmaker = object()
    qdrant_client = object()
    es_client = object()
    return (
        SimpleNamespace(sessionmaker=sessionmaker),
        SimpleNamespace(client=qdrant_client),
        SimpleNamespace(client=es_client),
        sessionmaker,
        qdrant_client,
        es_client,
    )


def test_build_repositories_reuses_injected_pool_objects() -> None:
    mysql_client, qdrant_client, es_client, sessionmaker, qdrant_raw, es_raw = _clients()

    repos = build_repositories(mysql_client, qdrant_client, es_client)

    assert isinstance(repos, Repositories)
    assert isinstance(repos.mysql, MySQLRepository)
    assert isinstance(repos.qdrant, QdrantRepository)
    assert isinstance(repos.elasticsearch, ElasticsearchRepository)
    # 关键：持有的是同一个池/客户端对象，不是新建的
    assert repos.mysql.client is sessionmaker
    assert repos.qdrant.client is qdrant_raw
    assert repos.elasticsearch.client is es_raw


def test_build_repositories_passes_meta_config_through() -> None:
    mysql_client, qdrant_client, es_client, *_ = _clients()
    meta = MetaConfig(
        collections=CollectionsConfig(
            qdrant=QdrantCollections(fields="f_collection", metrics="m_collection"),
            elasticsearch=ElasticsearchIndices(values="v_index"),
        )
    )

    repos = build_repositories(mysql_client, qdrant_client, es_client, meta=meta)

    assert repos.qdrant.fields_collection == "f_collection"
    assert repos.qdrant.metrics_collection == "m_collection"
    assert repos.elasticsearch.index == "v_index"


def test_di_getter_caches_repositories_on_app_state() -> None:
    """同一个 app 内多次依赖注入必须拿到同一份仓储（进而同一连接池）。"""
    from app.api.deps import get_repositories

    mysql_client, qdrant_client, es_client, sessionmaker, *_ = _clients()
    state = SimpleNamespace()
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    clients = SimpleNamespace(mysql=mysql_client, qdrant=qdrant_client, elasticsearch=es_client)

    first = get_repositories(request, clients)  # type: ignore[arg-type]
    second = get_repositories(request, clients)  # type: ignore[arg-type]

    assert first is second
    assert state.repositories is first
    assert first.mysql.client is sessionmaker
