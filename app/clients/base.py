"""客户端基类：统一 connect / close / ping 生命周期，禁止在构造期连外部服务。

约定：
- 构造函数只保存配置，**不建立连接**（便于测试与配置校验）；
- ``connect()`` 准备资源（连接池 / 底层客户端实例），可重复调用（幂等）；
- ``close()`` 释放资源，可重复调用；
- ``ping()`` 真正探活，失败必须抛异常，由调用方决定降级还是终止。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

__all__ = ["BaseAsyncClient", "ClientError", "ClientNotConnectedError"]


class ClientError(RuntimeError):
    """客户端层错误基类。"""


class ClientNotConnectedError(ClientError):
    """在 ``connect()`` 之前访问底层客户端。"""

    def __init__(self, name: str) -> None:
        super().__init__(f"客户端 {name!r} 尚未初始化，请先在 lifespan 中调用 connect()")
        self.name = name


class BaseAsyncClient(ABC):
    """异步客户端模板。子类实现 ``_do_connect`` / ``_do_close`` / ``ping``。"""

    name: ClassVar[str] = "client"

    def __init__(self) -> None:
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        """准备资源；已连接则直接返回，保证幂等。"""
        if self._connected:
            return
        await self._do_connect()
        self._connected = True

    async def close(self) -> None:
        """释放资源；未连接时静默返回，保证幂等。"""
        if not self._connected:
            return
        try:
            await self._do_close()
        finally:
            self._connected = False

    def _ensure_connected(self) -> None:
        if not self._connected:
            raise ClientNotConnectedError(self.name)

    @abstractmethod
    async def _do_connect(self) -> None:
        """创建连接池 / 底层客户端实例。"""

    @abstractmethod
    async def _do_close(self) -> None:
        """释放连接池 / 关闭底层客户端。"""

    @abstractmethod
    async def ping(self) -> None:
        """探活；不可用时必须抛异常。"""

    def __repr__(self) -> str:
        state = "connected" if self._connected else "idle"
        return f"<{type(self).__name__} name={self.name} {state}>"
