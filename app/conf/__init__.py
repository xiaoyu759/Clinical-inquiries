"""配置加载入口。

统一从这里导入，避免各模块散落地读 YAML：

    from app.conf import get_app_config, get_meta_config

约定：
- 进程启动（FastAPI lifespan）时各调用一次并缓存，后续通过依赖注入下传；
- 禁止在节点函数内部读配置，节点只接收已构建好的上下文与状态。
"""

from __future__ import annotations

from app.conf.app_config import (
    AgentConfig,
    AppConfig,
    AppMeta,
    ElasticsearchConfig,
    EmbeddingConfig,
    LLMConfig,
    LLMProfile,
    LoggingConfig,
    MySQLConfig,
    QdrantConfig,
    RetrievalConfig,
    ServerConfig,
    SqlLoopConfig,
    get_app_config,
    reload_app_config,
)
from app.conf.meta_config import (
    MetaConfig,
    TableWhitelist,
    get_meta_config,
    reload_meta_config,
)

__all__ = [
    "AgentConfig",
    "AppConfig",
    "AppMeta",
    "ElasticsearchConfig",
    "EmbeddingConfig",
    "LLMConfig",
    "LLMProfile",
    "LoggingConfig",
    "MetaConfig",
    "MySQLConfig",
    "QdrantConfig",
    "RetrievalConfig",
    "ServerConfig",
    "SqlLoopConfig",
    "TableWhitelist",
    "get_app_config",
    "get_meta_config",
    "reload_app_config",
    "reload_meta_config",
]
