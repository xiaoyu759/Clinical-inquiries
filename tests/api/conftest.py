"""API 测试公共 fixture：复用真实 ClientManager，但不连外部服务。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI

from app.api import create_app
from app.clients import ClientManager
from app.clients.base import BaseAsyncClient
from app.conf import AppConfig


@pytest.fixture
async def manager(app_config: AppConfig) -> AsyncIterator[ClientManager]:
    instance = ClientManager(app_config)
    await instance.connect(verify=False)  # 只建池，不探活
    yield instance
    await instance.close()


@pytest.fixture
def api_app(app_config: AppConfig, manager: ClientManager) -> FastAPI:
    app = create_app(manager=manager, settings=app_config)
    # ASGITransport 不跑 lifespan，手动注入与 lifespan 等价的状态
    app.state.clients = manager
    app.state.settings = app_config
    return app


@pytest.fixture
async def client(api_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=api_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


@pytest.fixture
def set_health(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, str]], None]:
    """按依赖名设置探活结果："ok" 或抛异常的 error。"""
    from app.clients import ElasticsearchClient, EmbeddingClient, MySQLClient, QdrantClientWrapper

    registry = {
        "mysql": MySQLClient,
        "qdrant": QdrantClientWrapper,
        "elasticsearch": ElasticsearchClient,
        "embedding": EmbeddingClient,
    }

    def apply(results: dict[str, str]) -> None:
        async def ok_ping(self: BaseAsyncClient) -> None:
            return None

        for name, cls in registry.items():
            outcome = results.get(name, "ok")
            if outcome == "ok":
                monkeypatch.setattr(cls, "ping", ok_ping)
            else:

                async def dead_ping(self: BaseAsyncClient, _msg: str = outcome) -> None:
                    raise ConnectionError(_msg)

                monkeypatch.setattr(cls, "ping", dead_ping)

    return apply
