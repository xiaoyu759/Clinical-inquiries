"""通用基础设施：request_id 上下文、日志、SSE 消息构造。

三个模块互不依赖外部客户端（数据库 / ES / Qdrant / 模型），可在启动早期安全导入。
"""

from __future__ import annotations

from app.core.context import (
    NO_REQUEST_ID,
    clear_request_id,
    get_request_id,
    new_request_id,
    request_context,
    reset_request_id,
    set_request_id,
)
from app.core.logging import logger, setup_logging
from app.core.sse import (
    ERROR_INTERNAL,
    ERROR_NO_RESULT,
    ERROR_QUERY_FAILED,
    ERROR_TIMEOUT,
    SSE_HEADERS,
    ErrorEvent,
    ResultEvent,
    format_sse,
    sse_error,
    sse_heartbeat,
    sse_progress,
    sse_result,
)

__all__ = [
    "ERROR_INTERNAL",
    "ERROR_NO_RESULT",
    "ERROR_QUERY_FAILED",
    "ERROR_TIMEOUT",
    "NO_REQUEST_ID",
    "SSE_HEADERS",
    "ErrorEvent",
    "ResultEvent",
    "clear_request_id",
    "format_sse",
    "get_request_id",
    "logger",
    "new_request_id",
    "request_context",
    "reset_request_id",
    "set_request_id",
    "setup_logging",
    "sse_error",
    "sse_heartbeat",
    "sse_progress",
    "sse_result",
]
