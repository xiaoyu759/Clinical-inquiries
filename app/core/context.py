"""request_id 上下文：ContextVar 实现，供日志追踪与 SSE 消息串联使用。

职责边界（与 AgentState 的 request_id 分工）：
- 本模块的 ContextVar 只服务「日志追踪」，随 async 任务自动隔离与传播；
- ``AgentState["request_id"]`` 服务「业务流转与 SSE」，由 API 入口一次性对齐；
- 两者不互相读取：节点内打日志取 ContextVar，构造 SSE 取 state。

用法：

    # 路由入口（FastAPI 依赖或中间件）
    with request_context() as rid:
        logger.info("收到问数请求")   # 自动带上 rid
        yield rid

    # 需要沿用上游传入的 trace id 时
    request_context(x_request_id)
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

# 无请求上下文时（如服务启动、定时脚本）的占位值，日志里显示为 "-"
NO_REQUEST_ID = "-"

_request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST_ID)


def new_request_id() -> str:
    """生成新的 request_id（32 位 hex，无连字符，便于日志检索）。"""
    return uuid.uuid4().hex


def set_request_id(request_id: str) -> Token[str]:
    """写入当前上下文，返回 token 用于精确复位。

    并发场景请优先使用 :func:`request_context`，直接调用本函数容易忘记复位。
    """
    value = request_id.strip()
    if not value:
        raise ValueError("request_id 不能为空")
    return _request_id.set(value)


def get_request_id() -> str:
    """读取当前上下文的 request_id；无上下文时返回 ``"-"``。"""
    return _request_id.get()


def reset_request_id(token: Token[str]) -> None:
    """按 token 复位，避免长生命周期任务中残留上一次的值。"""
    _request_id.reset(token)


def clear_request_id() -> None:
    """清空为占位值。仅用于无并发的收尾场景，正常路径请用 token 复位。"""
    _request_id.set(NO_REQUEST_ID)


@contextmanager
def request_context(request_id: str | None = None) -> Iterator[str]:
    """绑定 request_id 的上下文管理器，退出时按 token 精确复位。

    未传参时自动生成，因此调用方无需关心生成规则。
    """
    rid = request_id.strip() if request_id else ""
    token = _request_id.set(rid or new_request_id())
    try:
        yield _request_id.get()
    finally:
        _request_id.reset(token)
