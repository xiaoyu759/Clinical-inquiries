"""健康检查路由：真实探活四个外部依赖。

全部正常 -> 200 ``{"status": "ok", "details": {...}}``
任一异常 -> 503 ``{"status": "degraded", "details": {...}}``，details 指明是谁挂了。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from app.api.deps import ClientsDep, current_request_id
from app.core import logger

__all__ = ["HealthResponse", "router"]

router = APIRouter(tags=["系统"])


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"] = Field(description="ok=全部可用，degraded=存在不可用依赖")
    details: dict[str, str] = Field(
        default_factory=dict, description='各依赖状态："ok" 或 "error: <异常类型>: <原因>"'
    )


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="依赖健康检查",
    description="并行探活 MySQL / Qdrant / Elasticsearch / Embedding，任一不可用返回 503。",
    responses={503: {"model": HealthResponse, "description": "至少一个依赖不可用"}},
)
async def health(
    response: Response,
    clients: ClientsDep,
    request_id: Annotated[str, Depends(current_request_id)],
) -> HealthResponse:
    details = await clients.check_health()
    healthy = all(value == "ok" for value in details.values())
    response.status_code = status.HTTP_200_OK if healthy else status.HTTP_503_SERVICE_UNAVAILABLE

    if not healthy:
        logger.warning(
            "健康检查未通过 | request_id={} down={}",
            request_id,
            {name: value for name, value in details.items() if value != "ok"},
        )

    return HealthResponse(status="ok" if healthy else "degraded", details=details)
