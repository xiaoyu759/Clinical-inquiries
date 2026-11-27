"""loguru 日志配置：结构化输出，每条日志自动带 request_id。

两个 sink：
- 控制台：彩色可读格式，供开发排查；
- 文件：``serialize=True`` 的 JSON 行，供采集/检索（字段：time/level/message/extra.request_id…）。

request_id 从 :mod:`app.core.context` 的 ContextVar 读取，由 ``patcher`` 注入每条
record 的 ``extra``，因此业务代码只需 ``logger.info(...)``，无需手动传参。
已通过 ``logger.bind(request_id=...)`` 显式绑定时不覆盖。
"""

from __future__ import annotations

import inspect
import logging
import sys
from pathlib import Path
from typing import Any

from loguru import logger

from app.conf import LoggingConfig, get_app_config
from app.conf.app_config import REPO_ROOT
from app.core.context import get_request_id

__all__ = [
    "CONSOLE_FORMAT",
    "INTERCEPTED_LOGGERS",
    "NOISY_LOGGERS",
    "InterceptHandler",
    "logger",
    "setup_logging",
    "setup_uvicorn_logging",
]

# uvicorn 的三个 logger 是独立的，必须逐个替换 handler，否则仍走默认 stderr 格式
INTERCEPTED_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi")

# 高频第三方 logger：接入 loguru 但压低级别，避免心跳日志淹没业务日志
NOISY_LOGGERS: dict[str, str] = {
    "elastic_transport": "ERROR",  # 每次重试都打 WARNING + 堆栈，噪音最大
    "urllib3": "WARNING",
    "httpx": "WARNING",
    "qdrant_client": "WARNING",
    # asyncmy 的 SQLAlchemy 适配层用 WARNING 打整条 SQL：validate_sql 每次 EXPLAIN
    # 都会把带库名/表名/WHERE 的完整语句刷进日志，既吵又容易泄漏数据范围。
    # 执行失败会抛异常，不依赖这条日志定位。
    "sqlalchemy.connectors.asyncio": "ERROR",
}

CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[request_id]}</cyan> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level>"
)

LOG_FILE_NAME = "app.log"


def _inject_request_id(record: dict[str, Any]) -> None:
    """patcher：把当前上下文的 request_id 写入 record.extra，供 format 引用。"""
    extra = record["extra"]
    if not extra.get("request_id"):
        extra["request_id"] = get_request_id()


def setup_logging(config: LoggingConfig | None = None) -> Path:
    """初始化日志，返回日志文件路径。

    在 FastAPI lifespan 启动阶段调用一次。重复调用会先移除旧 handler，再按新配置
    重建，因此在测试中可安全地用临时目录反复初始化。
    """
    cfg = config or get_app_config().logging

    log_dir = Path(cfg.dir)
    if not log_dir.is_absolute():
        log_dir = REPO_ROOT / log_dir
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME

    logger.remove()  # 去掉 loguru 默认 handler，避免双份输出
    logger.configure(patcher=_inject_request_id)

    logger.add(
        sys.stderr,
        level=cfg.level,
        format=CONSOLE_FORMAT,
        colorize=True,
        backtrace=False,
        diagnose=False,  # 不把局部变量打进日志，防止泄露查询内容与凭据
        enqueue=cfg.enqueue,
    )
    logger.add(
        log_file,
        level=cfg.level,
        serialize=True,  # JSON 行；serialize 优先于 format，故此处不传 format
        rotation=cfg.rotation,
        retention=cfg.retention,
        encoding="utf-8",
        enqueue=cfg.enqueue,
        backtrace=False,
        diagnose=False,
    )

    logger.debug("日志系统就绪 | level={} dir={}", cfg.level, log_dir)
    return log_file


class InterceptHandler(logging.Handler):
    """把标准库 logging 的记录转交 loguru，保留原始 level 与调用栈深度。

    这样 uvicorn 的启动日志、access log 与业务日志共用同一套格式与
    request_id 注入逻辑，不再出现「两种格式混排」。
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:  # 非 loguru 内置级别名（如 uvicorn 自定义）
            level = record.levelno

        # 从 emit 自身开始向外走，跨过 logging 内部帧，让 name/file:line 指向真实调用处。
        # 注意 depth 必须从 0 起：emit 定义在本模块，首帧的文件名不等于 logging.__file__，
        # 若从 1 起会立刻停止，导致日志显示成 "logging:callHandlers"。
        frame: Any = inspect.currentframe()
        depth = 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def setup_uvicorn_logging(level: str = "INFO") -> None:
    """接管 uvicorn / fastapi 的 logger，使 access log 也走 loguru（带 request_id）。

    必须在 ``setup_logging`` 之后调用：loguru 的 patcher 已就绪。
    """
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    for name in INTERCEPTED_LOGGERS:
        std_logger = logging.getLogger(name)
        std_logger.handlers = [InterceptHandler()]
        std_logger.propagate = False
        std_logger.setLevel(level)

    # 第三方库的 INFO 心跳（ES 每次重试、httpx 每请求）会淹没业务日志，压到 WARNING
    for noisy, noisy_level in NOISY_LOGGERS.items():
        logging.getLogger(noisy).setLevel(noisy_level)
