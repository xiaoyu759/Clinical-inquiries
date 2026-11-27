"""全局异常处理：统一 JSON 错误体，并把 request_id 带进日志与响应。

统一结构（前端只需判 ``error.code``）::

    {"error": {"code": "internal_error", "message": "...", "request_id": "...", "details": ...}}

覆盖三类：参数校验失败(422)、HTTPException(业务主动抛出)、未捕获异常(500)。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.middleware import REQUEST_ID_HEADER
from app.core import logger
from app.core.context import get_request_id

__all__ = ["register_exception_handlers"]


def _body(code: str, message: str, request_id: str, details: Any = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message, "request_id": request_id}
    if details is not None:
        error["details"] = details
    return {"error": error}


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", None) or get_request_id()


def _headers(request_id: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    """兜底回写 request_id。

    未捕获异常由最外层 ServerErrorMiddleware 处理，它会绕过 RequestIDMiddleware 的
    send 包装，导致 500 响应缺失 X-Request-ID；这里显式补上。
    """
    merged = {REQUEST_ID_HEADER: request_id}
    if extra:
        merged.update(extra)
    return merged


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        request_id = _rid(request)
        logger.warning(
            "参数校验失败 | path={} errors={} request_id={}",
            request.url.path,
            exc.errors(),
            request_id,
        )
        return JSONResponse(
            status_code=422,
            content=_body("validation_error", "请求参数不合法", request_id, exc.errors()),
            headers=_headers(request_id),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        request_id = _rid(request)
        logger.warning(
            "HTTP 异常 | path={} status={} detail={} request_id={}",
            request.url.path,
            exc.status_code,
            exc.detail,
            request_id,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_body("http_error", str(exc.detail), request_id),
            headers=_headers(request_id, getattr(exc, "headers", None)),
        )

    @app.exception_handler(Exception)
    async def _handle_unhandled(request: Request, exc: Exception) -> JSONResponse:
        request_id = _rid(request)
        # logger.exception 保留完整堆栈；diagnose=False 已确保不打印局部变量
        logger.exception(
            "未捕获异常 | path={} type={} request_id={}",
            request.url.path,
            type(exc).__name__,
            request_id,
        )
        return JSONResponse(
            status_code=500,
            content=_body("internal_error", "服务内部错误，请稍后重试", request_id),
            headers=_headers(request_id),
        )
