"""仓储层基类与共用异常。

分层约定（对应 CLAUDE.md「不得在 repositories 之外写 SQL / ES / Qdrant 查询」）：

- 只有本包允许出现 SQL 文本、ES DSL、Qdrant 查询参数；
- 上层（nodes / services）只调方法，不感知底层语句与客户端类型；
- 仓储**不持有连接**，客户端/连接池由 :mod:`app.clients` 在 lifespan 建好后注入；
  仓储只保存引用，因此「每请求 new 一个 repo」不会新建连接。

异常分层：``RepositoryError`` 是基类，上层只需捕获它即可覆盖
「SQL 越权 / 语句执行失败 / 超时 / 标识符非法」四类问题。
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, ClassVar

__all__ = [
    "BaseRepository",
    "InvalidIdentifierError",
    "QueryExecutionError",
    "QueryTimeoutError",
    "ReadOnlyViolation",
    "RepositoryError",
    "RetrievalError",
    "chunked",
]


class RepositoryError(RuntimeError):
    """仓储层错误基类。"""


class ReadOnlyViolation(RepositoryError):
    """试图通过只读通道执行写操作、多语句或加锁读。"""


class QueryTimeoutError(RepositoryError):
    """查询超时（进程内超时 + 连接关闭，服务端语句随之取消）。"""


class QueryExecutionError(RepositoryError):
    """语句执行失败（语法错误、权限不足、表不存在等）。"""


class InvalidIdentifierError(RepositoryError):
    """表名 / 列名不合法，或试图写非元数据表。"""


class RetrievalError(RepositoryError):
    """向量 / 全文检索失败（索引不存在、维度不匹配、检索服务不可用）。"""


def chunked(items: Sequence[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    """按批切分，供批量写入使用；``size`` 非法时按 1 处理，避免死循环。"""
    step = size if size > 0 else 1
    for start in range(0, len(items), step):
        yield list(items[start : start + step])


class BaseRepository[TClient]:
    """所有仓储的公共骨架：只保存注入的客户端引用。"""

    name: ClassVar[str] = "base"

    def __init__(self, client: TClient) -> None:
        self._client = client

    @property
    def client(self) -> TClient:
        """底层客户端/连接池。仅供诊断使用，业务代码请调用方法而非直接操作。"""
        return self._client

    def __repr__(self) -> str:
        return f"<{type(self).__name__} name={self.name}>"
