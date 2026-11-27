"""外部依赖客户端：MySQL / Qdrant / Elasticsearch / Embedding。

统一生命周期由 :class:`app.clients.manager.ClientManager` 在 lifespan 中管理；
业务代码只通过 ``Depends(get_mysql)`` 等注入点获取，不直接 import 具体库建连。
"""

from __future__ import annotations

from app.clients.base import BaseAsyncClient, ClientError, ClientNotConnectedError
from app.clients.elasticsearch import ElasticsearchClient
from app.clients.embedding import EmbeddingClient
from app.clients.llm import LLMConfigError, build_chat_model
from app.clients.manager import (
    CLIENTS_STATE_KEY,
    ClientConnectError,
    ClientManager,
    get_app_settings,
    get_clients,
    get_elasticsearch,
    get_embeddings,
    get_mysql,
    get_mysql_sessionmaker,
    get_qdrant,
)
from app.clients.mysql import MySQLClient
from app.clients.qdrant import QdrantClientWrapper

__all__ = [
    "CLIENTS_STATE_KEY",
    "BaseAsyncClient",
    "ClientConnectError",
    "ClientError",
    "ClientManager",
    "ClientNotConnectedError",
    "ElasticsearchClient",
    "EmbeddingClient",
    "LLMConfigError",
    "MySQLClient",
    "QdrantClientWrapper",
    "build_chat_model",
    "get_app_settings",
    "get_clients",
    "get_elasticsearch",
    "get_embeddings",
    "get_mysql",
    "get_mysql_sessionmaker",
    "get_qdrant",
]
