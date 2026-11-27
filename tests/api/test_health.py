"""/health 验收测试：200/503、details 定位、request_id 透传与生成。"""

from __future__ import annotations

import re
from collections.abc import Callable

import httpx

DEPS = ["mysql", "qdrant", "elasticsearch", "embedding"]


async def test_health_ok_returns_200(
    client: httpx.AsyncClient, set_health: Callable[[dict[str, str]], None]
) -> None:
    set_health({name: "ok" for name in DEPS})

    response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["details"] == {name: "ok" for name in DEPS}
    assert set(body) == {"status", "details"}, "响应体只包含约定字段"


async def test_health_degraded_returns_503_and_points_failing_dep(
    client: httpx.AsyncClient, set_health: Callable[[dict[str, str]], None]
) -> None:
    set_health({"mysql": "ok", "qdrant": "ok", "elasticsearch": "ES 挂了", "embedding": "ok"})

    response = await client.get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["details"]["elasticsearch"].startswith("error:")
    assert "ES 挂了" in body["details"]["elasticsearch"]
    assert body["details"]["mysql"] == "ok"


async def test_health_echoes_incoming_request_id(
    client: httpx.AsyncClient, set_health: Callable[[dict[str, str]], None]
) -> None:
    set_health({name: "ok" for name in DEPS})

    response = await client.get("/health", headers={"X-Request-ID": "trace-from-gateway"})

    assert response.headers["X-Request-ID"] == "trace-from-gateway"


async def test_health_generates_request_id_when_absent(
    client: httpx.AsyncClient, set_health: Callable[[dict[str, str]], None]
) -> None:
    set_health({name: "ok" for name in DEPS})

    response = await client.get("/health")

    request_id = response.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", request_id), "未透传时应生成 32 位 hex"


async def test_health_requires_clients_state(app_config, manager) -> None:
    """lifespan 未挂载时必须明确报错，而不是静默返回 ok。"""
    import httpx as _httpx

    from app.api import create_app

    app = create_app(manager=manager, settings=app_config)
    # 故意不设置 app.state.clients
    transport = _httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with _httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        response = await http_client.get("/health")

    assert response.status_code == 500
