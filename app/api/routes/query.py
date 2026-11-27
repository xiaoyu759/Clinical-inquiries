"""问数接口：``POST /api/v1/query``，以 SSE 流式返回节点进度、查询结果与错误。

路由只做三件事：校验请求体、取 ``request_id``、把服务产出的帧塞进 ``StreamingResponse``。
节点编排、事件翻译、超时与心跳全在 :class:`app.services.query_service.QueryService`。

SSE 响应示例（``data`` 为单行 JSON，下面为便于阅读做了折行）::

    event: progress
    data: {"request_id":"...","node":"extract_keywords",
           "status":"started","message":"抽取指标 / 维度 / 取值关键词"}

    event: progress
    data: {"request_id":"...","node":"extract_keywords",
           "status":"succeeded","message":"指标 1 / 维度 2 / 取值 1"}

    ...

    event: result
    data: {"request_id":"...","result":{"columns":["科室","门诊量"],
           "rows":[{"科室":"心血管内科","门诊量":3}],
           "row_count":1,"truncated":false}}

约定：

- 终态只发一条，``result`` 与 ``error`` 互斥；收到任一即表示流结束。
- 所有帧都带 ``request_id``，与响应头 ``X-Request-ID``、日志中的 rid 同源。
- ``progress`` 的 ``status`` 依次为 ``started`` / ``succeeded``；``fix_sql`` 用
  ``retrying`` 表示这是一轮修正；节点抛异常时补一条 ``failed`` 再发 ``error``。
- 流内异常一律转成 ``error`` 帧后正常收尾，不会把连接掐断；总时限见
  ``server.sse_deadline_seconds``（默认 60 秒）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from app.api.deps import QueryServiceDep, current_request_id
from app.core import SSE_HEADERS
from app.services import SSE_MEDIA_TYPE

__all__ = ["QueryRequest", "router"]

router = APIRouter(prefix="/api/v1", tags=["问数"])

#: 一次问数的问题长度上限：再长就不是「一句话问数」，而是需求文档了
_MAX_QUESTION_CHARS = 2000


class QueryRequest(BaseModel):
    """问数请求体。``query`` 会先去掉首尾空白，纯空白直接 422。"""

    query: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=_MAX_QUESTION_CHARS),
    ] = Field(
        description="自然语言问题，如「统计心内科上个月的门诊量」",
        examples=["统计心内科上个月的门诊量"],
    )


@router.post(
    "/query",
    summary="自然语言问数（SSE 流式）",
    description=(
        "一次问数 = 一条 SSE 流：节点开始时推 `progress`，节点完成时推 `progress`（带产出摘要），"
        "最后推 `result` 或 `error`。所有帧都含 `request_id`，可用请求头 `X-Request-ID` 透传。"
    ),
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
            "description": "SSE 流：progress（多次）+ result 或 error（最后一次）",
        },
        422: {"description": "请求体不合法（如 query 为空）"},
    },
)
async def query(
    payload: QueryRequest,
    service: QueryServiceDep,
    request_id: Annotated[str, Depends(current_request_id)],
) -> StreamingResponse:
    """把服务产出的帧直接写回客户端。

    ``headers`` 用 :data:`app.core.SSE_HEADERS` 关闭缓冲；``X-Request-ID`` 由
    ``RequestIDMiddleware`` 统一回写，这里不重复设置。
    """
    return StreamingResponse(
        service.stream(payload.query, request_id),
        media_type=SSE_MEDIA_TYPE,
        headers=dict(SSE_HEADERS),
    )
