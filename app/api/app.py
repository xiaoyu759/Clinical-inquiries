"""FastAPI 应用装配：中间件、异常处理、路由。

只做装配，不写业务逻辑（见 CLAUDE.md 目录职责）。
"""

from __future__ import annotations

from fastapi import FastAPI

from app.api.errors import register_exception_handlers
from app.api.lifespan import build_lifespan
from app.api.middleware import RequestIDMiddleware
from app.api.routes import health, query
from app.clients.manager import ClientManager
from app.conf import AppConfig, get_app_config

APP_VERSION = "0.1.0"

__all__ = ["APP_VERSION", "create_app"]


def create_app(
    *,
    manager: ClientManager | None = None,
    settings: AppConfig | None = None,
) -> FastAPI:
    """创建应用。``manager`` / ``settings`` 供测试注入，生产保持默认。"""
    cfg = settings or get_app_config()

    app = FastAPI(
        title="Clinical Inquiries（医数通）· 医疗运营自助问数平台",
        version=APP_VERSION,
        description="自然语言查询医院运营数据：混合召回 + LangGraph 多阶段 SQL 闭环。",
        lifespan=build_lifespan(manager, cfg),
    )

    # 中间件顺序：先加的后执行，request_id 必须包在最外层
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)
    app.include_router(health.router)
    app.include_router(query.router)

    return app
