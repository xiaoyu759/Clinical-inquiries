"""客户端初始化测试：配置解析、连接对象构造、生命周期、依赖注入。

全部为离线测试（不发起网络请求）：
- SQLAlchemy / Qdrant / ES 客户端构造都是惰性的，不建连；
- Embedding 通过 httpx.MockTransport 打桩。
真实 ping 测试见文件末尾，默认 skip（需 MEDQ_IT=1 + 基础设施就绪）。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from app.clients import (
    ClientConnectError,
    ClientError,
    ClientManager,
    ClientNotConnectedError,
    ElasticsearchClient,
    EmbeddingClient,
    MySQLClient,
    QdrantClientWrapper,
    get_clients,
    get_elasticsearch,
    get_embeddings,
    get_mysql,
    get_mysql_sessionmaker,
    get_qdrant,
)
from app.clients.base import BaseAsyncClient
from app.conf import AppConfig
from tests.conftest import RUN_INTEGRATION, port_open

# --- MySQL -------------------------------------------------------------------


async def test_mysql_builds_asyncmy_engine_from_config(app_config: AppConfig) -> None:
    client = MySQLClient(app_config.mysql)
    await client.connect()

    url = client.engine.url
    assert url.drivername == "mysql+asyncmy"
    assert url.host == "127.0.0.1"
    assert url.port == 3307
    assert url.database == "dw"
    # 口令中的 @ : / 必须转义，否则连接串会被截断
    rendered = url.render_as_string(hide_password=False)
    assert "p%40ss%3Aw%2Frd" in rendered
    assert rendered.endswith("charset=utf8mb4")

    await client.close()


async def test_mysql_pool_params(app_config: AppConfig) -> None:
    client = MySQLClient(app_config.mysql)
    await client.connect()
    pool = client.engine.pool
    assert pool.size() == 4
    assert pool._max_overflow == 6
    assert pool._pre_ping is True
    await client.close()


async def test_mysql_access_before_connect_raises(app_config: AppConfig) -> None:
    client = MySQLClient(app_config.mysql)
    assert client.is_connected is False
    with pytest.raises(ClientNotConnectedError):
        _ = client.engine
    with pytest.raises(ClientNotConnectedError):
        _ = client.sessionmaker


async def test_mysql_connect_and_close_are_idempotent(app_config: AppConfig) -> None:
    client = MySQLClient(app_config.mysql)
    await client.connect()
    engine = client.engine
    await client.connect()
    assert client.engine is engine, "重复 connect 不应重建连接池"

    await client.close()
    assert client.is_connected is False
    await client.close()  # 不抛异常
    assert client.is_connected is False


async def test_mysql_session_is_usable_after_connect(app_config: AppConfig) -> None:
    client = MySQLClient(app_config.mysql)
    await client.connect()
    assert client.sessionmaker.kw["expire_on_commit"] is False
    await client.close()


# --- Qdrant / Elasticsearch --------------------------------------------------


async def test_qdrant_wrapper_constructed_without_network(app_config: AppConfig) -> None:
    client = QdrantClientWrapper(app_config.qdrant)
    await client.connect()
    assert client.is_connected is True
    assert type(client.client).__name__ == "AsyncQdrantClient"
    await client.close()
    assert client.is_connected is False


async def test_es_client_uses_basic_auth_when_configured(app_config: AppConfig) -> None:
    client = ElasticsearchClient(app_config.elasticsearch)
    await client.connect()
    assert type(client.client).__name__ == "AsyncElasticsearch"
    assert app_config.elasticsearch.effective_auth == ("elastic", "es-pwd")
    await client.close()


async def test_es_auth_ignored_when_placeholder(placeholder_config: AppConfig) -> None:
    # 默认配置里 username 是 <ES_USERNAME>，不能被当成真实账号发出去
    assert placeholder_config.elasticsearch.effective_auth is None
    client = ElasticsearchClient(placeholder_config.elasticsearch)
    await client.connect()
    assert client.is_connected is True
    await client.close()


# --- Embedding ---------------------------------------------------------------


def _mock_embedding(dim: int, calls: list[list[str]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/embed"
        inputs = json.loads(request.content)["inputs"]
        calls.append(inputs)
        return httpx.Response(200, json=[[0.1] * dim for _ in inputs])

    return httpx.MockTransport(handler)


async def test_embedding_batches_by_config(app_config: AppConfig) -> None:
    calls: list[list[str]] = []
    client = EmbeddingClient(app_config.embedding, transport=_mock_embedding(8, calls))
    await client.connect()

    vectors = await client.embed(["a", "b", "c", "d", "e"])
    assert len(vectors) == 5
    assert [len(batch) for batch in calls] == [2, 2, 1], "batch_size=2 应按 2/2/1 切分"
    assert calls[0] == ["a", "b"], "顺序必须与入参一致"
    assert all(len(v) == 8 for v in vectors)

    assert await client.embed([]) == []
    await client.close()


async def test_embedding_rejects_dimension_mismatch(app_config: AppConfig) -> None:
    calls: list[list[str]] = []
    client = EmbeddingClient(app_config.embedding, transport=_mock_embedding(3, calls))
    await client.connect()
    with pytest.raises(ClientError) as exc:
        await client.embed(["a"])
    assert "维度" in str(exc.value)
    await client.close()


async def test_embedding_ping_uses_health_endpoint(app_config: AppConfig) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200)

    client = EmbeddingClient(app_config.embedding, transport=httpx.MockTransport(handler))
    await client.connect()
    await client.ping()
    assert paths == ["/health"]
    await client.close()


# --- ClientManager -----------------------------------------------------------


async def test_manager_connect_without_verify_then_close(app_config: AppConfig) -> None:
    manager = ClientManager(app_config)
    assert not any(c.is_connected for c in manager.clients), "构造阶段不得建连"

    await manager.connect(verify=False)
    assert all(c.is_connected for c in manager.clients)

    await manager.close()
    assert not any(c.is_connected for c in manager.clients)


async def test_manager_rolls_back_when_one_client_fails(
    app_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ClientManager(app_config)

    async def boom(self: BaseAsyncClient) -> None:
        raise ConnectionError("qdrant 不可达")

    monkeypatch.setattr(QdrantClientWrapper, "_do_connect", boom)

    with pytest.raises(ClientConnectError) as exc:
        await manager.connect(verify=False)
    assert "qdrant" in exc.value.failures
    assert all(not c.is_connected for c in manager.clients), "失败后必须回滚已建资源"


async def test_manager_verify_failure_raises(
    app_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ClientManager(app_config)

    async def ok_ping(self: BaseAsyncClient) -> None:
        return None

    async def dead_ping(self: BaseAsyncClient) -> None:
        raise TimeoutError("探活超时")

    # 只有 ES 探活失败，其余三个打桩成功，避免测试依赖真实基础设施
    monkeypatch.setattr(MySQLClient, "ping", ok_ping)
    monkeypatch.setattr(QdrantClientWrapper, "ping", ok_ping)
    monkeypatch.setattr(EmbeddingClient, "ping", ok_ping)
    monkeypatch.setattr(ElasticsearchClient, "ping", dead_ping)

    with pytest.raises(ClientConnectError) as exc:
        await manager.connect(verify=True)
    assert "elasticsearch" in exc.value.failures
    assert all(not c.is_connected for c in manager.clients), "探活失败同样要回滚"


async def test_manager_ping_returns_status_map(
    app_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = ClientManager(app_config)
    await manager.connect(verify=False)

    async def dead_ping(self: BaseAsyncClient) -> None:
        raise TimeoutError("无基础设施")

    for cls in (MySQLClient, QdrantClientWrapper, ElasticsearchClient, EmbeddingClient):
        monkeypatch.setattr(cls, "ping", dead_ping)

    status = await manager.ping()
    assert set(status) == {"mysql", "qdrant", "elasticsearch", "embedding"}
    assert all(v is False for v in status.values()), "探活失败不抛异常，只返回 False"
    await manager.close()


async def test_manager_context_manager(app_config: AppConfig) -> None:
    async with ClientManager(app_config, verify=False) as manager:
        assert all(c.is_connected for c in manager.clients)
    assert all(not c.is_connected for c in manager.clients)


# --- 依赖注入 ----------------------------------------------------------------


def _fake_request(manager: ClientManager | None) -> SimpleNamespace:
    state = SimpleNamespace()
    if manager is not None:
        state.clients = manager
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def test_di_getters_return_same_pool_instance(app_config: AppConfig) -> None:
    manager = ClientManager(app_config)
    await manager.connect(verify=False)
    request = _fake_request(manager)

    engine_1 = get_mysql(get_clients(request))
    engine_2 = get_mysql(get_clients(request))
    assert engine_1 is engine_2, "每次请求必须复用同一个连接池"
    assert engine_1 is manager.mysql.engine

    assert get_qdrant(get_clients(request)) is manager.qdrant.client
    assert get_elasticsearch(get_clients(request)) is manager.elasticsearch.client
    assert get_embeddings(get_clients(request)) is manager.embedding
    assert get_mysql_sessionmaker(get_clients(request)) is manager.mysql.sessionmaker

    await manager.close()


def test_di_getter_raises_without_lifespan(app_config: AppConfig) -> None:
    with pytest.raises(RuntimeError, match="lifespan"):
        get_clients(_fake_request(None))


# --- 真实连接（默认跳过）-----------------------------------------------------
# 开启方式：MEDQ_IT=1，且 .env 配好真实凭据、基础设施可达。


@pytest.mark.skipif(not RUN_INTEGRATION, reason="真实连接测试需显式开启：MEDQ_IT=1")
async def test_mysql_real_ping() -> None:
    from app.conf import get_app_config

    assert port_open("127.0.0.1", 3306), "MySQL 端口未开放"
    client = MySQLClient(get_app_config().mysql)
    await client.connect()
    await client.ping()
    await client.close()


@pytest.mark.skipif(not RUN_INTEGRATION, reason="真实连接测试需显式开启：MEDQ_IT=1")
async def test_qdrant_real_ping() -> None:
    from app.conf import get_app_config

    assert port_open("127.0.0.1", 6333), "Qdrant 端口未开放"
    client = QdrantClientWrapper(get_app_config().qdrant)
    await client.connect()
    await client.ping()
    await client.close()
