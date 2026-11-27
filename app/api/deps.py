"""路由层依赖注入入口。

- 客户端 getter 全部转发自 :mod:`app.clients.manager`，路由里不 import 具体库；
- ``current_request_id`` 供需要把 rid 写进响应体/SSE 的接口使用；
- ``get_query_service`` 把「图依赖 + 配置」组装成问数服务，进程内复用一份。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.clients.manager import (
    ClientManager,
    get_app_settings,
    get_clients,
    get_elasticsearch,
    get_embeddings,
    get_mysql,
    get_mysql_sessionmaker,
    get_qdrant,
)
from app.conf import AppConfig
from app.core.context import get_request_id
from app.repositories import Repositories, build_repositories
from app.repositories.query_log_repo import QueryLogRepo
from app.services import QueryService, build_graph_deps

__all__ = [
    "QUERY_SERVICE_STATE_KEY",
    "ClientManagerDep",
    "ClientsDep",
    "QueryServiceDep",
    "Repositories",
    "RepositoriesDep",
    "SettingsDep",
    "current_request_id",
    "get_app_settings",
    "get_clients",
    "get_elasticsearch",
    "get_embeddings",
    "get_mysql",
    "get_mysql_sessionmaker",
    "get_qdrant",
    "get_query_service",
    "get_repositories",
]

ClientsDep = Annotated[ClientManager, Depends(get_clients)]
ClientManagerDep = ClientsDep
SettingsDep = Annotated[AppConfig, Depends(get_app_settings)]

#: 问数服务在 ``app.state`` 上的键名（与 ``app.state.clients`` 同风格）
QUERY_SERVICE_STATE_KEY = "query_service"


def get_repositories(request: Request, clients: ClientsDep) -> Repositories:
    """仓储容器：优先用 lifespan 建好的实例，缺省时按当前客户端即时组装。

    即时组装只新建三个薄壳对象、复用同一连接池，因此即使走到回退分支
    也不会「每请求建连接」；正常链路下始终命中 ``app.state.repositories``。
    """
    repos = getattr(request.app.state, "repositories", None)
    if isinstance(repos, Repositories):
        return repos
    repos = build_repositories(clients.mysql, clients.qdrant, clients.elasticsearch)
    request.app.state.repositories = repos
    return repos


RepositoriesDep = Annotated[Repositories, Depends(get_repositories)]


def current_request_id(request: Request) -> str:
    """优先取中间件写入的 scope 值，回退到 ContextVar（两者在正常链路中一致）。"""
    from_scope = getattr(request.state, "request_id", None)
    return from_scope or get_request_id()


def get_query_service(
    request: Request,
    clients: ClientsDep,
    repos: RepositoriesDep,
    settings: SettingsDep,
) -> QueryService:
    """问数服务单例（挂在 ``app.state``）：编译好的图只建一次。

    依赖不在这里做健康检查——真正的失败会以 ``error`` 事件出现在 SSE 流里，
    而不是让请求卡在入口。唯一会在这里抛的是 LLM 配置仍是占位符
    （``LLMConfigError``），那属于「请求前置条件不满足」，由全局异常处理返回
    500 JSON，与 ``/health`` 503、422 共用同一套错误体。
    """
    service = getattr(request.app.state, QUERY_SERVICE_STATE_KEY, None)
    if isinstance(service, QueryService):
        return service
    # lifespan 会把实际生效的配置挂到 app.state.settings（测试注入时尤其重要），
    # 优先用它，避免「路由看到的配置」和「服务用的超时」不是同一份。
    effective = getattr(request.app.state, "settings", None) or settings
    service = QueryService(
        build_graph_deps(effective, clients, repos),
        settings=effective,
        # 审计用独立的仓储与会话：主查询失败时不能拖累审计写入
        audit=QueryLogRepo(clients.mysql.sessionmaker),
    )
    setattr(request.app.state, QUERY_SERVICE_STATE_KEY, service)
    return service


QueryServiceDep = Annotated[QueryService, Depends(get_query_service)]
