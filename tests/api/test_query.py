"""``POST /api/v1/query`` 验收测试：SSE 响应头、帧格式、事件顺序、错误映射、入参校验。

用 ``httpx.AsyncClient`` + ``ASGITransport`` 走完整的中间件/路由/服务链路，
只把图依赖换成假件；不启动服务、不连任何外部系统。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_query_service
from app.conf import AppConfig
from app.services import QueryService
from tests.query_fakes import PassThroughChatModel, make_deps
from tests.sse_parser import parse_sse

URL = "/api/v1/query"
QUESTION = "统计心内科上个月的门诊量"

InstallService = Callable[..., QueryService]


@pytest.fixture
async def install_service(api_app: FastAPI, app_config: AppConfig):
    """把问数服务换成假件图；返回安装函数，便于按用例定制依赖。"""

    def install(**deps_kwargs: Any) -> QueryService:
        service = QueryService(make_deps(**deps_kwargs), settings=app_config)
        api_app.dependency_overrides[get_query_service] = lambda: service
        return service

    yield install
    api_app.dependency_overrides.pop(get_query_service, None)


async def test_returns_sse_stream_with_no_buffering_headers(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    install_service()

    response = await client.post(URL, json={"query": QUESTION})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert "progress" in response.text and "result" in response.text


async def test_frames_are_numbered_by_request_id_and_end_with_result(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    install_service()

    response = await client.post(URL, json={"query": QUESTION})

    events = parse_sse(response.text)
    assert events, "没有解析到任何 SSE 事件"
    assert all(event["data"]["request_id"] for event in events)
    assert len({event["data"]["request_id"] for event in events}) == 1

    assert events[0]["event"] == "progress"
    assert events[0]["data"]["node"] == "extract_keywords"
    assert events[-1]["event"] == "result"

    result = events[-1]["data"]["result"]
    assert isinstance(result["rows"], list)
    assert all(isinstance(row, dict) for row in result["rows"])
    assert result["rows"] == [{"科室": "心血管内科", "门诊量": 3}]


async def test_request_id_header_is_echoed_into_every_frame(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    install_service()

    response = await client.post(
        URL, json={"query": QUESTION}, headers={"X-Request-ID": "gateway-trace-001"}
    )

    assert response.headers["X-Request-ID"] == "gateway-trace-001"
    assert {event["data"]["request_id"] for event in parse_sse(response.text)} == {
        "gateway-trace-001"
    }


async def test_pipeline_failure_becomes_error_event_not_broken_stream(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    """流内失败必须是完整的一帧 error，而不是半截响应/500。"""
    install_service(chat_model=PassThroughChatModel("抱歉，我无法回答。"))

    response = await client.post(URL, json={"query": QUESTION})

    assert response.status_code == 200
    events = parse_sse(response.text)
    assert events[-1]["event"] == "error"
    assert "未找到 ```sql 代码块" in events[-1]["data"]["message"]
    assert "result" not in {event["event"] for event in events}


async def test_blank_query_is_rejected_with_unified_error_body(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    install_service()

    response = await client.post(URL, json={"query": "   "})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "validation_error"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="缺少 query"),
        pytest.param({"query": "x" * 2001}, id="超长问题"),
        pytest.param({"query": 123}, id="类型错误"),
    ],
)
async def test_invalid_payloads_are_rejected(
    client: httpx.AsyncClient, install_service: InstallService, payload: dict[str, Any]
) -> None:
    install_service()

    response = await client.post(URL, json=payload)

    assert response.status_code == 422


async def test_openapi_documents_the_endpoint(
    client: httpx.AsyncClient, install_service: InstallService
) -> None:
    body = (await client.get("/openapi.json")).json()

    operation = body["paths"][URL]["post"]
    assert "text/event-stream" in operation["responses"]["200"]["content"]
    assert "requestBody" in operation


def test_query_service_dependency_is_cached_on_app_state(
    monkeypatch: pytest.MonkeyPatch, app_config: AppConfig
) -> None:
    """编译好的图只建一次：同一进程内多次请求复用同一个服务实例。"""
    from types import SimpleNamespace

    from app.api import deps

    monkeypatch.setattr(deps, "build_graph_deps", lambda cfg, clients, repos: make_deps())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=app_config)))
    # 审计仓储需要 clients.mysql.sessionmaker；这里只验证单例缓存，给个占位即可
    clients = SimpleNamespace(mysql=SimpleNamespace(sessionmaker=None))

    first = deps.get_query_service(request, clients=clients, repos=object(), settings=app_config)
    second = deps.get_query_service(request, clients=clients, repos=object(), settings=app_config)

    assert isinstance(first, QueryService)
    assert first is second


async def test_service_wiring_failure_returns_unified_json_error(
    client: httpx.AsyncClient, api_app: FastAPI
) -> None:
    """依赖装配失败（如 LLM Key 仍是占位符）属于请求前置条件不满足：

    此时还没有 SSE 流可写，返回与 /health、422 同一套错误体的 500 JSON，
    而不是伪造一条 200 的流。
    """

    def explode() -> QueryService:
        raise RuntimeError("LLM 配置未就绪")

    api_app.dependency_overrides[get_query_service] = explode
    try:
        response = await client.post(URL, json={"query": QUESTION})
    finally:
        api_app.dependency_overrides.pop(get_query_service, None)

    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert body["error"]["request_id"] == response.headers["X-Request-ID"]
