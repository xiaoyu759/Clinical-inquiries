"""HTTP 接口层：应用装配、lifespan、中间件、异常处理、路由。"""

from __future__ import annotations

from app.api.app import create_app
from app.api.lifespan import build_lifespan
from app.api.middleware import REQUEST_ID_HEADER, RequestIDMiddleware

__all__ = ["REQUEST_ID_HEADER", "RequestIDMiddleware", "build_lifespan", "create_app"]
