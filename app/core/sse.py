"""SSE 消息构造：progress / error / result 三类事件的统一出口。

设计要点：
- ``progress`` 直接复用 :class:`app.agent.state.ProgressEvent`，不另造一份契约，
  保证「节点 → SSE」字段永远和状态定义一致（含必填的 ``request_id``）。
- 本模块只负责「把对象变成 SSE 文本」，不持有连接、不读配置、不做调度；
  心跳间隔由 API 层按 ``app_config.server.sse_heartbeat_seconds`` 控制。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from app.agent.state import NodeName, NodeStatus, ProgressEvent, QueryResult

__all__ = [
    "ERROR_INTERNAL",
    "ERROR_NO_RESULT",
    "ERROR_QUERY_FAILED",
    "ERROR_TIMEOUT",
    "EVENT_ERROR",
    "EVENT_PROGRESS",
    "EVENT_RESULT",
    "SSE_HEADERS",
    "ErrorEvent",
    "ResultEvent",
    "format_sse",
    "sse_error",
    "sse_heartbeat",
    "sse_progress",
    "sse_result",
]

EVENT_PROGRESS = "progress"
EVENT_ERROR = "error"
EVENT_RESULT = "result"

# -- error.code 取值 ---------------------------------------------------------
# 前端按 code 分支（重试提示 / 收起 loading / 上报），不要去匹配 message 文案：
# 文案会改、会本地化，code 是稳定契约。
ERROR_TIMEOUT = "timeout"  # 超过 server.sse_deadline_seconds
ERROR_QUERY_FAILED = "query_failed"  # 图正常结束但 state.error 非空（生成/校验/执行失败）
ERROR_NO_RESULT = "no_result"  # 图结束却没拿到 result 对象
ERROR_INTERNAL = "internal_error"  # 未预期异常（服务端 bug、依赖不可用）

# FastAPI StreamingResponse 用的响应头：关闭缓冲与中间层缓存，保证逐条下发
SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class ErrorEvent(BaseModel):
    """``error`` 事件体。

    ``node`` 为空表示流程级错误（非某个节点抛出）；``code`` 见 ``ERROR_*`` 常量，
    前端据此分支，**不要匹配 message 文案**。
    """

    request_id: str
    code: str = ERROR_INTERNAL
    message: str
    node: NodeName | None = None


class ResultEvent(BaseModel):
    """``result`` 事件体。

    ``warnings`` 是流程中收集的非致命提示（取值未命中知识库、只能模糊推断等）。
    **必须有**：静默降级比报错更危险——用户看到一张表，却不知道它是猜出来的。
    """

    request_id: str
    result: QueryResult
    warnings: list[str] = Field(default_factory=list)


def _serialize(payload: BaseModel | Mapping[str, Any] | str) -> str:
    if isinstance(payload, BaseModel):
        return payload.model_dump_json()  # 紧凑 JSON，非 ASCII 不转义
    if isinstance(payload, Mapping):
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return payload


def format_sse(
    event: str,
    payload: BaseModel | Mapping[str, Any] | str,
    *,
    event_id: str | None = None,
) -> str:
    """组装单条 SSE 帧（以空行结尾）。

    多行内容按规范拆成多个 ``data:`` 行；JSON 序列化后本身不含裸换行，
    但允许直接传字符串，便于手工下发注释/调试文本。
    """
    data = _serialize(payload)
    parts = [f"event: {event}"]
    if event_id:
        parts.append(f"id: {event_id}")
    parts.extend(f"data: {line}" for line in data.split("\n"))
    return "\n".join(parts) + "\n\n"


def sse_progress(
    request_id: str,
    node: NodeName,
    status: NodeStatus,
    message: str = "",
) -> str:
    """节点进度帧。``status`` 取 ``started`` / ``succeeded`` / ``failed`` / ``retrying``。"""
    return format_sse(
        EVENT_PROGRESS,
        ProgressEvent(request_id=request_id, node=node, status=status, message=message),
    )


def sse_error(
    request_id: str,
    message: str,
    node: NodeName | None = None,
    *,
    code: str = ERROR_INTERNAL,
) -> str:
    """错误帧。终止流程时下发，随后应关闭流。

    ``code`` 用 ``ERROR_*`` 常量；默认 ``internal_error``，调用方按语义覆盖。
    """
    return format_sse(
        EVENT_ERROR,
        ErrorEvent(request_id=request_id, code=code, message=message, node=node),
    )


def sse_result(
    request_id: str,
    result: QueryResult,
    warnings: Sequence[str] | None = None,
) -> str:
    """结果帧。``truncated=True`` 时前端需提示「结果已截断」。

    ``warnings`` 原样透传给前端（表格上方展示），空则序列化为 ``[]``，
    前端不需要判空字段是否存在。
    """
    return format_sse(
        EVENT_RESULT,
        ResultEvent(
            request_id=request_id,
            result=result,
            warnings=[str(item) for item in (warnings or []) if str(item).strip()],
        ),
    )


def sse_heartbeat(comment: str = "ping") -> str:
    """SSE 注释帧，防止代理/浏览器在长耗时节点期间断流。"""
    return f": {comment}\n\n"
