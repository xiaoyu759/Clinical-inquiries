"""FastAPI lifespan：日志初始化、客户端建池、优雅关闭。

启动策略说明：``connect(verify=False)`` 只建池不探活，随后做一次非阻塞探活并告警。
理由是 ``/health`` 本身就是「依赖挂了也要能访问」的接口，若启动即因依赖不可用而
退出，健康检查永远看不到 503。真正的阻断交给负载均衡读 ``/health``。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI

from app.clients.manager import ClientManager
from app.conf import AppConfig, get_app_config
from app.core.logging import logger, setup_logging, setup_uvicorn_logging
from app.repositories import build_repositories

__all__ = ["build_lifespan"]


def build_lifespan(
    prebuilt: ClientManager | None = None,
    settings: AppConfig | None = None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """构造 lifespan；``prebuilt`` / ``settings`` 仅用于测试注入。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg: AppConfig = settings or get_app_config()
        setup_logging(cfg.logging)
        setup_uvicorn_logging(cfg.logging.level)

        manager = prebuilt or ClientManager(cfg)
        await manager.connect(verify=False)
        app.state.clients = manager
        app.state.settings = cfg
        # 仓储只持有连接池引用，与客户端同生命周期，避免每请求重建
        app.state.repositories = build_repositories(
            manager.mysql, manager.qdrant, manager.elasticsearch
        )

        # 非阻塞探活：只告警，不阻止启动（/health 会返回 503 供 LB 摘流量）
        health = await manager.check_health()
        down = {name: value for name, value in health.items() if value != "ok"}
        if down:
            logger.warning("启动时存在不可用依赖 | env={} down={}", cfg.app.env, down)
        else:
            logger.info("全部依赖探活通过 | env={}", cfg.app.env)

        logger.info(
            "服务启动完成 | env={} 配置监听={}:{}",
            cfg.app.env,
            cfg.server.host,
            cfg.server.port,
        )
        try:
            yield
        finally:
            await manager.close()
            logger.info("服务已停止")

    return lifespan
