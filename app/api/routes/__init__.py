"""路由集合。新增路由模块后在此登记 ``router``。"""

from __future__ import annotations

from app.api.routes import health, query

__all__ = ["health", "query"]
