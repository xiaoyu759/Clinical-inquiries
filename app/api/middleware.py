"""request_id 中间件（纯 ASGI）。

职责：
1. 从 ``X-Request-ID`` 请求头透传，缺失则生成；
2. 写入 ContextVar（日志追踪）与 ``scope["state"]["request_id"]``（路由可读）；
3. 回写同名响应头，前端/网关据此关联一次链路。

用纯 ASGI 而不是 ``BaseHTTPMiddleware``：后者会额外包一层任务，导致 ContextVar
在内部任务里发生拷贝、日志与业务读到不同的值。
"""

from __future__ import annotations

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.context import new_request_id, reset_request_id, set_request_id

__all__ = ["REQUEST_ID_HEADER", "RequestIDMiddleware"]

REQUEST_ID_HEADER = "X-Request-ID"
_HEADER_KEY = REQUEST_ID_HEADER.lower().encode()


class RequestIDMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        request_id = self._incoming(scope) or new_request_id()
        scope.setdefault("state", {})["request_id"] = request_id
        token = set_request_id(request_id)

        async def send_with_header(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            reset_request_id(token)

    @staticmethod
    def _incoming(scope: Scope) -> str | None:
        value = Headers(scope=scope).get(REQUEST_ID_HEADER)
        return value.strip() if value and value.strip() else None
