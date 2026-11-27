"""全局异常处理测试：统一 JSON 体、request_id 贯穿、不泄露内部细节。"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI


@pytest.fixture
def error_app(api_app: FastAPI) -> FastAPI:
    @api_app.get("/_raise")
    async def _raise() -> dict[str, str]:
        raise ValueError("内部细节：数据库口令是 xxx")

    @api_app.get("/_validate")
    async def _validate(n: int) -> dict[str, int]:
        return {"n": n}

    return api_app


@pytest.fixture
async def error_client(error_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=error_app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_unhandled_exception_returns_json_500(error_client: httpx.AsyncClient) -> None:
    response = await error_client.get("/_raise", headers={"X-Request-ID": "trace-500"})

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["request_id"] == "trace-500"
    assert error["request_id"] == response.headers["X-Request-ID"]
    # 不得把内部异常原文返回给调用方
    assert "数据库口令" not in error["message"]


async def test_validation_error_returns_json_422(error_client: httpx.AsyncClient) -> None:
    response = await error_client.get("/_validate", params={"n": "abc"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"], "校验失败应带字段级 details"
    assert error["request_id"] == response.headers["X-Request-ID"]


async def test_http_exception_returns_json(error_client: httpx.AsyncClient) -> None:
    response = await error_client.get("/no-such-route")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    error = response.json()["error"]
    assert error["code"] == "http_error"
    assert len(error["request_id"]) == 32
